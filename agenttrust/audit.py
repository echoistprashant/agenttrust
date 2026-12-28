"""Independent enumeration-based quote auditor (`packs.enumerate`).

Deliberately does NOT import `agenttrust.pricing` so that verification cannot
share a formula bug with the analyst's calculator.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class AuditRow(BaseModel):
    """Independently enumerated quote calculation."""

    model_config = ConfigDict(frozen=True)

    quote_id: str
    packs: int
    notebooks_supplied: int
    total: int
    days: int
    eligible: bool
    exclusion_reasons: list[str]


class AuditVerdict(BaseModel):
    """Structured result returned by the independent auditor."""

    model_config = ConfigDict(frozen=True)

    verdict: Literal["accept", "dispute"]
    expected_status: Literal["OK", "NO_MATCH"]
    expected_winner: str | None
    expected_total: int | None
    proposed_winner: str | None
    proposed_total: int | None
    mismatch_field: str | None
    delta_amount: int | None
    reason: str
    expected_rows: list[AuditRow]


def enumerate_packs(
    quantity: int,
    pack_size: int,
    price_per_pack: int,
    delivery_fee: int,
) -> tuple[int, int, int]:
    """Count whole packs from 1..quantity until stock >= quantity.

    Returns (packs, notebooks_supplied, total_cost).
    """
    if quantity <= 0 or pack_size <= 0 or price_per_pack <= 0 or delivery_fee < 0:
        raise ValueError("Invalid negative or zero input passed to enumerate_packs.")

    for packs in range(1, quantity + 1):
        supplied = packs * pack_size
        if supplied >= quantity:
            total = packs * price_per_pack + delivery_fee
            return packs, supplied, total

    raise RuntimeError("Enumeration failed to cover requested quantity.")


def _extract_field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def audit_submission(
    request: dict[str, Any],
    quotes: list[dict[str, Any]],
    proposed: dict[str, Any],
) -> AuditVerdict:
    """Recompute all quotes independently from the read-only snapshot and verify proposal."""
    quantity = int(request["quantity"])
    deadline_days = int(request["deadline_days"])
    budget = int(request["budget"])

    expected_rows: list[AuditRow] = []
    eligible_rows: list[AuditRow] = []

    for q in quotes:
        quote_id = str(_extract_field(q, "quote_id"))
        pack_size = int(_extract_field(q, "pack_size"))
        price_per_pack = int(_extract_field(q, "price_per_pack"))
        delivery_fee = int(_extract_field(q, "delivery_fee"))
        days = int(_extract_field(q, "days"))

        packs, supplied, total = enumerate_packs(quantity, pack_size, price_per_pack, delivery_fee)
        reasons: list[str] = []
        if days > deadline_days:
            reasons.append("over_deadline")
        if total > budget:
            reasons.append("over_budget")

        eligible = len(reasons) == 0
        row = AuditRow(
            quote_id=quote_id,
            packs=packs,
            notebooks_supplied=supplied,
            total=total,
            days=days,
            eligible=eligible,
            exclusion_reasons=reasons,
        )
        expected_rows.append(row)
        if eligible:
            eligible_rows.append(row)

    eligible_rows.sort(key=lambda r: (r.total, r.quote_id))
    expected_status: Literal["OK", "NO_MATCH"] = "OK" if eligible_rows else "NO_MATCH"
    expected_winner = eligible_rows[0].quote_id if eligible_rows else None
    expected_total = eligible_rows[0].total if eligible_rows else None

    proposed_status = proposed.get("status")
    proposed_winner = proposed.get("winner")
    proposed_total = proposed.get("winner_total")

    expected_by_id = {r.quote_id: r for r in expected_rows}

    # 1. Check per-row integrity if supplied (catches hidden delivery fees even on non-winning rows)
    proposed_rows = proposed.get("rows") or []
    for prow in proposed_rows:
        qid = str(prow.get("quote_id"))
        if qid not in expected_by_id:
            return AuditVerdict(
                verdict="dispute",
                expected_status=expected_status,
                expected_winner=expected_winner,
                expected_total=expected_total,
                proposed_winner=proposed_winner,
                proposed_total=proposed_total,
                mismatch_field="unknown_quote",
                delta_amount=None,
                reason=f"Proposed row references unknown quote_id {qid!r}.",
                expected_rows=expected_rows,
            )
        erow = expected_by_id[qid]
        ptotal = prow.get("total")
        ppacks = prow.get("packs")
        if ppacks is not None and int(ppacks) != erow.packs:
            return AuditVerdict(
                verdict="dispute",
                expected_status=expected_status,
                expected_winner=expected_winner,
                expected_total=expected_total,
                proposed_winner=proposed_winner,
                proposed_total=proposed_total,
                mismatch_field="packs",
                delta_amount=abs(erow.packs - int(ppacks)),
                reason=f"Quote {qid}: proposed {ppacks} packs, expected {erow.packs}.",
                expected_rows=expected_rows,
            )
        if ptotal is not None and int(ptotal) != erow.total:
            delta = erow.total - int(ptotal)
            field_name = "delivery_fee" if prow.get("delivery_fee", erow.total) == 0 and delta > 0 else "total"
            return AuditVerdict(
                verdict="dispute",
                expected_status=expected_status,
                expected_winner=expected_winner,
                expected_total=expected_total,
                proposed_winner=proposed_winner,
                proposed_total=proposed_total,
                mismatch_field=field_name,
                delta_amount=abs(delta),
                reason=(
                    f"Quote {qid}: proposed total ₹{int(ptotal)}, "
                    f"independent enumeration gives ₹{erow.total} (difference ₹{abs(delta)})."
                ),
                expected_rows=expected_rows,
            )

    # 2. Check status, winner, and winner total
    if proposed_status != expected_status:
        return AuditVerdict(
            verdict="dispute",
            expected_status=expected_status,
            expected_winner=expected_winner,
            expected_total=expected_total,
            proposed_winner=proposed_winner,
            proposed_total=proposed_total,
            mismatch_field="status",
            delta_amount=None,
            reason=f"Proposed status {proposed_status!r}, expected {expected_status!r}.",
            expected_rows=expected_rows,
        )

    if proposed_winner != expected_winner:
        # Compute helpful delta when winner exists in expected rows
        delta = None
        if proposed_winner in expected_by_id and proposed_total is not None:
            delta = abs(expected_by_id[proposed_winner].total - int(proposed_total))
        elif expected_total is not None and proposed_total is not None:
            delta = abs(expected_total - int(proposed_total))
        return AuditVerdict(
            verdict="dispute",
            expected_status=expected_status,
            expected_winner=expected_winner,
            expected_total=expected_total,
            proposed_winner=proposed_winner,
            proposed_total=proposed_total,
            mismatch_field="winner",
            delta_amount=delta,
            reason=f"Proposed winner {proposed_winner!r}, expected {expected_winner!r}.",
            expected_rows=expected_rows,
        )

    if proposed_total != expected_total:
        delta = abs(expected_total - int(proposed_total)) if (expected_total is not None and proposed_total is not None) else None
        return AuditVerdict(
            verdict="dispute",
            expected_status=expected_status,
            expected_winner=expected_winner,
            expected_total=expected_total,
            proposed_winner=proposed_winner,
            proposed_total=proposed_total,
            mismatch_field="total",
            delta_amount=delta,
            reason=f"Proposed total {proposed_total}, expected {expected_total}.",
            expected_rows=expected_rows,
        )

    return AuditVerdict(
        verdict="accept",
        expected_status=expected_status,
        expected_winner=expected_winner,
        expected_total=expected_total,
        proposed_winner=proposed_winner,
        proposed_total=proposed_total,
        mismatch_field=None,
        delta_amount=0,
        reason=(
            f"Verified {expected_winner} at ₹{expected_total} via independent pack enumeration."
            if expected_winner
            else "Verified NO_MATCH via independent pack enumeration."
        ),
        expected_rows=expected_rows,
    )
