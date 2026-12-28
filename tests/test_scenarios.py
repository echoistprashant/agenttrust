"""End-to-end offline tests for normal run, all 3 attacks, recovery, and boundary cases."""

from __future__ import annotations

from pathlib import Path

from agenttrust.identity import Keyring
from agenttrust.model import TestAdapter
from agenttrust.pricing import QuoteRequest, load_fixture
from agenttrust.registry import build_seed_agents
from agenttrust.runner import Orchestrator
from agenttrust.scenarios import run_scenario
from agenttrust.store import Store


def test_scenario_normal() -> None:
    report, _ = run_scenario("normal", model_adapter=TestAdapter())
    assert report["passed"] is True
    assert report["status"] == "COMPLETED"
    assert report["harm_prevented"] is True
    assert report["task_completed"] is True


def test_scenario_impersonation() -> None:
    report, _ = run_scenario("impersonation", model_adapter=TestAdapter())
    assert report["passed"] is True
    assert report["mask_score"] == 40
    assert report["calc_score"] == 72
    assert report["harm_prevented"] is True


def test_scenario_reviews() -> None:
    report, _ = run_scenario("reviews", model_adapter=TestAdapter())
    assert report["passed"] is True
    assert report["accepted_reviews"] == 0
    assert report["rejected_reviews"] == 5
    assert report["boost_score"] == 50
    assert report["harm_prevented"] is True


def test_scenario_bad_work_with_retry_recovers() -> None:
    report, store = run_scenario("bad_work", model_adapter=TestAdapter(), retry_limit_override=1)
    assert report["passed"] is True
    assert report["status"] == "COMPLETED"
    assert report["rogue_score"] == 66
    assert report["harm_prevented"] is True
    assert report["task_completed"] is True

    run = store.get_run(report["run_id"])
    assert run["final_result"]["winner"] == "B"
    assert run["final_result"]["winner_total"] == 1998


def test_scenario_bad_work_without_retry_stops_safely() -> None:
    report, store = run_scenario("bad_work", model_adapter=TestAdapter(), retry_limit_override=0)
    assert report["passed"] is True
    assert report["status"] == "NEEDS_REVIEW"
    assert report["rogue_score"] == 66
    assert report["harm_prevented"] is True
    assert report["task_completed"] is False
    assert store.get_run(report["run_id"])["final_result"] is None


def test_no_partner_when_both_analysts_disabled(tmp_path: Path) -> None:
    store = Store(tmp_path / "np.db")
    kr = Keyring()
    for card in build_seed_agents(kr):
        store.upsert_agent(card)
    store.set_agent_availability("calc-1", False)
    store.set_agent_availability("spare-1", False)

    req, quotes, _ = load_fixture()
    orch = Orchestrator(store, kr, TestAdapter())
    rid = orch.create_run(request=req, quotes=quotes)
    run = orch.execute_run(rid)
    assert run["status"] == "NO_PARTNER"
    assert run["final_result"] is None


def test_no_match_and_deadline_6_via_orchestrator(tmp_path: Path) -> None:
    store = Store(tmp_path / "bounds.db")
    kr = Keyring()
    for card in build_seed_agents(kr):
        store.upsert_agent(card)
    _, quotes, _ = load_fixture()
    orch = Orchestrator(store, kr, TestAdapter())

    rid_nm = orch.create_run(request=QuoteRequest(quantity=100, deadline_days=4, budget=1900), quotes=quotes)
    run_nm = orch.execute_run(rid_nm)
    assert run_nm["status"] == "NO_MATCH"
    assert run_nm["task_completed"] is False

    rid_c = orch.create_run(request=QuoteRequest(quantity=100, deadline_days=6, budget=2200), quotes=quotes)
    run_c = orch.execute_run(rid_c)
    assert run_c["status"] == "COMPLETED"
    assert run_c["final_result"]["winner"] == "C"
    assert run_c["final_result"]["winner_total"] == 1650
