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
from typing import Any, Callable, Protocol, Type, TypeVar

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


def _is_unavailable_or_internal_error(exc: Exception) -> tuple[bool, int | None]:
    """Return (is_5xx_transient, status_code) for HTTP 503/UNAVAILABLE or 500/INTERNAL."""
    status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status in (500, 503):
        return True, int(status)
    msg = str(exc).lower()
    if re.search(r"\b503\b", msg) or "unavailable" in msg or "high demand" in msg:
        return True, 503
    if re.search(r"\b500\b", msg) or "internal error" in msg or "'status': 'internal'" in msg or '"status": "internal"' in msg:
        return True, 500
    return False, None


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
    """Google Gemini Free API adapter with ordered transient-error fallback chain."""

    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "gemini-3.5-flash-lite",
        model_names: list[str] | tuple[str, ...] | None = None,
        timeout_s: float = 30.0,
        max_repair_attempts: int = 1,
        max_rate_limit_retries: int = 2,
        cooldown_seconds: float = 60.0,
        client: Any | None = None,
        sleep_fn: Any = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        if not api_key or api_key == "your_gemini_api_key_here":
            raise ModelConfigError(
                "GEMINI_API_KEY is missing or still set to the placeholder in .env. "
                "Add your free key from https://aistudio.google.com/ or set AGENTTRUST_MODEL_MODE=test."
            )
        if model_names is not None:
            cleaned: list[str] = []
            seen: set[str] = set()
            for m in model_names:
                ms = m.strip()
                if ms and ms not in seen:
                    seen.add(ms)
                    cleaned.append(ms)
            if not cleaned:
                raise ModelConfigError("model_names must contain at least one non-empty model name.")
            self.model_names: tuple[str, ...] = tuple(cleaned)
        else:
            self.model_names = (model_name,)

        self.model_name = self.model_names[0]
        self.timeout_s = timeout_s
        self.max_repair_attempts = max_repair_attempts
        self.max_rate_limit_retries = max_rate_limit_retries
        self.cooldown_seconds = cooldown_seconds
        self._sleep = sleep_fn
        self._clock = clock_fn
        self._cooldown_until: dict[str, float] = {}
        self.last_model_used: str | None = None
        self.attempts: list[dict[str, str]] = []
        self.mode_label = f"GEMINI ({self.model_names[0]})"

        if client is not None:
            self._client = client
        else:
            from google import genai  # lazy import keeps offline tests crisp

            self._client = genai.Client(
                api_key=api_key,
                http_options={"timeout": int(timeout_s * 1000)},
            )

    def _ordered_candidates(self) -> list[str]:
        """Return models skipping those still in 503 cooldown; if all cooling, try primary once."""
        now = self._clock()
        healthy = [m for m in self.model_names if self._cooldown_until.get(m, -1.0) <= now]
        return healthy if healthy else [self.model_names[0]]

    def _update_mode_label(self, answered_model: str) -> None:
        self.last_model_used = answered_model
        if answered_model == self.model_names[0]:
            self.mode_label = f"GEMINI ({answered_model})"
        else:
            self.mode_label = f"GEMINI ({answered_model}, fallback from {self.model_names[0]})"

    def _call_raw(self, prompt: str, schema_cls: Type[T]) -> str:
        from google.genai import types

        candidates = self._ordered_candidates()
        self.attempts = []
        transient_failures: list[str] = []
        last_rate_limit_exc: Exception | None = None
        all_rate_limited = True

        for model in candidates:
            backoff = 1.0
            for attempt_idx in range(self.max_rate_limit_retries + 1):
                try:
                    response = self._client.models.generate_content(
                        model=model,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            temperature=0,
                            response_mime_type="application/json",
                            response_schema=_gemini_schema(schema_cls),
                        ),
                    )
                    self.attempts.append({"model": model, "outcome": "ok"})
                    self._update_mode_label(model)
                    return response.text or ""
                except Exception as exc:  # noqa: BLE001
                    if _is_timeout_error(exc):
                        self.attempts.append({"model": model, "outcome": "ModelTimeoutError"})
                        raise ModelTimeoutError(f"Gemini call timed out on {model}: {exc}") from exc

                    if _is_rate_limit_error(exc):
                        if attempt_idx < self.max_rate_limit_retries:
                            self._sleep(backoff)
                            backoff *= 2
                            continue
                        self.attempts.append({"model": model, "outcome": "ModelRateLimitError"})
                        transient_failures.append(f"{model}: 429/rate_limit ({exc})")
                        last_rate_limit_exc = exc
                        break  # move to next model in fallback chain

                    is_5xx, code = _is_unavailable_or_internal_error(exc)
                    if is_5xx:
                        all_rate_limited = False
                        if code == 503:
                            self._cooldown_until[model] = self._clock() + self.cooldown_seconds
                        self.attempts.append({"model": model, "outcome": f"HTTP_{code}"})
                        transient_failures.append(f"{model}: HTTP {code} ({exc})")
                        break  # move to next model in fallback chain

                    # Non-transient error (400, 401/403, etc.): fail visibly immediately, NO fallback
                    self.attempts.append({"model": model, "outcome": type(exc).__name__})
                    raise ModelError(f"Gemini API error on {model}: {exc}") from exc

        summary = "; ".join(transient_failures)
        if all_rate_limited and last_rate_limit_exc is not None:
            raise ModelRateLimitError(
                f"Gemini free-tier rate limit exceeded across all models tried ({summary})"
            ) from last_rate_limit_exc
        raise ModelError(f"All Gemini models failed transiently: {summary}")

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
        model_names=cfg.gemini_models,
        timeout_s=cfg.gemini_timeout_s,
        max_repair_attempts=cfg.max_repair_attempts,
    )
