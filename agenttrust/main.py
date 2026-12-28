"""FastAPI control-plane service for AgentTrust.

Exposes the 5 minimal routes plus static single-page UI serving on the same origin:
- POST /runs
- GET  /runs/{run_id}/events?after=0
- POST /runs/{run_id}/stop
- GET  /agents
- POST /demo/{scenario}  (gated by AGENTTRUST_DEMO_MODE=true)
"""

from __future__ import annotations

from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
import shutil
import threading
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from agenttrust.config import POLICY, PolicyConfig
from agenttrust.identity import Keyring
from agenttrust.model import get_model_adapter
from agenttrust.pricing import Quote, QuoteRequest, load_fixture
from agenttrust.registry import build_seed_agents
from agenttrust.runner import Orchestrator
from agenttrust.scenarios import VALID_SCENARIOS, run_scenario
from agenttrust.store import Store

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_INDEX = BASE_DIR / "static" / "index.html"
DEFAULT_DB = BASE_DIR / "agenttrust.db"


class CreateRunBody(BaseModel):
    """Confirmed constraints submitted from the UI or API client."""

    model_config = ConfigDict(extra="forbid")

    quantity: StrictInt = Field(gt=0)
    deadline_days: StrictInt = Field(gt=0)
    budget: StrictInt = Field(gt=0)
    quotes: list[Quote] | None = Field(default=None, min_length=1, max_length=POLICY.max_quotes_per_run)

    @model_validator(mode="after")
    def _check_unique_quote_ids(self) -> "CreateRunBody":
        if self.quotes is not None:
            seen: set[str] = set()
            for q in self.quotes:
                if q.quote_id in seen:
                    raise ValueError(f"Duplicate quote_id detected: {q.quote_id!r}")
                seen.add(q.quote_id)
        return self


class AgentAvailabilityBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    available: StrictBool


class AppState:
    """Container holding live control-plane dependencies for the process."""

    def __init__(self, db_path: str | Path = DEFAULT_DB, policy: PolicyConfig | None = None) -> None:
        self.policy = policy or POLICY
        self.store = Store(db_path)
        self.keyring = Keyring()
        for card in build_seed_agents(self.keyring):
            # Preserve persisted score/availability across restarts; refresh ephemeral keys only
            self.store.upsert_seed_agent_preserve_state(card)
        self.model = get_model_adapter(self.policy)
        self.orchestrator = Orchestrator(self.store, self.keyring, self.model, self.policy)
        # Bounded, locked mapping of isolated demo run_ids -> their isolated Store + temp dir
        self._demo_lock = threading.Lock()
        self.demo_stores: OrderedDict[str, Store] = OrderedDict()
        self.demo_reports: dict[str, dict[str, Any]] = {}

    def register_demo(self, run_id: str, store: Store, report: dict[str, Any]) -> None:
        with self._demo_lock:
            self.demo_stores[run_id] = store
            self.demo_reports[run_id] = report
            while len(self.demo_stores) > self.policy.max_demo_stores:
                old_rid, old_store = self.demo_stores.popitem(last=False)
                self.demo_reports.pop(old_rid, None)
                if old_store.db_path != ":memory:":
                    parent = Path(old_store.db_path).parent
                    if parent.name.startswith("agenttrust_"):
                        shutil.rmtree(parent, ignore_errors=True)

    def get_demo_store(self, run_id: str) -> Store | None:
        with self._demo_lock:
            return self.demo_stores.get(run_id)

    def get_demo_report(self, run_id: str) -> dict[str, Any] | None:
        with self._demo_lock:
            return self.demo_reports.get(run_id)


def create_app(db_path: str | Path = DEFAULT_DB, policy: PolicyConfig | None = None) -> FastAPI:
    state = AppState(db_path=db_path, policy=policy)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.agenttrust = state
        yield

    app = FastAPI(title="AgentTrust", version="0.1.0", lifespan=lifespan)
    app.state.agenttrust = state

    def _get_state() -> AppState:
        return app.state.agenttrust

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_INDEX)

    @app.get("/health")
    def health() -> dict[str, Any]:
        st = _get_state()
        return {
            "status": "ok",
            "model_mode": st.model.mode_label,
            "active_workers": st.orchestrator.active_worker_count(),
        }

    @app.get("/agents")
    def list_agents() -> dict[str, Any]:
        st = _get_state()
        agents = [a.model_dump() for a in st.store.list_agents()]
        return {
            "model_mode": st.model.mode_label,
            "demo_mode": st.policy.demo_mode,
            "agents": agents,
            "score_history": st.store.get_score_changes(),
        }

    @app.post("/agents/{agent_id}/availability")
    def set_availability(agent_id: str, body: AgentAvailabilityBody) -> dict[str, Any]:
        st = _get_state()
        ok = st.store.set_agent_availability(agent_id, body.available)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Agent {agent_id!r} not found.")
        return {"agent_id": agent_id, "available": body.available}

    @app.post("/runs")
    def create_run(body: CreateRunBody) -> dict[str, Any]:
        st = _get_state()
        try:
            req = QuoteRequest(
                quantity=body.quantity,
                deadline_days=body.deadline_days,
                budget=body.budget,
            )
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if body.quotes is not None:
            quotes = body.quotes
        else:
            _, quotes, _ = load_fixture(BASE_DIR / "fixtures" / "quotes.json")

        if st.orchestrator.active_worker_count() >= st.policy.max_concurrent_runs:
            raise HTTPException(status_code=429, detail="Too many concurrent active runs; retry shortly.")

        run_id = st.orchestrator.create_run(request=req, quotes=quotes, source="operator")
        st.orchestrator.start_run_background(run_id)
        return {
            "run_id": run_id,
            "status": "ACTIVE",
            "model_mode": st.model.mode_label,
        }

    @app.get("/runs/{run_id}/events")
    def get_run_events(run_id: str, after: int = Query(default=0, ge=0)) -> dict[str, Any]:
        st = _get_state()
        demo_store = st.get_demo_store(run_id)
        is_demo = demo_store is not None
        target_store = demo_store or st.store
        run = target_store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Run {run_id!r} not found.")

        events = target_store.get_events(run_id, after_seq=after)
        last_seq = events[-1]["seq"] if events else after
        return {
            "run_id": run_id,
            "status": run["status"],
            "model_mode": run["model_mode"],
            "is_demo": is_demo,
            "agents": [a.model_dump() for a in target_store.list_agents()],
            "request": run["request"],
            "final_result": run["final_result"],
            "harm_prevented": run["harm_prevented"],
            "task_completed": run["task_completed"],
            "retry_count": run["retry_count"],
            "assignments": target_store.get_assignments(run_id),
            "score_changes": target_store.get_score_changes(run_id),
            "events": events,
            "last_seq": last_seq,
            "demo_report": st.get_demo_report(run_id),
        }

    @app.post("/runs/{run_id}/stop")
    def stop_run(run_id: str) -> dict[str, Any]:
        st = _get_state()
        target_store = st.get_demo_store(run_id) or st.store
        if target_store.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail=f"Run {run_id!r} not found.")
        stopped = target_store.stop_run(run_id)
        run = target_store.get_run(run_id)
        return {
            "run_id": run_id,
            "stopped": stopped,
            "status": run["status"] if run else "UNKNOWN",
        }

    @app.post("/demo/{scenario}")
    def trigger_demo(scenario: str) -> dict[str, Any]:
        st = _get_state()
        if not st.policy.demo_mode:
            raise HTTPException(status_code=403, detail="Demo scenarios are disabled outside local demo mode.")
        if scenario not in VALID_SCENARIOS:
            raise HTTPException(status_code=404, detail=f"Unknown scenario {scenario!r}.")

        report, isolated_store = run_scenario(
            scenario,
            model_adapter=st.model,
            policy=st.policy,
        )
        rid = report["run_id"]
        st.register_demo(rid, isolated_store, report)
        return {
            "run_id": rid,
            "scenario": scenario,
            "status": report["status"],
            "model_mode": report["model_mode"],
            "report": report,
        }

    return app


_cached_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    """Lazily instantiate `app` so importing `agenttrust.main` creates no DB file."""
    global _cached_app
    if name == "app":
        if _cached_app is None:
            _cached_app = create_app()
        return _cached_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
