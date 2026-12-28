"""FastAPI route smoke tests using TestClient (offline TEST MODE)."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from agenttrust.config import PolicyConfig
from agenttrust.main import create_app


def test_api_routes_end_to_end(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "api.db",
        policy=PolicyConfig(model_mode="test", demo_mode=True),
    )
    client = TestClient(app)

    # Static UI
    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "AgentTrust" in r_ui.text

    # Health endpoint
    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    # Agents
    r_agents = client.get("/agents")
    assert r_agents.status_code == 200
    data = r_agents.json()
    assert data["model_mode"] == "TEST MODE"
    assert len(data["agents"]) == 4

    # Create run & poll to completion
    r_run = client.post("/runs", json={"quantity": 100, "deadline_days": 4, "budget": 2200})
    assert r_run.status_code == 200
    rid = r_run.json()["run_id"]

    status = "ACTIVE"
    ev_data = {}
    for _ in range(40):
        r_ev = client.get(f"/runs/{rid}/events?after=0")
        assert r_ev.status_code == 200
        ev_data = r_ev.json()
        status = ev_data["status"]
        if status != "ACTIVE":
            break
        time.sleep(0.05)

    assert status == "COMPLETED"
    assert ev_data["final_result"]["winner"] == "B"
    assert ev_data["final_result"]["winner_total"] == 1998

    # Demo bad_work isolated scenario
    r_demo = client.post("/demo/bad_work")
    assert r_demo.status_code == 200
    demo_rid = r_demo.json()["run_id"]
    r_dev = client.get(f"/runs/{demo_rid}/events?after=0")
    assert r_dev.status_code == 200
    assert r_dev.json()["harm_prevented"] is True
    assert r_dev.json()["task_completed"] is True
    assert r_dev.json()["final_result"]["winner"] == "B"

    # Unknown demo scenario -> 404
    assert client.post("/demo/nonexistent").status_code == 404

    # Stop on already completed run -> stopped=False, stays COMPLETED
    r_stop = client.post(f"/runs/{rid}/stop")
    assert r_stop.status_code == 200
    assert r_stop.json()["stopped"] is False
    assert r_stop.json()["status"] == "COMPLETED"


def test_api_strict_validation_and_duplicate_empty_quotes(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "val.db",
        policy=PolicyConfig(model_mode="test", demo_mode=False),
    )
    client = TestClient(app)

    # Empty quotes list -> 422
    assert client.post("/runs", json={"quantity": 100, "deadline_days": 4, "budget": 2200, "quotes": []}).status_code == 422

    # Duplicate quote_ids -> 422
    dup_quotes = [
        {"quote_id": "X1", "pack_size": 10, "price_per_pack": 100, "delivery_fee": 0, "days": 2},
        {"quote_id": "X1", "pack_size": 12, "price_per_pack": 120, "delivery_fee": 0, "days": 2},
    ]
    assert client.post("/runs", json={"quantity": 100, "deadline_days": 4, "budget": 2200, "quotes": dup_quotes}).status_code == 422

    # Strict types: bool / string rejected
    assert client.post("/runs", json={"quantity": True, "deadline_days": 4, "budget": 2200}).status_code == 422
    assert client.post("/runs", json={"quantity": "100", "deadline_days": 4, "budget": 2200}).status_code == 422
    assert client.post("/agents/calc-1/availability", json={"available": "yes"}).status_code == 422
    assert client.post("/agents/calc-1/availability", json={"available": 1}).status_code == 422

    # Demo disabled -> 403
    assert client.post("/demo/normal").status_code == 403


def test_demo_events_return_isolated_demo_agents_without_leaking(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "iso.db",
        policy=PolicyConfig(model_mode="test", demo_mode=True),
    )
    client = TestClient(app)

    for scenario, expected_attacker in [
        ("bad_work", "rogue-1"),
        ("impersonation", "mask-1"),
        ("reviews", "boost-1"),
    ]:
        r_demo = client.post(f"/demo/{scenario}")
        assert r_demo.status_code == 200
        rid = r_demo.json()["run_id"]
        r_ev = client.get(f"/runs/{rid}/events?after=0")
        assert r_ev.status_code == 200
        data = r_ev.json()
        assert data["is_demo"] is True
        demo_agent_ids = {a["id"] for a in data["agents"]}
        assert expected_attacker in demo_agent_ids

    # Operator /agents must remain completely isolated (4 seed agents only)
    op_ids = {a["id"] for a in client.get("/agents").json()["agents"]}
    assert op_ids == {"scout-1", "calc-1", "spare-1", "check-1"}
