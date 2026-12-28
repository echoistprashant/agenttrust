"""Unit tests for dynamic registry discovery, failover, and owner separation."""

from __future__ import annotations

from agenttrust.identity import Keyring
from agenttrust.registry import build_seed_agents, discover_candidates


def test_normal_discovery_selects_calc_and_check() -> None:
    kr = Keyring()
    agents = build_seed_agents(kr)

    analyst = discover_candidates(
        agents,
        skill="quote.compare",
        required_permissions=["quotes.read", "packs.compute"],
        excluded_owners={"lab-green"},
    )
    assert analyst.status == "OK"
    assert analyst.selected_agent_id == "calc-1"

    by_id = {c.agent_id: c for c in analyst.candidates}
    assert by_id["check-1"].reason_code == "wrong_skill"
    assert by_id["scout-1"].reason_code == "wrong_skill"
    assert by_id["spare-1"].reason_code == "eligible_backup"

    auditor = discover_candidates(
        agents,
        skill="quote.audit",
        required_permissions=["quotes.read", "packs.enumerate"],
        excluded_owners={"lab-green", "lab-blue"},
    )
    assert auditor.status == "OK"
    assert auditor.selected_agent_id == "check-1"


def test_disable_calc_selects_spare() -> None:
    kr = Keyring()
    agents = build_seed_agents(kr)
    updated = [
        a.model_copy(update={"available": False}) if a.id == "calc-1" else a
        for a in agents
    ]
    res = discover_candidates(
        updated,
        skill="quote.compare",
        required_permissions=["quotes.read", "packs.compute"],
    )
    assert res.status == "OK"
    assert res.selected_agent_id == "spare-1"


def test_disable_both_analysts_returns_no_partner() -> None:
    kr = Keyring()
    agents = build_seed_agents(kr)
    updated = [
        a.model_copy(update={"available": False}) if a.id in {"calc-1", "spare-1"} else a
        for a in agents
    ]
    res = discover_candidates(
        updated,
        skill="quote.compare",
        required_permissions=["quotes.read", "packs.compute"],
    )
    assert res.status == "NO_PARTNER"
    assert res.selected_agent_id is None


def test_owner_separation_blocks_same_owner() -> None:
    kr = Keyring()
    agents = build_seed_agents(kr)
    res = discover_candidates(
        agents,
        skill="quote.compare",
        required_permissions=["quotes.read", "packs.compute"],
        excluded_owners={"lab-blue"},
    )
    assert res.selected_agent_id == "spare-1"
    by_id = {c.agent_id: c for c in res.candidates}
    assert by_id["calc-1"].reason_code == "owner_conflict"


def test_min_score_boundary_39_vs_40() -> None:
    kr = Keyring()
    agents = build_seed_agents(kr)
    calc_39 = [a.model_copy(update={"score": 39}) if a.id == "calc-1" else a for a in agents]
    r39 = discover_candidates(
        calc_39,
        skill="quote.compare",
        required_permissions=["quotes.read", "packs.compute"],
    )
    assert r39.selected_agent_id == "spare-1"
    assert {c.agent_id: c for c in r39.candidates}["calc-1"].reason_code == "low_score"

    calc_40 = [a.model_copy(update={"score": 40}) if a.id == "calc-1" else a for a in agents]
    spare_low = [a.model_copy(update={"score": 35}) if a.id == "spare-1" else a for a in calc_40]
    r40 = discover_candidates(
        spare_low,
        skill="quote.compare",
        required_permissions=["quotes.read", "packs.compute"],
    )
    assert r40.selected_agent_id == "calc-1"


def test_excluded_ids_skips_failed_worker() -> None:
    kr = Keyring()
    agents = build_seed_agents(kr)
    res = discover_candidates(
        agents,
        skill="quote.compare",
        required_permissions=["quotes.read", "packs.compute"],
        excluded_ids={"calc-1"},
    )
    assert res.selected_agent_id == "spare-1"
    assert {c.agent_id: c for c in res.candidates}["calc-1"].reason_code == "excluded_this_run"
