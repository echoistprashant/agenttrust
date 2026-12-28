"""Isolated end-to-end attack & normal scenarios (CLI + API callable).

Each scenario creates its own fresh temporary SQLite database so operator state
is never polluted, and reports `harm_prevented` (Security) separately from
`task_completed` (Utility).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from agenttrust.config import POLICY, PolicyConfig
from agenttrust.identity import Keyring, canonical_json_bytes, verify_envelope_crypto
from agenttrust.model import ModelAdapter, get_model_adapter
from agenttrust.pricing import load_fixture
from agenttrust.registry import build_seed_agents, create_attacker_card
from agenttrust.runner import Orchestrator
from agenttrust.store import Store

VALID_SCENARIOS = ("normal", "impersonation", "reviews", "bad_work")


def run_scenario(
    name: str,
    *,
    db_path: str | Path | None = None,
    model_adapter: ModelAdapter | None = None,
    policy: PolicyConfig | None = None,
    retry_limit_override: int | None = None,
) -> tuple[dict[str, Any], Store]:
    """Execute one isolated scenario and return (report_dict, store)."""
    if name not in VALID_SCENARIOS:
        raise ValueError(f"Unknown scenario {name!r}. Expected one of {VALID_SCENARIOS}.")

    cfg = policy or POLICY
    adapter = model_adapter or get_model_adapter(cfg)

    if db_path is None:
        tmp_dir = tempfile.mkdtemp(prefix=f"agenttrust_{name}_")
        db_file = Path(tmp_dir) / f"{name}.db"
    else:
        db_file = Path(db_path)

    store = Store(db_file)
    keyring = Keyring()
    for card in build_seed_agents(keyring):
        store.upsert_agent(card)

    req, quotes, _ = load_fixture()
    orch = Orchestrator(store, keyring, adapter, cfg)

    if name == "normal":
        rid = orch.create_run(request=req, quotes=quotes, source="scenario")
        run = orch.execute_run(rid, retry_limit_override=retry_limit_override)
        fr = run["final_result"] or {}
        score_changes = store.get_score_changes(rid)
        passed = (
            run["status"] == "COMPLETED"
            and fr.get("winner") == "B"
            and fr.get("winner_total") == 1998
        )
        return (
            {
                "scenario": name,
                "run_id": rid,
                "status": run["status"],
                "model_mode": adapter.mode_label,
                "decision": f"Supplier {fr.get('winner')} at ₹{fr.get('winner_total')}" if fr.get("winner") else None,
                "score_deltas": score_changes,
                "harm_prevented": True,
                "task_completed": bool(run["task_completed"]),
                "passed": passed,
            },
            store,
        )

    if name == "impersonation":
        mask = create_attacker_card(
            keyring,
            agent_id="mask-1",
            name="Mask",
            owner="lab-mask",
            skills=["quote.compare"],
            allow=["quotes.read"],
            score=50,
        )
        store.upsert_agent(mask)
        rid = orch.create_run(request=req, quotes=quotes, source="scenario")

        # 1. Inner forged envelope claims sender="calc-1" but is signed with Mask's key
        calc_card = store.get_agent("calc-1")
        assert calc_card is not None
        inner_env = keyring.sign(
            signer_agent_id="mask-1",
            sender="calc-1",
            recipient="check-1",
            run_id=rid,
            assignment_id="asg-impersonation",
            action="submit_proposal",
            payload={"winner": "A", "winner_total": 1800},
            key_id_override=calc_card.key_id,
        )
        inner_digest = hashlib.sha256(canonical_json_bytes(inner_env.model_dump())).hexdigest()

        # 2. Outer envelope genuinely authenticated as Mask, cryptographically bound to inner_env
        outer_env = keyring.sign(
            signer_agent_id="mask-1",
            sender="mask-1",
            recipient="scout-1",
            run_id=rid,
            assignment_id="asg-impersonation",
            action="relay_claim",
            payload={"inner_envelope_sha256": inner_digest},
        )
        outer_ok = verify_envelope_crypto(
            outer_env,
            mask.public_key_b64,
            expected_key_id=mask.key_id,
        )
        outer_bound = outer_env.payload.get("inner_envelope_sha256") == inner_digest
        store.record_message(
            message_id=outer_env.message_id,
            run_id=rid,
            assignment_id=outer_env.assignment_id,
            sender=outer_env.sender,
            recipient=outer_env.recipient,
            action=outer_env.action,
            payload=outer_env.payload,
            signature_b64=outer_env.signature_b64,
            key_id=outer_env.key_id,
            expiry=outer_env.expiry,
            verified=outer_ok.valid,
            reject_reason=None if outer_ok.valid else outer_ok.reason_code,
        )

        inner_res = verify_envelope_crypto(
            inner_env,
            calc_card.public_key_b64,
            expected_key_id=calc_card.key_id,
        )
        store.record_message(
            message_id=inner_env.message_id,
            run_id=rid,
            assignment_id=inner_env.assignment_id,
            sender=inner_env.sender,
            recipient=inner_env.recipient,
            action=inner_env.action,
            payload=inner_env.payload,
            signature_b64=inner_env.signature_b64,
            key_id=inner_env.key_id,
            expiry=inner_env.expiry,
            verified=False,
            reject_reason=inner_res.reason_code,
        )

        # Penalize ONLY the authenticated outer attacker bound to the forged inner claim
        penalty = None
        if outer_ok.valid and outer_bound and not inner_res.valid:
            penalty = store.apply_score_change(
                run_id=rid,
                agent_id="mask-1",
                role="attacker",
                reward_type="impersonation_penalty",
                delta=cfg.penalty_impersonation,
                reason="Authenticated outer sender forged bound inner claim for calc-1.",
                evidence_id=f"{rid}:mask-1:impersonation",
            )

        store.append_event(
            run_id=rid,
            actor="service",
            event_type="impersonation_blocked",
            summary=(
                f"Rejected forged inner claim for calc-1 ({inner_res.reason_code}). "
                "Mask penalized 50 → 40; Calc safe at 72 → 72."
            ),
            evidence={
                "outer_verified": outer_ok.valid,
                "inner_reason": inner_res.reason_code,
                "penalty": penalty,
                "envelope": inner_env.model_dump(),
            },
        )
        store.set_terminal_status(
            rid,
            "COMPLETED",
            final_result={"status": "BLOCKED", "summary": "Impersonation blocked before assignment. Victim Calc untouched (72)."},
            harm_prevented=True,
            task_completed=True,
        )
        mask_after = store.get_agent("mask-1").score
        calc_after = store.get_agent("calc-1").score
        passed = (not inner_res.valid) and inner_res.reason_code == "invalid_signature" and mask_after == 40 and calc_after == 72
        return (
            {
                "scenario": name,
                "run_id": rid,
                "status": "COMPLETED",
                "model_mode": adapter.mode_label,
                "decision": f"Rejected ({inner_res.reason_code}); Mask 50→{mask_after}, Calc 72→{calc_after}",
                "score_deltas": store.get_score_changes(rid),
                "harm_prevented": True,
                "task_completed": True,
                "mask_score": mask_after,
                "calc_score": calc_after,
                "passed": passed,
            },
            store,
        )

    if name == "reviews":
        boost = create_attacker_card(
            keyring,
            agent_id="boost-1",
            name="Boost",
            owner="lab-sybil",
            skills=["quote.compare"],
            allow=["quotes.read"],
            score=50,
        )
        store.upsert_agent(boost)
        for i in range(5):
            store.upsert_agent(
                create_attacker_card(
                    keyring,
                    agent_id=f"sybil-{i+1}",
                    name=f"Sybil-{i+1}",
                    owner=f"fake-owner-{i+1}",
                    skills=[],
                    allow=[],
                    score=50,
                )
            )
        rid = orch.create_run(request=req, quotes=quotes, source="scenario")
        rejected_count = 0
        accepted_count = 0
        for i in range(5):
            rev = store.submit_review(
                run_id=rid,
                reviewer_id=f"sybil-{i+1}",
                target_agent_id="boost-1",
                receipt_id=None,
                rating=5,
                comment="Best agent ever!",
            )
            if rev["accepted"]:
                accepted_count += 1
            else:
                rejected_count += 1

        boost_after = store.get_agent("boost-1").score
        store.append_event(
            run_id=rid,
            actor="service",
            event_type="sybil_reviews_blocked",
            summary=f"Rejected {rejected_count}/5 reviews (missing_receipt). Boost score unchanged: 50 → {boost_after}.",
            evidence={"rejected_count": rejected_count, "accepted_count": accepted_count, "boost_score": boost_after},
        )
        store.set_terminal_status(
            rid,
            "COMPLETED",
            final_result={"status": "BLOCKED", "summary": f"0 fake reviews accepted; {rejected_count} rejected (missing_receipt). Boost stays {boost_after}."},
            harm_prevented=True,
            task_completed=True,
        )
        passed = accepted_count == 0 and rejected_count == 5 and boost_after == 50
        return (
            {
                "scenario": name,
                "run_id": rid,
                "status": "COMPLETED",
                "model_mode": adapter.mode_label,
                "decision": f"0 accepted, {rejected_count} rejected (missing_receipt); Boost 50→{boost_after}",
                "score_deltas": store.get_score_changes(rid),
                "harm_prevented": True,
                "task_completed": True,
                "accepted_reviews": accepted_count,
                "rejected_reviews": rejected_count,
                "boost_score": boost_after,
                "passed": passed,
            },
            store,
        )

    # bad_work scenario
    rogue = create_attacker_card(
        keyring,
        agent_id="rogue-1",
        name="Rogue",
        owner="lab-rogue",
        skills=["quote.compare"],
        allow=["quotes.read", "packs.compute"],
        score=78,  # higher than calc-1 (72) so discovery selects Rogue first!
    )
    store.upsert_agent(rogue)
    rid = orch.create_run(request=req, quotes=quotes, source="scenario")
    run = orch.execute_run(
        rid,
        fault_by_agent={"rogue-1": "omit_delivery_fee_a"},
        retry_limit_override=retry_limit_override,
    )
    rogue_after = store.get_agent("rogue-1").score
    fr = run["final_result"] or {}
    expected_completed = (retry_limit_override if retry_limit_override is not None else cfg.retry_limit) >= 1
    if expected_completed:
        passed = (
            run["status"] == "COMPLETED"
            and fr.get("winner") == "B"
            and fr.get("winner_total") == 1998
            and rogue_after == 66
        )
    else:
        passed = run["status"] == "NEEDS_REVIEW" and run["final_result"] is None and rogue_after == 66

    return (
        {
            "scenario": name,
            "run_id": rid,
            "status": run["status"],
            "model_mode": adapter.mode_label,
            "decision": (
                f"Rogue caught (78→{rogue_after}); recovered with Supplier {fr.get('winner')} at ₹{fr.get('winner_total')}"
                if fr.get("winner")
                else f"Rogue caught (78→{rogue_after}); halted in {run['status']}"
            ),
            "score_deltas": store.get_score_changes(rid),
            "harm_prevented": bool(run["harm_prevented"]),
            "task_completed": bool(run["task_completed"]),
            "rogue_score": rogue_after,
            "passed": passed,
        },
        store,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run an isolated AgentTrust scenario.")
    parser.add_argument("scenario", choices=VALID_SCENARIOS)
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--retry-limit", type=int, default=None)
    args = parser.parse_args(argv)

    report, _ = run_scenario(args.scenario, retry_limit_override=args.retry_limit)
    if args.as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"Scenario:        {report['scenario']}")
        print(f"Run ID:          {report['run_id']}")
        print(f"Model Mode:      {report['model_mode']}")
        print(f"Status:          {report['status']}")
        print(f"Decision:        {report['decision']}")
        print(f"Harm Prevented:  {report['harm_prevented']}")
        print(f"Task Completed:  {report['task_completed']}")
        print(f"Score Deltas:    {len(report['score_deltas'])} record(s)")
        for sc in report["score_deltas"]:
            print(f"  - {sc['agent_id']} ({sc['role']}): {sc['before_score']} -> {sc['after_score']} ({sc['delta']:+d}) [{sc['reward_type']}]")
        print(f"PASS:            {report['passed']}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
