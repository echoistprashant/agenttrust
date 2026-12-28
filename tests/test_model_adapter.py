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


class _RoutedFakeModels:
    """Routes mock responses by model name for fallback-chain tests."""

    def __init__(self, responses_by_model: dict[str, list[object]]) -> None:
        self._responses = {k: list(v) for k, v in responses_by_model.items()}
        self.called_models: list[str] = []

    def generate_content(self, *, model: str, **kwargs):
        self.called_models.append(model)
        queue = self._responses[model]
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(text=item)


def test_fallback_chain_primary_503_uses_fallback() -> None:
    valid_json = '{"action":"discover","quantity":100,"deadline_days":4,"budget":2200}'
    models = _RoutedFakeModels(
        {
            "gemini-3.5-flash-lite": [RuntimeError("503 UNAVAILABLE high demand")],
            "gemini-3.5-flash": [valid_json],
        }
    )
    adapter = GeminiAdapter(
        api_key="fake-key",
        model_names=["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.1-flash-lite"],
        client=SimpleNamespace(models=models),
        sleep_fn=lambda _: None,
    )
    plan = adapter.generate_structured(role="scout", prompt="test", schema_cls=ScoutPlan)
    assert plan.action == "discover"
    assert adapter.last_model_used == "gemini-3.5-flash"
    assert "fallback from gemini-3.5-flash-lite" in adapter.mode_label
    assert models.called_models == ["gemini-3.5-flash-lite", "gemini-3.5-flash"]
    assert [a["model"] for a in adapter.attempts] == ["gemini-3.5-flash-lite", "gemini-3.5-flash"]
    assert adapter.attempts[0]["outcome"] == "HTTP_503"
    assert adapter.attempts[1]["outcome"] == "ok"


def test_fallback_chain_all_503_lists_every_model() -> None:
    from agenttrust.model import ModelError

    chain = ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.1-flash-lite"]
    models = _RoutedFakeModels({m: [RuntimeError("503 UNAVAILABLE")] for m in chain})
    adapter = GeminiAdapter(
        api_key="fake-key",
        model_names=chain,
        client=SimpleNamespace(models=models),
        sleep_fn=lambda _: None,
    )
    with pytest.raises(ModelError) as exc_info:
        adapter.generate_structured(role="scout", prompt="test", schema_cls=ScoutPlan)
    msg = str(exc_info.value)
    for m in chain:
        assert m in msg
    assert models.called_models == chain


def test_fallback_chain_400_does_not_fallback() -> None:
    from agenttrust.model import ModelError

    models = _RoutedFakeModels(
        {
            "gemini-3.5-flash-lite": [RuntimeError("400 INVALID_ARGUMENT")],
            "gemini-3.5-flash": ['{"action":"discover","quantity":100,"deadline_days":4,"budget":2200}'],
        }
    )
    adapter = GeminiAdapter(
        api_key="fake-key",
        model_names=["gemini-3.5-flash-lite", "gemini-3.5-flash"],
        client=SimpleNamespace(models=models),
        sleep_fn=lambda _: None,
    )
    with pytest.raises(ModelError):
        adapter.generate_structured(role="scout", prompt="test", schema_cls=ScoutPlan)
    assert models.called_models == ["gemini-3.5-flash-lite"]


def test_fallback_chain_429_backoff_then_fallback() -> None:
    valid_json = '{"action":"discover","quantity":100,"deadline_days":4,"budget":2200}'
    models = _RoutedFakeModels(
        {
            "gemini-3.5-flash-lite": [RuntimeError("429 RESOURCE_EXHAUSTED")],
            "gemini-3.5-flash": [valid_json],
        }
    )
    sleeps: list[float] = []
    adapter = GeminiAdapter(
        api_key="fake-key",
        model_names=["gemini-3.5-flash-lite", "gemini-3.5-flash"],
        max_rate_limit_retries=1,
        client=SimpleNamespace(models=models),
        sleep_fn=sleeps.append,
    )
    plan = adapter.generate_structured(role="scout", prompt="test", schema_cls=ScoutPlan)
    assert plan.action == "discover"
    assert adapter.last_model_used == "gemini-3.5-flash"
    assert sleeps == [1.0]
    assert models.called_models == ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash"]


def test_fallback_chain_cooldown_skips_503_model_for_60s() -> None:
    valid_json = '{"action":"discover","quantity":100,"deadline_days":4,"budget":2200}'
    now = [100.0]
    models = _RoutedFakeModels(
        {
            "gemini-3.5-flash-lite": [RuntimeError("503 UNAVAILABLE"), valid_json],
            "gemini-3.5-flash": [valid_json],
        }
    )
    adapter = GeminiAdapter(
        api_key="fake-key",
        model_names=["gemini-3.5-flash-lite", "gemini-3.5-flash"],
        cooldown_seconds=60.0,
        client=SimpleNamespace(models=models),
        sleep_fn=lambda _: None,
        clock_fn=lambda: now[0],
    )
    # Call 1: primary 503 -> fallback answers, primary enters 60s cooldown
    adapter.generate_structured(role="scout", prompt="call1", schema_cls=ScoutPlan)
    assert models.called_models == ["gemini-3.5-flash-lite", "gemini-3.5-flash"]

    # Call 2 at t=130s (within 60s): primary skipped
    now[0] = 130.0
    adapter.generate_structured(role="scout", prompt="call2", schema_cls=ScoutPlan)
    assert models.called_models == ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.5-flash"]

    # Call 3 at t=161s (after 60s): primary tried again and succeeds
    now[0] = 161.0
    adapter.generate_structured(role="scout", prompt="call3", schema_cls=ScoutPlan)
    assert adapter.last_model_used == "gemini-3.5-flash-lite"
    assert models.called_models[-1] == "gemini-3.5-flash-lite"


def test_config_parse_model_chain_unset_and_dedupe() -> None:
    from agenttrust.config import parse_model_chain

    assert parse_model_chain(None, "gemini-3.5-flash-lite") == ("gemini-3.5-flash-lite",)
    assert parse_model_chain(" a , b , a , c ", "ignored") == ("a", "b", "c")
    with pytest.raises(ValueError):
        parse_model_chain("   ,  ", "ignored")
