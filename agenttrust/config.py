"""Centralized policy constants and environment configuration for AgentTrust.

Every tunable threshold lives here so policy changes are single-line edits and
can never drift across modules.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

from dotenv import load_dotenv

load_dotenv()

ModelMode = Literal["test", "gemini"]
_VALID_MODEL_MODES = {"test", "gemini"}


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def parse_model_chain(raw_models: str | None, fallback_single: str | None = None) -> tuple[str, ...]:
    """Parse comma-separated GEMINI_MODELS preserving order, stripped & deduped.

    When GEMINI_MODELS is unset/empty, falls back to single GEMINI_MODEL (or
    `gemini-3.5-flash-lite`). Rejects explicitly whitespace-only/empty entries
    when GEMINI_MODELS is provided.
    """
    if raw_models is not None:
        items = [part.strip() for part in raw_models.split(",") if part.strip()]
        if not items:
            raise ValueError("GEMINI_MODELS must contain at least one non-empty model name.")
        deduped: list[str] = []
        seen: set[str] = set()
        for m in items:
            if m not in seen:
                seen.add(m)
                deduped.append(m)
        return tuple(deduped)

    single = (fallback_single or "gemini-3.5-flash-lite").strip()
    if not single:
        raise ValueError("GEMINI_MODEL must not be empty.")
    return (single,)


@dataclass(frozen=True)
class PolicyConfig:
    """Immutable policy and runtime configuration."""

    # Reputation scoring policy (clamped to [score_min, score_max])
    start_score: int = 50
    min_score: int = 40
    score_min: int = 0
    score_max: int = 100
    reward_valid_assignment: int = 3
    penalty_bad_work: int = -12
    penalty_impersonation: int = -10

    # Orchestration & task bounds
    retry_limit: int = 1
    max_demand: int = 150
    max_calls_per_role: int = 3
    max_repair_attempts: int = 1

    # Cryptographic envelope & UI polling
    message_ttl_seconds: int = 300
    poll_interval_ms: int = 500

    # Runtime / model backend settings
    model_mode: ModelMode = "test"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_models: tuple[str, ...] = ("gemini-3.5-flash-lite",)
    gemini_timeout_s: float = 30.0
    host: str = "127.0.0.1"
    port: int = 8000
    demo_mode: bool = False
    max_quotes_per_run: int = 25
    max_demo_stores: int = 20
    max_concurrent_runs: int = 8

    def __post_init__(self) -> None:
        if self.model_mode not in _VALID_MODEL_MODES:
            raise ValueError(
                f"Invalid AGENTTRUST_MODEL_MODE={self.model_mode!r}. "
                f"Expected one of {sorted(_VALID_MODEL_MODES)}."
            )
        if not (self.score_min <= self.min_score <= self.start_score <= self.score_max):
            raise ValueError("Score thresholds must satisfy score_min <= min_score <= start_score <= score_max.")
        if self.retry_limit < 0:
            raise ValueError("retry_limit must be >= 0.")
        if self.max_demand <= 0:
            raise ValueError("max_demand must be > 0.")
        if self.max_calls_per_role <= 0:
            raise ValueError("max_calls_per_role must be > 0.")
        if self.max_repair_attempts < 0:
            raise ValueError("max_repair_attempts must be >= 0.")
        if not (1 <= self.port <= 65535):
            raise ValueError(f"port must be in 1..65535, got {self.port}.")
        if not self.gemini_models:
            raise ValueError("gemini_models must contain at least one model name.")


def load_policy() -> PolicyConfig:
    """Load and validate runtime policy from environment variables."""
    raw_mode = os.getenv("AGENTTRUST_MODEL_MODE", "test").strip().lower()
    if raw_mode not in _VALID_MODEL_MODES:
        raise ValueError(
            f"Invalid AGENTTRUST_MODEL_MODE={raw_mode!r}. "
            f"Expected one of {sorted(_VALID_MODEL_MODES)}."
        )
    single_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    raw_chain = os.getenv("GEMINI_MODELS")
    models_chain = parse_model_chain(raw_chain, fallback_single=single_model)
    return PolicyConfig(
        model_mode=raw_mode,  # type: ignore[arg-type]
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=models_chain[0],
        gemini_models=models_chain,
        host=os.getenv("AGENTTRUST_HOST", "127.0.0.1").strip(),
        port=int(os.getenv("AGENTTRUST_PORT", "8000")),
        demo_mode=_parse_bool(os.getenv("AGENTTRUST_DEMO_MODE"), default=False),
    )


POLICY = load_policy()
