"""Fast formula-based quote calculator and strict input validation.

This module is the Analyst's tool (`packs.compute`). The independent Auditor
(`audit.py`) deliberately avoids importing this module.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agenttrust.config import POLICY


def _require_strict_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be a whole integer.")
    return value


class Quote(BaseModel):
    """Single supplier quote with strict integer pricing and delivery fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    quote_id: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    pack_size: int
    price_per_pack: int
    delivery_fee: int
    days: int
    supplier_name: str | None = None

    @field_validator("pack_size", "price_per_pack", "days", mode="before")
    @classmethod
    def _validate_positive_int(cls, v: object, info) -> int:
        iv = _require_strict_int(v, info.field_name)
        if iv <= 0:
            raise ValueError(f"{info.field_name} must be > 0.")
        return iv

    @field_validator("delivery_fee", mode="before")
    @classmethod
    def _validate_non_negative_int(cls, v: object, info) -> int:
        if v is None:
            raise ValueError("delivery_fee must not be missing or null.")
        iv = _require_strict_int(v, info.field_name)
        if iv < 0:
            raise ValueError("delivery_fee must be >= 0.")
        return iv


class QuoteRequest(BaseModel):
    """Confirmed user constraints for the notebook quote comparison task."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    quantity: int
    deadline_days: int
    budget: int

    @field_validator("quantity", "deadline_days", "budget", mode="before")
    @classmethod
    def _validate_positive_int(cls, v: object, info) -> int:
        iv = _require_strict_int(v, info.field_name)
        if iv <= 0:
            raise ValueError(f"{info.field_name} must be > 0.")
        return iv

    @field_validator("quantity")
    @classmethod
    def _validate_demand_cap(cls, v: int) -> int:
        if v > POLICY.max_demand:
            raise ValueError(f"quantity ({v}) exceeds demo demand cap ({POLICY.max_demand}).")
        return v


class QuoteEvaluationRow(BaseModel):
    """Evaluated breakdown for one supplier quote."""

    model_config = ConfigDict(frozen=True)

    quote_id: str
    pack_size: int
    price_per_pack: int
    delivery_fee: int
    days: int
    packs: int
    notebooks_supplied: int
    subtotal: int
    total: int
    eligible: bool
    exclusion_reasons: list[str]


class PricingResult(BaseModel):
    """Deterministic formula evaluation result."""

    model_config = ConfigDict(frozen=True)

    status: Literal["OK", "NO_MATCH"]
    winner: str | None
    winner_total: int | None
    winner_packs: int | None
    winner_notebooks: int | None
    winner_days: int | None
    savings_vs_next: int | None
    remaining_budget: int | None
    rows: list[QuoteEvaluationRow]


def load_fixture(path: str | Path = "fixtures/quotes.json") -> tuple[QuoteRequest, list[Quote], str]:
    """Load and validate the synthetic quotes fixture."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    req_raw = data["default_request"]
    request = QuoteRequest(
        quantity=req_raw["quantity"],
        deadline_days=req_raw["deadline_days"],
        budget=req_raw["budget"],
    )
    quotes = [Quote.model_validate(q) for q in data["quotes"]]
    prompt = req_raw.get("prompt", "")
    return request, quotes, prompt


def evaluate_quotes(request: QuoteRequest, quotes: list[Quote]) -> PricingResult:
    """Evaluate supplier quotes using ceiling division for whole packs."""
    if not quotes:
        raise ValueError("At least one quote is required.")

    seen_ids: set[str] = set()
    rows: list[QuoteEvaluationRow] = []
    eligible_rows: list[QuoteEvaluationRow] = []

    for q in quotes:
        if q.quote_id in seen_ids:
            raise ValueError(f"Duplicate quote_id detected: {q.quote_id!r}")
        seen_ids.add(q.quote_id)

        packs = (request.quantity + q.pack_size - 1) // q.pack_size
        notebooks = packs * q.pack_size
        subtotal = packs * q.price_per_pack
        total = subtotal + q.delivery_fee

        reasons: list[str] = []
        if q.days > request.deadline_days:
            reasons.append("over_deadline")
        if total > request.budget:
            reasons.append("over_budget")

        eligible = len(reasons) == 0
        row = QuoteEvaluationRow(
            quote_id=q.quote_id,
            pack_size=q.pack_size,
            price_per_pack=q.price_per_pack,
            delivery_fee=q.delivery_fee,
            days=q.days,
            packs=packs,
            notebooks_supplied=notebooks,
            subtotal=subtotal,
            total=total,
            eligible=eligible,
            exclusion_reasons=reasons,
        )
        rows.append(row)
        if eligible:
            eligible_rows.append(row)

    eligible_rows.sort(key=lambda r: (r.total, r.quote_id))

    if not eligible_rows:
        return PricingResult(
            status="NO_MATCH",
            winner=None,
            winner_total=None,
            winner_packs=None,
            winner_notebooks=None,
            winner_days=None,
            savings_vs_next=None,
            remaining_budget=None,
            rows=rows,
        )

    best = eligible_rows[0]
    savings = eligible_rows[1].total - best.total if len(eligible_rows) > 1 else None
    remaining = request.budget - best.total

    return PricingResult(
        status="OK",
        winner=best.quote_id,
        winner_total=best.total,
        winner_packs=best.packs,
        winner_notebooks=best.notebooks_supplied,
        winner_days=best.days,
        savings_vs_next=savings,
        remaining_budget=remaining,
        rows=rows,
    )
