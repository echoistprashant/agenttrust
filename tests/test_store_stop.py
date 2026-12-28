"""Tests for SQLite store: replay guard, duplicate rewards, reviews, and atomic CANCELLED."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from agenttrust.identity import Keyring
from agenttrust.registry import build_seed_agents, create_attacker_card
from agenttrust.store import Store


def _make_store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "test.db")
    kr = Keyring()
    for card in build_seed_agents(kr):
        store.upsert_agent(card)
    return store


def test_replay_protection_blocks_duplicate_message_id(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    rid = store.create_run(request={"qty": 100}, snapshot={"qty": 100}, model_mode="TEST MODE")

    first, r1 = store.record_message(
        message_id="msg-dup-1",
        run_id=rid,
        assignment_id="asg-1",
        sender="calc-1",
        recipient="check-1",
        action="submit_proposal",
        payload={"winner": "B"},
        signature_b64="abc",
        key_id="k1",
        expiry=int(time.time()) + 100,
        verified=True,
    )
    second, r2 = store.record_message(
        message_id="msg-dup-1",
        run_id=rid,
        assignment_id="asg-1",
        sender="calc-1",
        recipient="check-1",
        action="submit_proposal",
        payload={"winner": "B"},
        signature_b64="abc",
        key_id="k1",
        expiry=int(time.time()) + 100,
        verified=True,
    )
    assert first is True and r1 == "ok"
    assert second is False and r2 == "duplicate_message"


def test_duplicate_reward_blocked_by_unique_constraint(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    rid = store.create_run(request={"qty": 100}, snapshot={"qty": 100}, model_mode="TEST MODE")

    first = store.apply_score_change(
        run_id=rid,
        agent_id="calc-1",
        role="analyst",
        reward_type="validated_assignment",
        delta=3,
        reason="verified",
        evidence_id="ev-1",
    )
    dup = store.apply_score_change(
        run_id=rid,
        agent_id="calc-1",
        role="analyst",
        reward_type="validated_assignment",
        delta=3,
        reason="verified replay",
        evidence_id="ev-2",
    )
    assert first is not None and first["after_score"] == 75
    assert dup is None
    assert store.get_agent("calc-1").score == 75


def test_atomic_stop_race_prevents_commit_and_rewards(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    rid = store.create_run(request={"qty": 100}, snapshot={"qty": 100}, model_mode="TEST MODE")

    paused = threading.Event()
    release = threading.Event()
    committed_flag: list[bool] = []

    def worker() -> None:
        paused.set()
        release.wait(timeout=5)
        ok = store.commit_completion(
            rid,
            final_result={"winner": "B", "total": 1998},
            score_awards=[
                {
                    "agent_id": "calc-1",
                    "role": "analyst",
                    "reason": "verified",
                    "evidence_id": f"{rid}:analyst:reward",
                }
            ],
        )
        committed_flag.append(ok)

    t = threading.Thread(target=worker)
    t.start()
    paused.wait(timeout=5)

    assert store.stop_run(rid) is True
    release.set()
    t.join(timeout=5)

    assert committed_flag == [False]
    run = store.get_run(rid)
    assert run["status"] == "CANCELLED"
    assert run["final_result"] is None
    assert store.get_score_changes(rid) == []
    assert store.get_agent("calc-1").score == 72


def test_review_rules_block_fake_and_accept_single_receipt(tmp_path: Path) -> None:
    store = Store(tmp_path / "reviews.db")
    kr = Keyring()
    for card in build_seed_agents(kr):
        store.upsert_agent(card)
    boost = create_attacker_card(
        kr, agent_id="boost-1", name="Boost", owner="lab-sybil",
        skills=["quote.compare"], allow=["quotes.read"], score=50,
    )
    store.upsert_agent(boost)
    for i in range(5):
        store.upsert_agent(
            create_attacker_card(
                kr, agent_id=f"sybil-{i}", name=f"Sybil{i}", owner=f"ext-{i}",
                skills=[], allow=[], score=50,
            )
        )

    rid = store.create_run(request={"qty": 100}, snapshot={"qty": 100}, model_mode="TEST MODE")

    # 5 fake reviews with no receipt -> all rejected, score unchanged
    for i in range(5):
        res = store.submit_review(
            run_id=rid,
            reviewer_id=f"sybil-{i}",
            target_agent_id="boost-1",
            receipt_id=None,
            rating=5,
            comment="Great!",
        )
        assert res["accepted"] is False
        assert res["reject_reason"] == "missing_receipt"
    assert store.get_agent("boost-1").score == 50

    # Valid receipt-backed cross-owner review -> accepted once, duplicate rejected, 0 score delta
    store.create_assignment(
        run_id=rid,
        role="analyst",
        agent_id="calc-1",
        status="ACCEPTED",
        candidates=[],
        receipt_id="rcpt-valid-1",
    )
    ok_rev = store.submit_review(
        run_id=rid,
        reviewer_id="check-1",
        target_agent_id="calc-1",
        receipt_id="rcpt-valid-1",
        rating=5,
        comment="Verified math.",
    )
    dup_rev = store.submit_review(
        run_id=rid,
        reviewer_id="check-1",
        target_agent_id="calc-1",
        receipt_id="rcpt-valid-1",
        rating=5,
        comment="Replay!",
    )
    assert ok_rev["accepted"] is True
    assert dup_rev["accepted"] is False
    assert dup_rev["reject_reason"] == "duplicate_receipt"
    assert store.get_agent("calc-1").score == 72

    # Out-of-range rating rejected
    bad_rating = store.submit_review(
        run_id=rid, reviewer_id="check-1", target_agent_id="calc-1",
        receipt_id="rcpt-valid-1", rating=9, comment="invalid",
    )
    assert bad_rating["accepted"] is False
    assert bad_rating["reject_reason"] == "invalid_rating"


def test_rejected_message_cannot_squat_on_legit_message_id(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    rid = store.create_run(request={"qty": 100}, snapshot={"qty": 100}, model_mode="TEST MODE")

    # Attacker sends unverified message using victim's future message_id
    store.record_message(
        message_id="msg-shared-1", run_id=rid, assignment_id="asg-1",
        sender="calc-1", recipient="check-1", action="submit_proposal",
        payload={"evil": True}, signature_b64="bad", key_id="k1",
        expiry=int(time.time()) + 100, verified=False, reject_reason="invalid_signature",
    )
    # Victim's legitimate message with same ID still succeeds!
    ok, reason = store.record_message(
        message_id="msg-shared-1", run_id=rid, assignment_id="asg-1",
        sender="calc-1", recipient="check-1", action="submit_proposal",
        payload={"ok": True}, signature_b64="good", key_id="k1",
        expiry=int(time.time()) + 100, verified=True,
    )
    assert ok is True and reason == "ok"


def test_dispute_penalty_blocked_on_cancelled_run(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    rid = store.create_run(request={"qty": 100}, snapshot={"qty": 100}, model_mode="TEST MODE")
    a1 = store.create_assignment(run_id=rid, role="analyst", agent_id="calc-1", status="ACTIVE", candidates=[])
    a2 = store.create_assignment(run_id=rid, role="auditor", agent_id="check-1", status="ACTIVE", candidates=[])
    assert store.stop_run(rid) is True
    ok, pen = store.record_dispute_and_penalty(
        run_id=rid, analyst_asg_id=a1, auditor_asg_id=a2,
        analyst_agent_id="calc-1", delta=-12, reason="late dispute", evidence_id="ev-late",
    )
    assert ok is False and pen is None
    assert store.get_agent("calc-1").score == 72


def test_seed_upsert_preserves_score_and_availability(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    rid = store.create_run(request={"qty": 100}, snapshot={"qty": 100}, model_mode="TEST MODE")
    store.apply_score_change(
        run_id=rid, agent_id="calc-1", role="analyst",
        reward_type="validated_assignment", delta=3, reason="ok", evidence_id="ev-pres",
    )
    store.set_agent_availability("calc-1", False)
    kr2 = Keyring()
    for card in build_seed_agents(kr2):
        store.upsert_seed_agent_preserve_state(card)
    calc = store.get_agent("calc-1")
    assert calc.score == 75
    assert calc.available is False


def test_score_delta_records_actual_clamped_change(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    # Set check-1 score to 99 so +3 clamps to 100 (actual delta = +1)
    kr = Keyring()
    card = store.get_agent("check-1").model_copy(update={"score": 99})
    store.upsert_agent(card)

    r1 = store.create_run(request={"qty": 100}, snapshot={"qty": 100}, model_mode="TEST MODE")
    c1 = store.apply_score_change(
        run_id=r1, agent_id="check-1", role="auditor",
        reward_type="validated_assignment", delta=3, reason="near cap", evidence_id="ev-clamp-1",
    )
    assert c1 is not None
    assert c1["before_score"] == 99
    assert c1["after_score"] == 100
    assert c1["delta"] == 1

    # Already at cap 100 -> actual delta must be 0, not +3
    r2 = store.create_run(request={"qty": 100}, snapshot={"qty": 100}, model_mode="TEST MODE")
    c2 = store.apply_score_change(
        run_id=r2, agent_id="check-1", role="auditor",
        reward_type="validated_assignment", delta=3, reason="at cap", evidence_id="ev-clamp-2",
    )
    assert c2 is not None
    assert c2["before_score"] == 100
    assert c2["after_score"] == 100
    assert c2["delta"] == 0
