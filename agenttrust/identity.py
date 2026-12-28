"""Ed25519 cryptographic identity, canonical JSON signing, and envelope verification.

Security rules:
- Private keys live strictly in memory inside `Keyring` and are never serialized,
  logged, stored in SQLite, or returned from API endpoints.
- Public keys are pinned to `agent_id` + `key_id` in the trusted registry.
  Replacement public keys carried inside incoming messages are never trusted.
- Blame attribution: a failed inner signature rejects the claim and NEVER
  penalizes the copied/victim identity.
"""

from __future__ import annotations

import base64
import binascii
import json
import time
import uuid
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
)
from pydantic import BaseModel, ConfigDict, Field

SIGNED_FIELDS = (
    "sender",
    "recipient",
    "run_id",
    "assignment_id",
    "action",
    "payload",
    "expiry",
    "message_id",
    "key_id",
)

VerifyReason = Literal[
    "ok",
    "unknown_sender",
    "unverified_sender",
    "key_id_mismatch",
    "invalid_signature",
    "expired_message",
    "malformed_envelope",
]


def canonical_json_bytes(obj: dict[str, Any]) -> bytes:
    """Serialize a dict deterministically as compact, sorted UTF-8 JSON bytes."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


class SignedEnvelope(BaseModel):
    """Canonically signed inter-agent message envelope."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sender: str = Field(min_length=1)
    recipient: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    assignment_id: str = Field(min_length=1)
    action: str = Field(min_length=1)
    payload: dict[str, Any]
    expiry: int
    message_id: str = Field(min_length=1)
    key_id: str = Field(min_length=1)
    signature_b64: str = Field(min_length=1)

    def body_dict(self) -> dict[str, Any]:
        """Return the exact dict covered by the Ed25519 signature."""
        return {
            "sender": self.sender,
            "recipient": self.recipient,
            "run_id": self.run_id,
            "assignment_id": self.assignment_id,
            "action": self.action,
            "payload": self.payload,
            "expiry": self.expiry,
            "message_id": self.message_id,
            "key_id": self.key_id,
        }


class VerificationResult(BaseModel):
    """Structured result from cryptographic envelope verification."""

    model_config = ConfigDict(frozen=True)

    valid: bool
    reason_code: VerifyReason
    detail: str


class Keyring:
    """In-memory Ed25519 key store mapping agent_id -> (key_id, private_key, public_key_b64)."""

    def __init__(self) -> None:
        self._keys: dict[str, tuple[str, Ed25519PrivateKey, str]] = {}

    def __repr__(self) -> str:
        # Never expose key material in repr/tracebacks
        return f"Keyring(agents={sorted(self._keys.keys())})"

    def generate_for_agent(self, agent_id: str, key_id: str | None = None) -> tuple[str, str]:
        """Generate and register a fresh Ed25519 keypair. Returns (key_id, public_key_b64)."""
        kid = key_id or f"k-{uuid.uuid4().hex[:8]}"
        private_key = Ed25519PrivateKey.generate()
        public_bytes = private_key.public_key().public_bytes(
            encoding=Encoding.Raw,
            format=PublicFormat.Raw,
        )
        public_b64 = base64.b64encode(public_bytes).decode("ascii")
        self._keys[agent_id] = (kid, private_key, public_b64)
        return kid, public_b64

    def get_public_info(self, agent_id: str) -> tuple[str, str]:
        """Return (key_id, public_key_b64) for an agent."""
        kid, _, pub_b64 = self._keys[agent_id]
        return kid, pub_b64

    def sign(
        self,
        *,
        signer_agent_id: str,
        sender: str,
        recipient: str,
        run_id: str,
        assignment_id: str,
        action: str,
        payload: dict[str, Any],
        ttl_seconds: int = 300,
        message_id: str | None = None,
        expiry: int | None = None,
        key_id_override: str | None = None,
    ) -> SignedEnvelope:
        """Sign an envelope using `signer_agent_id`'s private key.

        `signer_agent_id` may differ from `sender` ONLY in adversarial test
        simulations (e.g., Mask signing a claim pretending to be Calc).
        """
        kid, private_key, _ = self._keys[signer_agent_id]
        effective_kid = key_id_override or kid
        body = {
            "sender": sender,
            "recipient": recipient,
            "run_id": run_id,
            "assignment_id": assignment_id,
            "action": action,
            "payload": payload,
            "expiry": int(expiry if expiry is not None else time.time() + ttl_seconds),
            "message_id": message_id or f"msg-{uuid.uuid4().hex[:12]}",
            "key_id": effective_kid,
        }
        sig = private_key.sign(canonical_json_bytes(body))
        return SignedEnvelope(
            **body,
            signature_b64=base64.b64encode(sig).decode("ascii"),
        )


def verify_envelope_crypto(
    envelope: SignedEnvelope,
    pinned_public_key_b64: str | None,
    *,
    expected_key_id: str | None = None,
    sender_verified: bool = True,
    now_ts: int | None = None,
) -> VerificationResult:
    """Verify sender status, key_id pinning, Ed25519 signature, and expiry in strict order.

    Any public key bundled inside `envelope.payload` is completely ignored.
    """
    if pinned_public_key_b64 is None:
        return VerificationResult(
            valid=False,
            reason_code="unknown_sender",
            detail=f"Sender {envelope.sender!r} is not registered in the trusted registry.",
        )

    if not sender_verified:
        return VerificationResult(
            valid=False,
            reason_code="unverified_sender",
            detail=f"Sender {envelope.sender!r} is not marked verified.",
        )

    if expected_key_id is not None and envelope.key_id != expected_key_id:
        return VerificationResult(
            valid=False,
            reason_code="key_id_mismatch",
            detail=(
                f"Envelope key_id {envelope.key_id!r} does not match pinned "
                f"key_id {expected_key_id!r} for {envelope.sender!r}."
            ),
        )

    try:
        pub_bytes = base64.b64decode(pinned_public_key_b64, validate=True)
        sig_bytes = base64.b64decode(envelope.signature_b64, validate=True)
        public_key = Ed25519PublicKey.from_public_bytes(pub_bytes)
    except (binascii.Error, ValueError) as exc:
        return VerificationResult(
            valid=False,
            reason_code="malformed_envelope",
            detail=f"Invalid base64 key or signature encoding: {exc}",
        )

    try:
        public_key.verify(sig_bytes, canonical_json_bytes(envelope.body_dict()))
    except InvalidSignature:
        return VerificationResult(
            valid=False,
            reason_code="invalid_signature",
            detail=(
                f"Signature verification failed against pinned key for {envelope.sender!r}. "
                "Claim rejected; victim identity is NOT penalized."
            ),
        )

    ts = int(now_ts if now_ts is not None else time.time())
    if envelope.expiry <= ts:
        return VerificationResult(
            valid=False,
            reason_code="expired_message",
            detail=f"Message {envelope.message_id!r} expired at {envelope.expiry} (now={ts}).",
        )

    return VerificationResult(
        valid=True,
        reason_code="ok",
        detail=f"Verified Ed25519 signature for {envelope.sender!r} ({envelope.key_id}).",
    )
