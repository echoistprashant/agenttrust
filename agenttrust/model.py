"""ModelAdapter protocol with deterministic offline TestAdapter and live GeminiAdapter.

Rules enforced:
- Max 1 repair attempt on invalid JSON / schema mismatch.
- Bounded backoff on free-tier 429 rate limits.
- ZERO silent fallbacks to hardcoded answers if the live model fails.
- Every mode is explicitly labeled (`TEST MODE` vs `GEMINI (<model>)`).
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Protocol, Type, TypeVar

from pydantic import BaseModel, ValidationError

from agenttrust.config import POLICY, PolicyConfig
from agenttrust.schemas import CalcDecision, CheckVerdict, ScoutPlan

T = TypeVar("T", bound=BaseModel)


class ModelError(RuntimeError):
    """Base class for visible model adapter errors."""


class ModelSchemaError(ModelError):
    """Raised when model output fails schema validation even after 1 repair."""


class ModelTimeoutError(ModelError):
    """Raised when a model request times out."""


class ModelRateLimitError(ModelError):
    """Raised when API rate limits (429) persist after bounded retries."""


class ModelConfigError(ModelError):
    """Raised when live Gemini mode is misconfigured (e.g., missing API key)."""


class ModelAdapter(Protocol):
    """Common interface implemented by TestAdapter and GeminiAdapter."""

    mode_label: str

    def generate_structured(
        self,
        *,
        role: str,
        prompt: str,
        schema_cls: Type[T],
    ) -> T: ...


class TestAdapter:
    """Deterministic, zero-network adapter used for pytest and offline dev."""

    mode_label = "TEST MODE"

    def generate_structured(
        self,
        *,
        role: str,
        prompt: str,
        schema_cls: Type[T],
    ) -> T:
        if schema_cls is ScoutPlan:
            if "MODE:SUMMARIZE" in prompt:
                return schema_cls.model_validate(
                    {
                        "action": "summarize",
                        "explanation": "Recommendation generated strictly from verified audit fields.",
                    }
                )
            qty = _extract_int(prompt, r"quantity[=:\s]+(\d+)")
            days = _extract_int(prompt, r"deadline[_\s]*days?[=:\s]+(\d+)")
            budget = _extract_int(prompt, r"budget[=:\s]+(\d+)")
            if qty is None or days is None or budget is None:
                return schema_cls.model_validate(
                    {
                        "action": "clarify",
                        "quantity": qty,
                        "deadline_days": days,
                        "budget": budget,
                        "clarification_question": "Please confirm quantity, deadline_days, and budget.",
                    }
                )
            return schema_cls.model_validate(
                {
                    "action": "discover",
                    "quantity": qty,
                    "deadline_days": days,
                    "budget": budget,
                    "explanation": "All constraints confirmed; discovering qualified analyst and auditor.",
                }
            )

        if schema_cls is CalcDecision:
            return schema_cls.model_validate(
                {
                    "action": "submit_proposal",
                    "strategy": "ceiling_packs_total_asc",
                    "notes": "Using deterministic pack calculator tool.",
                }
            )

        if schema_cls is CheckVerdict:
            verdict = "dispute" if "VERDICT_HINT:DISPUTE" in prompt else "accept"
            return schema_cls.model_validate(
                {
                    "action": "submit_verdict",
                    "verdict": verdict,
                    "reason": "Cross-checked proposal using independent pack enumeration.",
                }
            )

        raise ModelSchemaError(f"Unsupported schema in TestAdapter: {schema_cls.__name__}")


def _extract_int(text: str, pattern: str) -> int | None:
    m = re.search(pattern, text, flags=re.IGNORECASE)
    return int(m.group(1)) if m else None


def _is_rate_limit_error(exc: Exception) -> bool:
    """Match genuine HTTP 429 / quota errors without matching 'generate'/'strategy'."""
    status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status == 429:
        return True
    msg = str(exc).lower()
    return bool(
        re.search(r"\b429\b", msg)
        or "resource_exhausted" in msg
        or "rate limit" in msg
        or "rate_limit" in msg
        or "quota exceeded" in msg
        or "too many requests" in msg
    )


def _is_timeout_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return isinstance(exc, TimeoutError) or "timeout" in msg or "timed out" in msg


def _strip_additional_properties(node: Any) -> Any:
    """Remove JSON Schema `additionalProperties` keys unsupported by Gemini `response_schema`."""
    if isinstance(node, dict):
        return {
            k: _strip_additional_properties(v)
            for k, v in node.items()
            if k != "additionalProperties"
        }
    if isinstance(node, list):
        return [_strip_additional_properties(item) for item in node]
    return node


def _gemini_schema(schema_cls: Type[BaseModel]) -> dict[str, Any]:
    """Produce a Gemini-compatible schema dict while keeping local Pydantic `extra='forbid'`."""
    return _strip_additional_properties(schema_cls.model_json_schema())


class GeminiAdapter:
    """Google Gemini Free API adapter using the official `google-genai` SDK."""

    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "gemini-3.5-flash-lite",
        timeout_s: float = 30.0,
        max_repair_attempts: int = 1,
        max_rate_limit_retries: int = 2,
        client: Any | None = None,
        sleep_fn: Any = time.sleep,
    ) -> None:
        if not api_key or api_key == "your_gemini_api_key_here":
            raise ModelConfigError(
                "GEMINI_API_KEY is missing or still set to the placeholder in .env. "
                "Add your free key from https://aistudio.google.com/ or set AGENTTRUST_MODEL_MODE=test."
            )
        self.model_name = model_name
        self.mode_label = f"GEMINI ({model_name})"
        self.timeout_s = timeout_s
        self.max_repair_attempts = max_repair_attempts
        self.max_rate_limit_retries = max_rate_limit_retries
        self._sleep = sleep_fn
        if client is not None:
            self._client = client
        else:
            from google import genai  # lazy import keeps offline tests crisp

            self._client = genai.Client(
                api_key=api_key,
                http_options={"timeout": int(timeout_s * 1000)},
            )

    def _call_raw(self, prompt: str, schema_cls: Type[T]) -> str:
        from google.genai import types

        backoff = 1.0
        for attempt in range(self.max_rate_limit_retries + 1):
            try:
                response = self._client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0,
                        response_mime_type="application/json",
                        response_schema=_gemini_schema(schema_cls),
                    ),
                )
                return response.text or ""
            except Exception as exc:  # noqa: BLE001
                if _is_timeout_error(exc):
                    raise ModelTimeoutError(f"Gemini call timed out: {exc}") from exc
                if _is_rate_limit_error(exc):
                    if attempt < self.max_rate_limit_retries:
                        self._sleep(backoff)
                        backoff *= 2
                        continue
                    raise ModelRateLimitError(
                        f"Gemini free-tier rate limit exceeded after {attempt + 1} attempts: {exc}"
                    ) from exc
                raise ModelError(f"Gemini API error: {exc}") from exc

        raise ModelRateLimitError("Gemini rate limit retries exhausted.")

    def generate_structured(
        self,
        *,
        role: str,
        prompt: str,
        schema_cls: Type[T],
    ) -> T:
        raw = self._call_raw(prompt, schema_cls)
        try:
            return schema_cls.model_validate_json(raw)
        except (ValidationError, json.JSONDecodeError, ValueError) as first_err:
            if self.max_repair_attempts < 1:
                raise ModelSchemaError(
                    f"Role {role!r} output failed {schema_cls.__name__} validation: {first_err}"
                ) from first_err

            repair_prompt = (
                f"{prompt}\n\n"
                f"Your previous JSON failed {schema_cls.__name__} validation with error:\n"
                f"{first_err}\n"
                f"Previous output was:\n{raw}\n"
                "Return ONLY valid JSON matching the schema."
            )
            repaired_raw = self._call_raw(repair_prompt, schema_cls)
            try:
                return schema_cls.model_validate_json(repaired_raw)
            except (ValidationError, json.JSONDecodeError, ValueError) as second_err:
                raise ModelSchemaError(
                    f"Role {role!r} failed {schema_cls.__name__} validation after 1 repair attempt: {second_err}"
                ) from second_err


def get_model_adapter(policy: PolicyConfig | None = None) -> ModelAdapter:
    """Instantiate the configured model adapter cleanly."""
    cfg = policy or POLICY
    if cfg.model_mode == "test":
        return TestAdapter()
    return GeminiAdapter(
        api_key=cfg.gemini_api_key,
        model_name=cfg.gemini_model,
        timeout_s=cfg.gemini_timeout_s,
        max_repair_attempts=cfg.max_repair_attempts,
    )
