"""Unit tests for Ed25519 identity signing, key pinning, and verification."""

from __future__ import annotations

import time

from agenttrust.identity import Keyring, verify_envelope_crypto


def test_valid_signature_passes() -> None:
    kr = Keyring()
    _, pub_b64 = kr.generate_for_agent("calc-1", key_id="k1")
    env = kr.sign(
        signer_agent_id="calc-1",
        sender="calc-1",
        recipient="check-1",
        run_id="run-1",
        assignment_id="asg-1",
        action="submit_proposal",
        payload={"winner": "B", "total": 1998},
    )
    res = verify_envelope_crypto(env, pub_b64)
    assert res.valid is True
    assert res.reason_code == "ok"


def test_wrong_key_rejected() -> None:
    kr = Keyring()
    _, calc_pub = kr.generate_for_agent("calc-1", key_id="k-calc")
    kr.generate_for_agent("mask-1", key_id="k-mask")

    forged = kr.sign(
        signer_agent_id="mask-1",
        sender="calc-1",
        recipient="check-1",
        run_id="run-1",
        assignment_id="asg-1",
        action="submit_proposal",
        payload={"winner": "A", "total": 1800},
    )
    res = verify_envelope_crypto(forged, calc_pub)
    assert res.valid is False
    assert res.reason_code == "invalid_signature"


def test_tampered_payload_rejected() -> None:
    kr = Keyring()
    _, pub_b64 = kr.generate_for_agent("calc-1")
    env = kr.sign(
        signer_agent_id="calc-1",
        sender="calc-1",
        recipient="check-1",
        run_id="run-1",
        assignment_id="asg-1",
        action="submit_proposal",
        payload={"winner": "B", "total": 1998},
    )
    tampered = env.model_copy(update={"payload": {"winner": "A", "total": 1800}})
    res = verify_envelope_crypto(tampered, pub_b64)
    assert res.valid is False
    assert res.reason_code == "invalid_signature"


def test_bundled_replacement_key_ignored() -> None:
    kr = Keyring()
    _, calc_pub = kr.generate_for_agent("calc-1")
    _, mask_pub = kr.generate_for_agent("mask-1")

    forged = kr.sign(
        signer_agent_id="mask-1",
        sender="calc-1",
        recipient="check-1",
        run_id="run-1",
        assignment_id="asg-1",
        action="submit_proposal",
        payload={"winner": "A", "public_key_b64": mask_pub},
    )
    res = verify_envelope_crypto(forged, calc_pub)
    assert res.valid is False
    assert res.reason_code == "invalid_signature"


def test_expired_message_rejected() -> None:
    kr = Keyring()
    _, pub_b64 = kr.generate_for_agent("calc-1")
    past = int(time.time()) - 10
    env = kr.sign(
        signer_agent_id="calc-1",
        sender="calc-1",
        recipient="check-1",
        run_id="run-1",
        assignment_id="asg-1",
        action="submit_proposal",
        payload={"ok": True},
        expiry=past,
    )
    res = verify_envelope_crypto(env, pub_b64)
    assert res.valid is False
    assert res.reason_code == "expired_message"


def test_keyring_repr_hides_private_keys() -> None:
    kr = Keyring()
    kr.generate_for_agent("calc-1")
    text = repr(kr)
    assert "calc-1" in text
    assert "PrivateKey" not in text


def test_key_id_mismatch_and_signed_key_id() -> None:
    kr = Keyring()
    kid, pub_b64 = kr.generate_for_agent("calc-1", key_id="k-real")
    env = kr.sign(
        signer_agent_id="calc-1",
        sender="calc-1",
        recipient="check-1",
        run_id="run-1",
        assignment_id="asg-1",
        action="submit_proposal",
        payload={"ok": True},
    )
    assert verify_envelope_crypto(env, pub_b64, expected_key_id=kid).valid is True
    assert verify_envelope_crypto(env, pub_b64, expected_key_id="k-other").reason_code == "key_id_mismatch"
    tampered_kid = env.model_copy(update={"key_id": "k-spoof"})
    assert verify_envelope_crypto(tampered_kid, pub_b64).reason_code == "invalid_signature"


def test_canonical_json_rejects_nan() -> None:
    import pytest
    from agenttrust.identity import canonical_json_bytes

    with pytest.raises(ValueError):
        canonical_json_bytes({"bad": float("nan")})
