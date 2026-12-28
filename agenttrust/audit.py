"""Independent enumeration-based quote auditor (`packs.enumerate`).

Deliberately does NOT import `agenttrust.pricing` so that verification cannot
share a formula bug with the analyst's calculator.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


def _strict_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be a strict whole integer, got {type(value).__name__}.")
    return value


class AuditRow(BaseModel):
    """Independently enumerated quote calculation."""

    model_config = ConfigDict(frozen=True)

    quote_id: str
    packs: int
    notebooks_supplied: int
    subtotal: int
    delivery_fee: int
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
    expected_winner_packs: int | None = None
    expected_winner_notebooks: int | None = None
    expected_winner_days: int | None = None
    expected_savings_vs_next: int | None = None
    expected_remaining_budget: int | None = None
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
) -> tuple[int, int, int, int]:
    """Count whole packs from 1..quantity until stock >= quantity.

    Returns (packs, notebooks_supplied, subtotal, total_cost).
    """
    quantity = _strict_int(quantity, "quantity")
    pack_size = _strict_int(pack_size, "pack_size")
    price_per_pack = _strict_int(price_per_pack, "price_per_pack")
    delivery_fee = _strict_int(delivery_fee, "delivery_fee")
    if quantity <= 0 or pack_size <= 0 or price_per_pack <= 0 or delivery_fee < 0:
        raise ValueError("Invalid negative or zero input passed to enumerate_packs.")

    for packs in range(1, quantity + 1):
        supplied = packs * pack_size
        if supplied >= quantity:
            subtotal = packs * price_per_pack
            total = subtotal + delivery_fee
            return packs, supplied, subtotal, total

    raise RuntimeError("Enumeration failed to cover requested quantity.")


def _extract_field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _as_strict_int_or_none(value: Any) -> tuple[bool, int | None]:
    if value is None:
        return True, None
    if isinstance(value, bool) or not isinstance(value, int):
        return False, None
    return True, value


def audit_submission(
    request: dict[str, Any],
    quotes: list[dict[str, Any]],
    proposed: dict[str, Any],
) -> AuditVerdict:
    """Recompute all quotes independently from the read-only snapshot and verify proposal."""
    quantity = _strict_int(request["quantity"], "quantity")
    deadline_days = _strict_int(request["deadline_days"], "deadline_days")
    budget = _strict_int(request["budget"], "budget")

    expected_rows: list[AuditRow] = []
    eligible_rows: list[AuditRow] = []
    seen_ids: set[str] = set()

    for q in quotes:
        quote_id = str(_extract_field(q, "quote_id"))
        if quote_id in seen_ids:
            raise ValueError(f"Duplicate quote_id detected in audit snapshot: {quote_id!r}")
        seen_ids.add(quote_id)

        pack_size = _strict_int(_extract_field(q, "pack_size"), "pack_size")
        price_per_pack = _strict_int(_extract_field(q, "price_per_pack"), "price_per_pack")
        delivery_fee = _strict_int(_extract_field(q, "delivery_fee"), "delivery_fee")
        days = _strict_int(_extract_field(q, "days"), "days")

        packs, supplied, subtotal, total = enumerate_packs(quantity, pack_size, price_per_pack, delivery_fee)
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
            subtotal=subtotal,
            delivery_fee=delivery_fee,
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
    best = eligible_rows[0] if eligible_rows else None
    expected_winner = best.quote_id if best else None
    expected_total = best.total if best else None
    expected_winner_packs = best.packs if best else None
    expected_winner_notebooks = best.notebooks_supplied if best else None
    expected_winner_days = best.days if best else None
    expected_savings = (eligible_rows[1].total - best.total) if len(eligible_rows) > 1 and best else None
    expected_remaining = (budget - best.total) if best else None

    proposed_status = proposed.get("status")
    proposed_winner = proposed.get("winner")
    pt_ok, proposed_total = _as_strict_int_or_none(proposed.get("winner_total"))

    expected_by_id = {r.quote_id: r for r in expected_rows}

    def _dispute(field: str, reason: str, delta: int | None = None) -> AuditVerdict:
        return AuditVerdict(
            verdict="dispute",
            expected_status=expected_status,
            expected_winner=expected_winner,
            expected_total=expected_total,
            expected_winner_packs=expected_winner_packs,
            expected_winner_notebooks=expected_winner_notebooks,
            expected_winner_days=expected_winner_days,
            expected_savings_vs_next=expected_savings,
            expected_remaining_budget=expected_remaining,
            proposed_winner=proposed_winner if isinstance(proposed_winner, str) or proposed_winner is None else str(proposed_winner),
            proposed_total=proposed_total,
            mismatch_field=field,
            delta_amount=delta,
            reason=reason,
            expected_rows=expected_rows,
        )

    if not pt_ok:
        return _dispute("winner_total", "Proposed winner_total is not a valid whole integer.")

    # 1. Per-row integrity checks
    proposed_rows = proposed.get("rows")
    if proposed_rows is not None:
        if not isinstance(proposed_rows, list):
            return _dispute("rows", "Proposed rows must be a list.")
        seen_proposed_ids: set[str] = set()
        for prow in proposed_rows:
            if not isinstance(prow, dict):
                return _dispute("rows", "Each proposed row must be a JSON object.")
            qid = str(prow.get("quote_id"))
            if qid not in expected_by_id:
                return _dispute("unknown_quote", f"Proposed row references unknown quote_id {qid!r}.")
            if qid in seen_proposed_ids:
                return _dispute("duplicate_quote", f"Proposed rows contain duplicate quote_id {qid!r}.")
            seen_proposed_ids.add(qid)
            erow = expected_by_id[qid]

            for fld in ("packs", "notebooks_supplied", "subtotal", "delivery_fee", "total", "days"):
                if fld in prow and prow[fld] is not None:
                    ok, val = _as_strict_int_or_none(prow[fld])
                    if not ok:
                        return _dispute(fld, f"Quote {qid}: proposed {fld} is not a whole integer.")
                    expected_val = getattr(erow, fld)
                    if val != expected_val:
                        delta = abs(expected_val - val)
                        if fld == "total":
                            # Compare delivery_fee directly against snapshot
                            pfee = prow.get("delivery_fee")
                            field_name = "delivery_fee" if (pfee is not None and pfee != erow.delivery_fee) else "total"
                            return _dispute(
                                field_name,
                                f"Quote {qid}: proposed total ₹{val}, independent enumeration gives ₹{expected_val} (difference ₹{delta}).",
                                delta=delta,
                            )
                        return _dispute(
                            fld,
                            f"Quote {qid}: proposed {fld}={val}, expected {expected_val}.",
                            delta=delta,
                        )

            if "eligible" in prow and prow["eligible"] is not None:
                if not isinstance(prow["eligible"], bool) or prow["eligible"] != erow.eligible:
                    return _dispute("eligible", f"Quote {qid}: proposed eligible={prow['eligible']}, expected {erow.eligible}.")

        if seen_proposed_ids != set(expected_by_id.keys()):
            missing = sorted(set(expected_by_id.keys()) - seen_proposed_ids)
            return _dispute("missing_rows", f"Proposed rows omit quote_id(s): {', '.join(missing)}.")

    # 2. Check status, winner, winner total, and summary numeric fields
    if proposed_status != expected_status:
        return _dispute("status", f"Proposed status {proposed_status!r}, expected {expected_status!r}.")

    if proposed_winner != expected_winner:
        delta = None
        if proposed_winner in expected_by_id and proposed_total is not None:
            delta = abs(expected_by_id[proposed_winner].total - proposed_total)
        elif expected_total is not None and proposed_total is not None:
            delta = abs(expected_total - proposed_total)
        return _dispute("winner", f"Proposed winner {proposed_winner!r}, expected {expected_winner!r}.", delta=delta)

    if proposed_total != expected_total:
        delta = abs(expected_total - proposed_total) if (expected_total is not None and proposed_total is not None) else None
        return _dispute("total", f"Proposed total {proposed_total}, expected {expected_total}.", delta=delta)

    summary_checks = (
        ("winner_packs", expected_winner_packs),
        ("winner_notebooks", expected_winner_notebooks),
        ("winner_days", expected_winner_days),
        ("savings_vs_next", expected_savings),
        ("remaining_budget", expected_remaining),
    )
    for fld, expected_val in summary_checks:
        if fld in proposed:
            ok, val = _as_strict_int_or_none(proposed[fld])
            if not ok or val != expected_val:
                delta = abs(expected_val - val) if (ok and val is not None and expected_val is not None) else None
                return _dispute(fld, f"Proposed {fld}={proposed[fld]!r}, expected {expected_val!r}.", delta=delta)

    return AuditVerdict(
        verdict="accept",
        expected_status=expected_status,
        expected_winner=expected_winner,
        expected_total=expected_total,
        expected_winner_packs=expected_winner_packs,
        expected_winner_notebooks=expected_winner_notebooks,
        expected_winner_days=expected_winner_days,
        expected_savings_vs_next=expected_savings,
        expected_remaining_budget=expected_remaining,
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
