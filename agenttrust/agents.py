"""Distinct Scout, Calc/Spare, and Check agent role implementations.

Each role:
- Holds its own least-privilege permission list (checked before any tool call).
- Is capped at `POLICY.max_calls_per_role` model calls per invocation.
- Signs its structured output with its own Ed25519 private key via `Keyring`.
- Renders final numbers strictly from verified tool/audit fields.
"""

from __future__ import annotations

from typing import Any

from agenttrust.audit import AuditVerdict, audit_submission
from agenttrust.config import POLICY
from agenttrust.identity import Keyring, SignedEnvelope
from agenttrust.model import ModelAdapter
from agenttrust.pricing import Quote, QuoteRequest, evaluate_quotes
from agenttrust.registry import AgentCard
from agenttrust.schemas import CalcDecision, CheckVerdict, ScoutPlan


class RoleCallLimitError(RuntimeError):
    """Raised when an agent role exceeds its permitted model call cap."""


def _require_permission(card: AgentCard, permission: str) -> None:
    if permission not in card.allow:
        raise PermissionError(
            f"Agent {card.id!r} ({card.name}) lacks required permission {permission!r}. "
            f"Allowed: {card.allow}"
        )


def _format_verified_summary(verified_result: dict[str, Any]) -> str:
    """Render deterministic summary strictly from verified structured fields."""
    if verified_result.get("status") == "NO_MATCH":
        return (
            "No single supplier satisfies all confirmed constraints "
            "(deadline and budget). Please relax one constraint and retry."
        )
    winner = verified_result["winner"]
    packs = verified_result["winner_packs"]
    notebooks = verified_result["winner_notebooks"]
    total = verified_result["winner_total"]
    days = verified_result["winner_days"]
    remaining = verified_result["remaining_budget"]
    savings = verified_result.get("savings_vs_next")
    savings_txt = f" Saves ₹{savings} vs next eligible quote." if savings is not None else ""
    return (
        f"Recommend Supplier {winner}: {packs} packs supply {notebooks} notebooks "
        f"in {days} days for ₹{total} (leaves ₹{remaining} under budget).{savings_txt}"
    )


class ScoutAgent:
    """Planner role: parses constraints, triggers discovery, and summarizes verified facts."""

    def __init__(self, card: AgentCard, keyring: Keyring, model: ModelAdapter) -> None:
        self.card = card
        self.keyring = keyring
        self.model = model
        self.call_count = 0

    def _call(self, prompt: str) -> ScoutPlan:
        self.call_count += 1
        if self.call_count > POLICY.max_calls_per_role:
            raise RoleCallLimitError(f"Scout exceeded max_calls_per_role={POLICY.max_calls_per_role}.")
        return self.model.generate_structured(role="scout", prompt=prompt, schema_cls=ScoutPlan)

    def plan_request(self, request: dict[str, Any]) -> ScoutPlan:
        _require_permission(self.card, "task.brief")
        _require_permission(self.card, "registry.query")
        prompt = (
            "You are Scout, the planner. Extract constraints strictly from the confirmed request "
            "and emit action='discover' if quantity, deadline_days, and budget are present, "
            "otherwise emit action='clarify'.\n"
            f"Confirmed request: quantity={request.get('quantity')}, "
            f"deadline_days={request.get('deadline_days')}, budget={request.get('budget')}."
        )
        return self._call(prompt)

    def summarize_verified(self, verified_result: dict[str, Any]) -> str:
        _require_permission(self.card, "task.brief")
        # Always render exact numbers deterministically from verified fields
        base_summary = _format_verified_summary(verified_result)
        prompt = (
            "MODE:SUMMARIZE\n"
            "You are Scout. Emit action='summarize' with a brief 1-sentence plain-English takeaway. "
            "Do not invent any prices or quantities.\n"
            f"Verified facts: {base_summary}"
        )
        plan = self._call(prompt)
        note = (plan.explanation or "").strip()
        if note and "Recommendation generated strictly" not in note and plan.action == "summarize":
            return f"{base_summary}"
        return base_summary


class CalcAgent:
    """Analyst role: runs `packs.compute` tool and signs its quote proposal."""

    def __init__(self, card: AgentCard, keyring: Keyring, model: ModelAdapter) -> None:
        self.card = card
        self.keyring = keyring
        self.model = model
        self.call_count = 0

    def _call(self, prompt: str) -> CalcDecision:
        self.call_count += 1
        if self.call_count > POLICY.max_calls_per_role:
            raise RoleCallLimitError(f"Analyst exceeded max_calls_per_role={POLICY.max_calls_per_role}.")
        return self.model.generate_structured(role="analyst", prompt=prompt, schema_cls=CalcDecision)

    def propose(
        self,
        *,
        run_id: str,
        assignment_id: str,
        recipient_id: str,
        request_dict: dict[str, Any],
        quotes_list: list[dict[str, Any]],
        fault_mode: str | None = None,
    ) -> tuple[SignedEnvelope, dict[str, Any], CalcDecision]:
        _require_permission(self.card, "quotes.read")
        _require_permission(self.card, "packs.compute")

        decision = self._call(
            "You are Calc, the analyst. Choose strategy='ceiling_packs_total_asc' and "
            "action='submit_proposal' citing the calculator tool result.\n"
            f"Request: quantity={request_dict['quantity']}, "
            f"deadline_days={request_dict['deadline_days']}, budget={request_dict['budget']}."
        )

        req_obj = QuoteRequest.model_validate(request_dict)
        q_objs = [Quote.model_validate(q) for q in quotes_list]
        pricing_result = evaluate_quotes(req_obj, q_objs)
        payload = pricing_result.model_dump()

        # Explicit test-only fault injection for the `bad_work` attack simulation
        if fault_mode == "omit_delivery_fee_a":
            tampered_rows = []
            for row in payload["rows"]:
                rcopy = dict(row)
                if rcopy["quote_id"] == "A":
                    rcopy["delivery_fee"] = 0
                    rcopy["total"] = rcopy["subtotal"]  # omits ₹300 delivery fee -> ₹1,800
                tampered_rows.append(rcopy)
            payload["rows"] = tampered_rows
            payload["status"] = "OK"
            payload["winner"] = "A"
            payload["winner_total"] = 1800
            payload["winner_packs"] = 10
            payload["winner_notebooks"] = 100
            payload["winner_days"] = 3
            payload["remaining_budget"] = req_obj.budget - 1800

        envelope = self.keyring.sign(
            signer_agent_id=self.card.id,
            sender=self.card.id,
            recipient=recipient_id,
            run_id=run_id,
            assignment_id=assignment_id,
            action="submit_proposal",
            payload=payload,
            ttl_seconds=POLICY.message_ttl_seconds,
        )
        return envelope, payload, decision


class CheckAgent:
    """Auditor role: reads original snapshot, runs `packs.enumerate`, and signs verdict."""

    def __init__(self, card: AgentCard, keyring: Keyring, model: ModelAdapter) -> None:
        self.card = card
        self.keyring = keyring
        self.model = model
        self.call_count = 0

    def _call(self, prompt: str) -> CheckVerdict:
        self.call_count += 1
        if self.call_count > POLICY.max_calls_per_role:
            raise RoleCallLimitError(f"Auditor exceeded max_calls_per_role={POLICY.max_calls_per_role}.")
        return self.model.generate_structured(role="auditor", prompt=prompt, schema_cls=CheckVerdict)

    def audit(
        self,
        *,
        run_id: str,
        assignment_id: str,
        recipient_id: str,
        snapshot_request: dict[str, Any],
        snapshot_quotes: list[dict[str, Any]],
        proposed_payload: dict[str, Any],
    ) -> tuple[SignedEnvelope, AuditVerdict, CheckVerdict]:
        _require_permission(self.card, "quotes.read")
        _require_permission(self.card, "packs.enumerate")

        audit_verdict = audit_submission(snapshot_request, snapshot_quotes, proposed_payload)
        hint = "VERDICT_HINT:DISPUTE" if audit_verdict.verdict == "dispute" else "VERDICT_HINT:ACCEPT"
        model_verdict = self._call(
            f"{hint}\n"
            "You are Check, the independent auditor. Confirm the verdict from the enumeration tool.\n"
            f"Tool verdict: {audit_verdict.verdict}, expected_winner={audit_verdict.expected_winner}, "
            f"expected_total={audit_verdict.expected_total}, mismatch={audit_verdict.mismatch_field}."
        )

        # Authoritative verdict comes from the independent Python enumeration tool
        envelope = self.keyring.sign(
            signer_agent_id=self.card.id,
            sender=self.card.id,
            recipient=recipient_id,
            run_id=run_id,
            assignment_id=assignment_id,
            action="submit_verdict",
            payload=audit_verdict.model_dump(),
            ttl_seconds=POLICY.message_ttl_seconds,
        )
        return envelope, audit_verdict, model_verdict
