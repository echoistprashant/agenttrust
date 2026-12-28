"""Offline tests for TestAdapter, mocked GeminiAdapter repair/error handling, and role permissions."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from agenttrust.agents import CalcAgent
from agenttrust.identity import Keyring
from agenttrust.model import (
    GeminiAdapter,
    ModelConfigError,
    ModelRateLimitError,
    ModelSchemaError,
    ModelTimeoutError,
    TestAdapter,
)
from agenttrust.registry import build_seed_agents
from agenttrust.schemas import CalcDecision, CheckVerdict, ScoutPlan


class _FakeModels:
    def __init__(self, responses: list[object]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def generate_content(self, **kwargs):
        idx = self.calls
        self.calls += 1
        item = self._responses[idx]
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(text=item)


def _fake_client(responses: list[object]) -> SimpleNamespace:
    return SimpleNamespace(models=_FakeModels(responses))


def test_test_adapter_returns_valid_schemas() -> None:
    adapter = TestAdapter()
    assert adapter.mode_label == "TEST MODE"
    plan = adapter.generate_structured(
        role="scout",
        prompt="quantity=100, deadline_days=4, budget=2200",
        schema_cls=ScoutPlan,
    )
    assert plan.action == "discover"
    assert plan.quantity == 100

    calc = adapter.generate_structured(role="analyst", prompt="calc", schema_cls=CalcDecision)
    assert calc.action == "submit_proposal"

    check = adapter.generate_structured(
        role="auditor",
        prompt="VERDICT_HINT:DISPUTE",
        schema_cls=CheckVerdict,
    )
    assert check.verdict == "dispute"


def test_unknown_action_rejected_by_schema() -> None:
    with pytest.raises(ValidationError):
        ScoutPlan.model_validate({"action": "delete_everything"})


def test_gemini_adapter_repairs_invalid_json_once() -> None:
    client = _fake_client(
        [
            "{bad json",
            '{"action":"discover","quantity":100,"deadline_days":4,"budget":2200}',
        ]
    )
    adapter = GeminiAdapter(
        api_key="fake-key",
        model_name="gemini-2.5-flash",
        max_repair_attempts=1,
        client=client,
        sleep_fn=lambda _: None,
    )
    plan = adapter.generate_structured(role="scout", prompt="test", schema_cls=ScoutPlan)
    assert plan.action == "discover"
    assert client.models.calls == 2


def test_gemini_adapter_raises_after_failed_repair() -> None:
    client = _fake_client(["{bad", "{still bad"])
    adapter = GeminiAdapter(
        api_key="fake-key",
        max_repair_attempts=1,
        client=client,
        sleep_fn=lambda _: None,
    )
    with pytest.raises(ModelSchemaError):
        adapter.generate_structured(role="scout", prompt="test", schema_cls=ScoutPlan)
    assert client.models.calls == 2


def test_gemini_adapter_handles_rate_limit_and_timeout() -> None:
    rl_client = _fake_client([RuntimeError("429 RESOURCE_EXHAUSTED"), RuntimeError("429 rate limit")])
    rl_adapter = GeminiAdapter(
        api_key="fake-key",
        max_rate_limit_retries=1,
        client=rl_client,
        sleep_fn=lambda _: None,
    )
    with pytest.raises(ModelRateLimitError):
        rl_adapter.generate_structured(role="scout", prompt="test", schema_cls=ScoutPlan)
    assert rl_client.models.calls == 2

    to_client = _fake_client([TimeoutError("request timed out")])
    to_adapter = GeminiAdapter(api_key="fake-key", client=to_client, sleep_fn=lambda _: None)
    with pytest.raises(ModelTimeoutError):
        to_adapter.generate_structured(role="scout", prompt="test", schema_cls=ScoutPlan)


def test_gemini_adapter_rejects_placeholder_key() -> None:
    with pytest.raises(ModelConfigError):
        GeminiAdapter(api_key="your_gemini_api_key_here")


def test_gemini_adapter_does_not_misclassify_generate_error() -> None:
    from agenttrust.model import ModelError

    bad_client = _fake_client([RuntimeError("400 INVALID_ARGUMENT in generate_content")])
    adapter = GeminiAdapter(api_key="fake-key", client=bad_client, sleep_fn=lambda _: None)
    with pytest.raises(ModelError) as exc_info:
        adapter.generate_structured(role="scout", prompt="test", schema_cls=ScoutPlan)
    assert not isinstance(exc_info.value, ModelRateLimitError)
    assert bad_client.models.calls == 1


def test_calc_agent_enforces_permission_gate() -> None:
    kr = Keyring()
    agents = build_seed_agents(kr)
    # Check has `packs.enumerate` NOT `packs.compute`
    check_card = next(a for a in agents if a.id == "check-1")
    agent = CalcAgent(check_card, kr, TestAdapter())
    with pytest.raises(PermissionError):
        agent.propose(
            run_id="r1",
            assignment_id="a1",
            recipient_id="scout-1",
            request_dict={"quantity": 100, "deadline_days": 4, "budget": 2200},
            quotes_list=[],
        )
