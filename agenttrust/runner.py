"""Authoritative control-plane orchestrator for AgentTrust.

Owns:
- Immutable read-only request/quote snapshots
- Dynamic agent discovery with owner separation
- Ed25519 signature, expiry, permission, and DB replay verification gates
- Independent numerical audit & blame-safe single-retry recovery
- Background execution & cooperative + atomic `CANCELLED` transitions
"""

from __future__ import annotations

import hashlib
import threading
import uuid
from typing import Any, Callable

from agenttrust.agents import CalcAgent, CheckAgent, ScoutAgent
from agenttrust.config import POLICY, PolicyConfig
from agenttrust.identity import Keyring, SignedEnvelope, canonical_json_bytes, verify_envelope_crypto
from agenttrust.model import ModelAdapter
from agenttrust.pricing import Quote, QuoteRequest
from agenttrust.registry import discover_candidates
from agenttrust.store import Store


class Orchestrator:
    """Runs multi-agent quote evaluations under strict control-plane governance."""

    def __init__(
        self,
        store: Store,
        keyring: Keyring,
        model: ModelAdapter,
        policy: PolicyConfig | None = None,
    ) -> None:
        self.store = store
        self.keyring = keyring
        self.model = model
        self.policy = policy or POLICY
        self._workers: dict[str, threading.Thread] = {}
        self._workers_lock = threading.Lock()

    def _verify_and_record(
        self,
        *,
        envelope: SignedEnvelope,
        expected_run_id: str,
        expected_assignment_id: str,
        required_permission: str,
    ) -> tuple[bool, str]:
        """Full verification gate: registry -> signature -> expiry -> assignment -> perm -> replay."""
        card = self.store.get_agent(envelope.sender)
        crypto_res = verify_envelope_crypto(
            envelope,
            card.public_key_b64 if card else None,
            expected_key_id=card.key_id if card else None,
            sender_verified=card.verified if card else False,
        )
        if not crypto_res.valid:
            self.store.record_message(
                message_id=envelope.message_id,
                run_id=envelope.run_id,
                assignment_id=envelope.assignment_id,
                sender=envelope.sender,
                recipient=envelope.recipient,
                action=envelope.action,
                payload=envelope.payload,
                signature_b64=envelope.signature_b64,
                key_id=envelope.key_id,
                expiry=envelope.expiry,
                verified=False,
                reject_reason=crypto_res.reason_code,
            )
            return False, crypto_res.reason_code

        assert card is not None
        if envelope.run_id != expected_run_id or envelope.assignment_id != expected_assignment_id:
            reason = "assignment_mismatch"
        elif required_permission not in card.allow:
            reason = "missing_permission"
        else:
            reason = "ok"

        accepted, db_reason = self.store.record_message(
            message_id=envelope.message_id,
            run_id=envelope.run_id,
            assignment_id=envelope.assignment_id,
            sender=envelope.sender,
            recipient=envelope.recipient,
            action=envelope.action,
            payload=envelope.payload,
            signature_b64=envelope.signature_b64,
            key_id=envelope.key_id,
            expiry=envelope.expiry,
            verified=(reason == "ok"),
            reject_reason=None if reason == "ok" else reason,
        )
        if not accepted:
            return False, db_reason
        return (reason == "ok"), reason

    def create_run(
        self,
        *,
        request: QuoteRequest,
        quotes: list[Quote],
        source: str = "operator",
        run_id: str | None = None,
    ) -> str:
        req_dict = request.model_dump()
        quotes_list = [q.model_dump() for q in quotes]
        snapshot = {"request": req_dict, "quotes": quotes_list}
        input_hash = hashlib.sha256(canonical_json_bytes(snapshot)).hexdigest()
        rid = self.store.create_run(
            request=req_dict,
            snapshot=snapshot,
            input_hash=input_hash,
            model_mode=self.model.mode_label,
            source=source,
            run_id=run_id,
        )
        self.store.append_event(
            run_id=rid,
            actor="service",
            event_type="snapshot_created",
            summary=(
                f"Confirmed constraints saved (qty={request.quantity}, "
                f"days={request.deadline_days}, budget=₹{request.budget}). Mode: {self.model.mode_label}."
            ),
            evidence={"request": req_dict, "quote_count": len(quotes_list), "model_mode": self.model.mode_label},
        )
        return rid

    def start_run_background(
        self,
        run_id: str,
        *,
        fault_by_agent: dict[str, str] | None = None,
        retry_limit_override: int | None = None,
        before_commit_hook: Callable[[str], None] | None = None,
    ) -> threading.Thread:
        thread = threading.Thread(
            target=self.execute_run,
            kwargs={
                "run_id": run_id,
                "fault_by_agent": fault_by_agent,
                "retry_limit_override": retry_limit_override,
                "before_commit_hook": before_commit_hook,
            },
            daemon=True,
        )
        with self._workers_lock:
            self._workers[run_id] = thread
        thread.start()
        return thread

    def active_worker_count(self) -> int:
        with self._workers_lock:
            return sum(1 for t in self._workers.values() if t.is_alive())

    def stop_run(self, run_id: str) -> bool:
        return self.store.stop_run(run_id)

    def execute_run(
        self,
        run_id: str,
        *,
        fault_by_agent: dict[str, str] | None = None,
        retry_limit_override: int | None = None,
        before_commit_hook: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Execute a run synchronously (called directly in tests or inside a background worker)."""
        faults = fault_by_agent or {}
        max_retries = self.policy.retry_limit if retry_limit_override is None else retry_limit_override

        try:
            run = self.store.get_run(run_id)
            if run is None:
                raise ValueError(f"Unknown run_id {run_id!r}")
            if not self.store.is_run_active(run_id):
                return run

            snapshot = run["snapshot"]
            snap_req = snapshot["request"]
            snap_quotes = snapshot["quotes"]

            # 1. Discover Scout (Planner)
            agents = self.store.list_agents()
            scout_disc = discover_candidates(
                agents,
                skill="quote.plan",
                required_permissions=["registry.query", "task.brief"],
                min_score=self.policy.min_score,
            )
            if scout_disc.status != "OK" or scout_disc.selected_agent_id is None:
                self.store.append_event(
                    run_id=run_id,
                    actor="registry",
                    event_type="no_partner",
                    summary="No qualified planner (quote.plan) found.",
                    evidence={"candidates": [c.model_dump() for c in scout_disc.candidates]},
                )
                self.store.set_terminal_status(run_id, "NO_PARTNER", harm_prevented=True, task_completed=False)
                return self.store.get_run(run_id)  # type: ignore[return-value]

            scout_card = self.store.get_agent(scout_disc.selected_agent_id)
            assert scout_card is not None
            scout_asg_id = self.store.create_assignment(
                run_id=run_id,
                role="planner",
                agent_id=scout_card.id,
                status="ACTIVE",
                candidates=[c.model_dump() for c in scout_disc.candidates],
            )
            scout = ScoutAgent(scout_card, self.keyring, self.model)

            if not self.store.is_run_active(run_id):
                return self.store.get_run(run_id)  # type: ignore[return-value]

            plan = scout.plan_request(snap_req)
            self.store.append_event(
                run_id=run_id,
                actor=scout_card.name,
                event_type="plan_created",
                summary=f"Scout validated request constraints and emitted action='{plan.action}'.",
                evidence={"plan": plan.model_dump()},
            )
            if plan.action == "clarify":
                self.store.set_terminal_status(
                    run_id,
                    "NEEDS_REVIEW",
                    final_result={"status": "NEEDS_CLARIFICATION", "summary": plan.clarification_question},
                    harm_prevented=True,
                    task_completed=False,
                )
                return self.store.get_run(run_id)  # type: ignore[return-value]

            # 2. Analyst -> Auditor loop with bounded retry on bad work
            excluded_ids: set[str] = set()
            retries_used = 0
            harm_prevented = True
            attempt = 0

            while True:
                attempt += 1
                if not self.store.is_run_active(run_id):
                    return self.store.get_run(run_id)  # type: ignore[return-value]

                agents = self.store.list_agents()
                analyst_disc = discover_candidates(
                    agents,
                    skill="quote.compare",
                    required_permissions=["quotes.read", "packs.compute"],
                    excluded_ids=excluded_ids,
                    excluded_owners={scout_card.owner},
                    min_score=self.policy.min_score,
                )
                if analyst_disc.status != "OK" or analyst_disc.selected_agent_id is None:
                    self.store.append_event(
                        run_id=run_id,
                        actor="registry",
                        event_type="no_partner",
                        summary="No qualified analyst (quote.compare) available.",
                        evidence={"candidates": [c.model_dump() for c in analyst_disc.candidates]},
                    )
                    status = "NEEDS_REVIEW" if retries_used > 0 else "NO_PARTNER"
                    self.store.set_terminal_status(
                        run_id, status, harm_prevented=harm_prevented, task_completed=False
                    )
                    return self.store.get_run(run_id)  # type: ignore[return-value]

                analyst_card = self.store.get_agent(analyst_disc.selected_agent_id)
                assert analyst_card is not None
                analyst_asg_id = self.store.create_assignment(
                    run_id=run_id,
                    role="analyst",
                    agent_id=analyst_card.id,
                    status="ACTIVE",
                    candidates=[c.model_dump() for c in analyst_disc.candidates],
                )
                self.store.append_event(
                    run_id=run_id,
                    actor="registry",
                    event_type="analyst_selected",
                    summary=f"Selected {analyst_card.name} ({analyst_card.id}, score {analyst_card.score}) for quote.compare.",
                    evidence={
                        "attempt": attempt,
                        "selected": analyst_card.id,
                        "candidates": [c.model_dump() for c in analyst_disc.candidates],
                    },
                )

                auditor_disc = discover_candidates(
                    agents,
                    skill="quote.audit",
                    required_permissions=["quotes.read", "packs.enumerate"],
                    excluded_owners={scout_card.owner, analyst_card.owner},
                    min_score=self.policy.min_score,
                )
                if auditor_disc.status != "OK" or auditor_disc.selected_agent_id is None:
                    self.store.append_event(
                        run_id=run_id,
                        actor="registry",
                        event_type="no_partner",
                        summary="No qualified auditor (quote.audit) available with distinct owner.",
                        evidence={"candidates": [c.model_dump() for c in auditor_disc.candidates]},
                    )
                    self.store.set_terminal_status(
                        run_id, "NO_PARTNER", harm_prevented=harm_prevented, task_completed=False
                    )
                    return self.store.get_run(run_id)  # type: ignore[return-value]

                auditor_card = self.store.get_agent(auditor_disc.selected_agent_id)
                assert auditor_card is not None
                auditor_asg_id = self.store.create_assignment(
                    run_id=run_id,
                    role="auditor",
                    agent_id=auditor_card.id,
                    status="ACTIVE",
                    candidates=[c.model_dump() for c in auditor_disc.candidates],
                )

                if not self.store.is_run_active(run_id):
                    return self.store.get_run(run_id)  # type: ignore[return-value]

                # 3. Signed Analyst proposal
                analyst = CalcAgent(analyst_card, self.keyring, self.model)
                prop_env, prop_payload, _ = analyst.propose(
                    run_id=run_id,
                    assignment_id=analyst_asg_id,
                    recipient_id=auditor_card.id,
                    request_dict=snap_req,
                    quotes_list=snap_quotes,
                    fault_mode=faults.get(analyst_card.id),
                )
                prop_ok, prop_reason = self._verify_and_record(
                    envelope=prop_env,
                    expected_run_id=run_id,
                    expected_assignment_id=analyst_asg_id,
                    required_permission="packs.compute",
                )
                self.store.append_event(
                    run_id=run_id,
                    actor=analyst_card.name,
                    event_type="proposal_submitted",
                    summary=(
                        f"{analyst_card.name} proposed "
                        + (
                            f"Supplier {prop_payload['winner']} at ₹{prop_payload['winner_total']}."
                            if prop_payload.get("winner")
                            else "NO_MATCH."
                        )
                        + f" Signature: {prop_reason}."
                    ),
                    evidence={
                        "verified": prop_ok,
                        "reason_code": prop_reason,
                        "envelope": prop_env.model_dump(),
                    },
                )
                if not prop_ok:
                    self.store.update_assignment_status(analyst_asg_id, "REJECTED")
                    self.store.set_terminal_status(
                        run_id, "NEEDS_REVIEW", harm_prevented=True, task_completed=False
                    )
                    return self.store.get_run(run_id)  # type: ignore[return-value]

                if not self.store.is_run_active(run_id):
                    return self.store.get_run(run_id)  # type: ignore[return-value]

                # 4. Independent Audit
                auditor = CheckAgent(auditor_card, self.keyring, self.model)
                audit_env, audit_verdict, _ = auditor.audit(
                    run_id=run_id,
                    assignment_id=auditor_asg_id,
                    recipient_id=scout_card.id,
                    snapshot_request=snap_req,
                    snapshot_quotes=snap_quotes,
                    proposed_payload=prop_payload,
                )
                aud_ok, aud_reason = self._verify_and_record(
                    envelope=audit_env,
                    expected_run_id=run_id,
                    expected_assignment_id=auditor_asg_id,
                    required_permission="packs.enumerate",
                )
                if not aud_ok:
                    self.store.update_assignment_status(auditor_asg_id, "REJECTED")
                    self.store.set_terminal_status(
                        run_id, "NEEDS_REVIEW", harm_prevented=True, task_completed=False
                    )
                    return self.store.get_run(run_id)  # type: ignore[return-value]

                if audit_verdict.verdict == "accept":
                    self.store.append_event(
                        run_id=run_id,
                        actor=auditor_card.name,
                        event_type="audit_accepted",
                        summary=audit_verdict.reason,
                        evidence={
                            "verdict": audit_verdict.model_dump(),
                            "envelope": audit_env.model_dump(),
                        },
                    )
                    # Build final result EXCLUSIVELY from auditor-verified fields
                    verified_payload = {
                        "status": audit_verdict.expected_status,
                        "winner": audit_verdict.expected_winner,
                        "winner_total": audit_verdict.expected_total,
                        "winner_packs": audit_verdict.expected_winner_packs,
                        "winner_notebooks": audit_verdict.expected_winner_notebooks,
                        "winner_days": audit_verdict.expected_winner_days,
                        "savings_vs_next": audit_verdict.expected_savings_vs_next,
                        "remaining_budget": audit_verdict.expected_remaining_budget,
                        "rows": [r.model_dump() for r in audit_verdict.expected_rows],
                    }
                    summary_text = scout.summarize_verified(verified_payload)
                    final_result = {
                        **verified_payload,
                        "summary": summary_text,
                        "model_mode": self.model.mode_label,
                        "selected_analyst": analyst_card.id,
                        "selected_auditor": auditor_card.id,
                        "selected_planner": scout_card.id,
                        "retries_used": retries_used,
                    }

                    if before_commit_hook is not None:
                        before_commit_hook(run_id)

                    # Atomic final commit checking run is still ACTIVE
                    is_no_match = audit_verdict.expected_status == "NO_MATCH"
                    input_hash = hashlib.sha256(canonical_json_bytes(snapshot)).hexdigest()
                    skip_reward_reason: str | None = None
                    if run["source"] == "operator":
                        if is_no_match:
                            skip_reward_reason = "No points awarded: operator run ended in NO_MATCH."
                        elif self.store.has_rewarded_operator_run(input_hash):
                            skip_reward_reason = (
                                "No points awarded: duplicate operator input already rewarded."
                            )

                    if skip_reward_reason is not None:
                        score_awards: list[dict[str, Any]] = []
                    else:
                        score_awards = [
                            {
                                "agent_id": scout_card.id,
                                "role": "planner",
                                "reward_type": "validated_assignment",
                                "delta": self.policy.reward_valid_assignment,
                                "reason": "Validated planning and discovery.",
                                "evidence_id": f"{run_id}:planner:{scout_asg_id}:reward",
                            },
                            {
                                "agent_id": analyst_card.id,
                                "role": "analyst",
                                "reward_type": "validated_assignment",
                                "delta": self.policy.reward_valid_assignment,
                                "reason": "Independently verified quote calculation.",
                                "evidence_id": f"{run_id}:analyst:{analyst_asg_id}:reward",
                            },
                            {
                                "agent_id": auditor_card.id,
                                "role": "auditor",
                                "reward_type": "validated_assignment",
                                "delta": self.policy.reward_valid_assignment,
                                "reason": "Completed independent enumeration audit.",
                                "evidence_id": f"{run_id}:auditor:{auditor_asg_id}:reward",
                            },
                        ]
                    committed = self.store.commit_completion(
                        run_id,
                        final_result,
                        score_awards,
                        accepted_assignment_ids=[scout_asg_id, analyst_asg_id, auditor_asg_id],
                        status="NO_MATCH" if is_no_match else "COMPLETED",
                        harm_prevented=harm_prevented,
                        task_completed=not is_no_match,
                    )
                    if not committed:
                        return self.store.get_run(run_id)  # type: ignore[return-value]

                    if skip_reward_reason is not None:
                        self.store.append_event(
                            run_id=run_id,
                            actor="service",
                            event_type="reward_skipped",
                            summary=skip_reward_reason,
                            evidence={"input_hash": input_hash, "source": run["source"]},
                        )

                    self.store.append_event(
                        run_id=run_id,
                        actor="service",
                        event_type="no_match" if is_no_match else "run_completed",
                        summary=summary_text,
                        evidence={"final_result": final_result},
                    )
                    return self.store.get_run(run_id)  # type: ignore[return-value]

                # DISPUTE branch: atomically blame authenticated culprit ONLY if still ACTIVE
                disputed_ok, penalty = self.store.record_dispute_and_penalty(
                    run_id=run_id,
                    analyst_asg_id=analyst_asg_id,
                    auditor_asg_id=auditor_asg_id,
                    analyst_agent_id=analyst_card.id,
                    delta=self.policy.penalty_bad_work,
                    reason=f"Audit dispute: {audit_verdict.reason}",
                    evidence_id=f"{run_id}:{analyst_asg_id}:bad_work",
                )
                if not disputed_ok:
                    return self.store.get_run(run_id)  # type: ignore[return-value]
                self.store.append_event(
                    run_id=run_id,
                    actor=auditor_card.name,
                    event_type="audit_dispute",
                    summary=f"REJECTED {analyst_card.name}'s proposal! {audit_verdict.reason}",
                    evidence={
                        "verdict": audit_verdict.model_dump(),
                        "proposed_winner": prop_payload.get("winner"),
                        "proposed_total": prop_payload.get("winner_total"),
                        "penalty": penalty,
                        "envelope": audit_env.model_dump(),
                    },
                )
                excluded_ids.add(analyst_card.id)

                if retries_used >= max_retries or not self.store.is_run_active(run_id):
                    self.store.append_event(
                        run_id=run_id,
                        actor="service",
                        event_type="needs_review",
                        summary=(
                            f"Retry limit ({max_retries}) reached after dispute. "
                            "Unverified proposal blocked; run marked NEEDS_REVIEW."
                        ),
                        evidence={"retries_used": retries_used, "max_retries": max_retries},
                    )
                    self.store.set_terminal_status(
                        run_id,
                        "NEEDS_REVIEW",
                        final_result=None,
                        harm_prevented=True,
                        task_completed=False,
                    )
                    return self.store.get_run(run_id)  # type: ignore[return-value]

                retries_used += 1
                self.store.increment_retry(run_id)
                self.store.append_event(
                    run_id=run_id,
                    actor="service",
                    event_type="retry_triggered",
                    summary=f"Excluded {analyst_card.name}; triggering retry {retries_used}/{max_retries}.",
                    evidence={"excluded_ids": sorted(excluded_ids)},
                )
        except Exception as exc:  # noqa: BLE001
            if self.store.is_run_active(run_id):
                try:
                    self.store.append_event(
                        run_id=run_id,
                        actor="service",
                        event_type="run_failed",
                        summary=f"Run failed visibly: {type(exc).__name__}: {exc}",
                        evidence={"error": str(exc)},
                    )
                finally:
                    self.store.set_terminal_status(run_id, "FAILED", harm_prevented=True, task_completed=False)
            return self.store.get_run(run_id)  # type: ignore[return-value]
        finally:
            with self._workers_lock:
                self._workers.pop(run_id, None)
