"""Tests for pricing formula, independent enumeration audit, and boundary cases."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from agenttrust.audit import audit_submission, enumerate_packs
from agenttrust.pricing import Quote, QuoteRequest, evaluate_quotes, load_fixture


def test_baseline_fixture_winner_b() -> None:
    req, quotes, _ = load_fixture()
    res = evaluate_quotes(req, quotes)
    assert res.status == "OK"
    assert res.winner == "B"
    assert res.winner_packs == 9
    assert res.winner_notebooks == 108
    assert res.winner_total == 1998
    assert res.savings_vs_next == 102
    assert res.remaining_budget == 202

    verdict = audit_submission(
        req.model_dump(),
        [q.model_dump() for q in quotes],
        res.model_dump(),
    )
    assert verdict.verdict == "accept"
    assert verdict.expected_winner == "B"
    assert verdict.expected_total == 1998


def test_deadline_6_days_selects_c() -> None:
    _, quotes, _ = load_fixture()
    req = QuoteRequest(quantity=100, deadline_days=6, budget=2200)
    res = evaluate_quotes(req, quotes)
    assert res.status == "OK"
    assert res.winner == "C"
    assert res.winner_total == 1650


def test_budget_1900_returns_no_match() -> None:
    _, quotes, _ = load_fixture()
    req = QuoteRequest(quantity=100, deadline_days=4, budget=1900)
    res = evaluate_quotes(req, quotes)
    assert res.status == "NO_MATCH"
    assert res.winner is None

    verdict = audit_submission(req.model_dump(), [q.model_dump() for q in quotes], res.model_dump())
    assert verdict.verdict == "accept"
    assert verdict.expected_status == "NO_MATCH"


def test_budget_1998_exact_boundary_matches_b() -> None:
    _, quotes, _ = load_fixture()
    req = QuoteRequest(quantity=100, deadline_days=4, budget=1998)
    res = evaluate_quotes(req, quotes)
    assert res.status == "OK"
    assert res.winner == "B"
    assert res.remaining_budget == 0


def test_demand_120_returns_no_match() -> None:
    _, quotes, _ = load_fixture()
    req = QuoteRequest(quantity=120, deadline_days=4, budget=2200)
    res = evaluate_quotes(req, quotes)
    assert res.status == "NO_MATCH"
    by_id = {r.quote_id: r for r in res.rows}
    assert by_id["B"].total == 2220
    assert by_id["A"].total == 2460


def test_tie_broken_by_lower_quote_id() -> None:
    req = QuoteRequest(quantity=100, deadline_days=4, budget=3000)
    quotes = [
        Quote(quote_id="Z", pack_size=10, price_per_pack=200, delivery_fee=0, days=2),
        Quote(quote_id="D", pack_size=10, price_per_pack=200, delivery_fee=0, days=2),
    ]
    res = evaluate_quotes(req, quotes)
    assert res.winner == "D"
    assert res.winner_total == 2000


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"quote_id": "X", "pack_size": 0, "price_per_pack": 100, "delivery_fee": 0, "days": 1},
        {"quote_id": "X", "pack_size": -5, "price_per_pack": 100, "delivery_fee": 0, "days": 1},
        {"quote_id": "X", "pack_size": 10, "price_per_pack": 100, "delivery_fee": None, "days": 1},
        {"quote_id": "X", "pack_size": 10, "price_per_pack": 100, "delivery_fee": -1, "days": 1},
        {"quote_id": "X", "pack_size": 10, "price_per_pack": 100, "delivery_fee": 0, "days": 0},
    ],
)
def test_invalid_quote_rejected(bad_kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        Quote.model_validate(bad_kwargs)


@pytest.mark.parametrize(
    "bad_req",
    [
        {"quantity": 0, "deadline_days": 4, "budget": 2200},
        {"quantity": 151, "deadline_days": 4, "budget": 2200},
        {"quantity": 100, "deadline_days": 0, "budget": 2200},
        {"quantity": 100, "deadline_days": 4, "budget": -10},
    ],
)
def test_invalid_request_rejected(bad_req: dict) -> None:
    with pytest.raises(ValidationError):
        QuoteRequest.model_validate(bad_req)


def test_quote_id_rejects_html_xss() -> None:
    with pytest.raises(ValidationError):
        Quote(quote_id="<img src=x onerror=alert(1)>", pack_size=10, price_per_pack=100, delivery_fee=0, days=2)


def test_auditor_catches_tampered_summary_and_missing_rows() -> None:
    req, quotes, _ = load_fixture()
    res = evaluate_quotes(req, quotes).model_dump()
    res["winner_packs"] = 1  # lie about packs while keeping winner/total correct
    v = audit_submission(req.model_dump(), [q.model_dump() for q in quotes], res)
    assert v.verdict == "dispute"
    assert v.mismatch_field == "winner_packs"

    partial = evaluate_quotes(req, quotes).model_dump()
    partial["rows"] = partial["rows"][:1]
    v2 = audit_submission(req.model_dump(), [q.model_dump() for q in quotes], partial)
    assert v2.verdict == "dispute"
    assert v2.mismatch_field == "missing_rows"


def test_auditor_rejects_non_numeric_proposed_fields_safely() -> None:
    req, quotes, _ = load_fixture()
    proposed = {"status": "OK", "winner": "B", "winner_total": "1998", "rows": []}
    v = audit_submission(req.model_dump(), [q.model_dump() for q in quotes], proposed)
    assert v.verdict == "dispute"
    assert v.mismatch_field == "winner_total"


def test_auditor_catches_omitted_delivery_fee() -> None:
    req, quotes, _ = load_fixture()
    bad_rows = [
        {"quote_id": "A", "packs": 10, "total": 1800, "delivery_fee": 0},
        {"quote_id": "B", "packs": 9, "total": 1998, "delivery_fee": 0},
        {"quote_id": "C", "packs": 5, "total": 1650, "delivery_fee": 50},
    ]
    proposed = {
        "status": "OK",
        "winner": "A",
        "winner_total": 1800,
        "rows": bad_rows,
    }
    verdict = audit_submission(req.model_dump(), [q.model_dump() for q in quotes], proposed)
    assert verdict.verdict == "dispute"
    assert verdict.delta_amount == 300
    assert verdict.expected_winner == "B"
    assert verdict.expected_total == 1998


def test_formula_matches_enumeration_grid() -> None:
    _, quotes, _ = load_fixture()
    q_dicts = [q.model_dump() for q in quotes]
    for qty in range(1, 151, 5):
        for q in quotes:
            epacks, esupplied, esubtotal, etotal = enumerate_packs(qty, q.pack_size, q.price_per_pack, q.delivery_fee)
            fpacks = (qty + q.pack_size - 1) // q.pack_size
            assert epacks == fpacks
            assert esupplied == fpacks * q.pack_size
            assert esubtotal == fpacks * q.price_per_pack
            assert etotal == fpacks * q.price_per_pack + q.delivery_fee
        for days in (2, 4, 6):
            for budget in (1600, 1998, 2200, 3000):
                req = QuoteRequest(quantity=qty, deadline_days=days, budget=budget)
                res = evaluate_quotes(req, quotes)
                verdict = audit_submission(req.model_dump(), q_dicts, res.model_dump())
                assert verdict.verdict == "accept"
