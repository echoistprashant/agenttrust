"""FastAPI control-plane service for AgentTrust.

Exposes the 5 minimal routes plus static single-page UI serving on the same origin:
- POST /runs
- GET  /runs/{run_id}/events?after=0
- POST /runs/{run_id}/stop
- GET  /agents
- POST /demo/{scenario}  (gated by AGENTTRUST_DEMO_MODE=true)
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from agenttrust.config import POLICY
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

    quantity: int = Field(gt=0)
    deadline_days: int = Field(gt=0)
    budget: int = Field(gt=0)
    quotes: list[Quote] | None = None


class AgentAvailabilityBody(BaseModel):
    available: bool


class AppState:
    """Container holding live control-plane dependencies for the process."""

    def __init__(self, db_path: str | Path = DEFAULT_DB) -> None:
        self.policy = POLICY
        self.store = Store(db_path)
        self.keyring = Keyring()
        for card in build_seed_agents(self.keyring):
            self.store.upsert_agent(card)
        self.model = get_model_adapter(self.policy)
        self.orchestrator = Orchestrator(self.store, self.keyring, self.model, self.policy)
        # Map isolated demo run_ids -> their isolated Store so operator DB stays clean
        self.demo_stores: dict[str, Store] = {}
        self.demo_reports: dict[str, dict[str, Any]] = {}


def create_app(db_path: str | Path = DEFAULT_DB) -> FastAPI:
    state = AppState(db_path=db_path)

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
        target_store = st.demo_stores.get(run_id, st.store)
        run = target_store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Run {run_id!r} not found.")

        events = target_store.get_events(run_id, after_seq=after)
        last_seq = events[-1]["seq"] if events else after
        return {
            "run_id": run_id,
            "status": run["status"],
            "model_mode": run["model_mode"],
            "request": run["request"],
            "final_result": run["final_result"],
            "harm_prevented": run["harm_prevented"],
            "task_completed": run["task_completed"],
            "retry_count": run["retry_count"],
            "assignments": target_store.get_assignments(run_id),
            "score_changes": target_store.get_score_changes(run_id),
            "events": events,
            "last_seq": last_seq,
            "demo_report": st.demo_reports.get(run_id),
        }

    @app.post("/runs/{run_id}/stop")
    def stop_run(run_id: str) -> dict[str, Any]:
        st = _get_state()
        target_store = st.demo_stores.get(run_id, st.store)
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
        st.demo_stores[rid] = isolated_store
        st.demo_reports[rid] = report
        return {
            "run_id": rid,
            "scenario": scenario,
            "status": report["status"],
            "model_mode": report["model_mode"],
            "report": report,
        }

    return app


app = create_app()
