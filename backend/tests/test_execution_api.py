from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import execution
from app.db import init_db, session
from app.main import app


@pytest.fixture()
def client():
    init_db()
    with session() as conn:
        for table in ("paper_orders", "execution_fills", "execution_positions", "reconciliation_runs", "decisions", "risk_events", "system_state"):
            conn.execute(f"DELETE FROM {table}")
    with TestClient(app) as c:
        yield c
    with session() as conn:
        for table in ("paper_orders", "execution_fills", "execution_positions", "reconciliation_runs", "decisions", "risk_events", "system_state"):
            conn.execute(f"DELETE FROM {table}")


def _agent_state(client: TestClient, **overrides) -> dict:
    payload = {
        "account": {
            "ok": True,
            "account_id": "5829922",
            "market": 100,
            "account_type": 2,
            "title": execution.COMPETITION_TITLE,
            "permissions": "trade",
        },
        "cash": {"ok": True, "cash": 100_000.0, "total_asset": 100_000.0, "buying_power": 200_000.0},
        "positions": {},
        "short_capacity": {"SPY": 225.0},
    }
    payload.update(overrides)
    return client.post("/api/execution/agent-state", json=payload).json()


def test_execution_status_is_fail_closed_without_agent_state(client):
    body = client.get("/api/execution").json()
    assert body["config"]["account_id"] == "5829922"
    assert body["config"]["delivery_enabled"] is False
    assert body["config"]["automation_enabled"] is False
    assert body["preflight"]["passed"] is False
    rules = {row["rule"]: row for row in body["preflight"]["checks"]}
    assert rules["broker_reachable"]["passed"] is False
    assert "disabled" in body["note"]
    assert body["orders"] == []


def test_agent_state_rejects_other_accounts(client):
    response = client.post(
        "/api/execution/agent-state",
        json={"account": {"ok": True, "account_id": "5825020", "market": 100, "account_type": 1}},
    )
    assert response.status_code == 409

    response = client.post(
        "/api/execution/agent-state",
        json={"account": {"ok": True, "account_id": "5825020", "market": 100}, "cash": {"ok": True, "total_asset": 1_000_000}},
    )
    assert response.status_code == 409


def test_verified_agent_state_turns_preflight_green(client):
    assert _agent_state(client)["stored"] is True
    body = client.get("/api/execution").json()
    assert body["preflight"]["passed"] is True

    recon = client.post("/api/execution/reconcile").json()
    assert recon["status"] == "match"
    assert recon["mismatches"] == []


def test_delivery_is_blocked_even_with_green_preflight(client):
    _agent_state(client)
    response = client.post(
        "/api/execution/submit",
        json={"symbol": "SPY", "side": "buy", "qty": 1, "price": 600.0, "idempotency": "api-gate-1"},
    )
    body = response.json()
    assert body["status"] in {"blocked", "blocked_disabled"}
    # delivery gate off: no order was dispatched regardless of evaluation outcome
    assert execution.get_engine().broker.positions() == {}


def test_report_unknown_ticket_is_rejected(client):
    response = client.post("/api/execution/report", json={"idempotency": "missing-ticket", "status": "filled"})
    assert response.status_code == 404


def test_ticket_report_updates_order_and_ledger(client):
    _agent_state(client)
    created = client.post(
        "/api/execution/submit",
        json={"symbol": "QQQ", "side": "buy", "qty": 2, "price": 500.0, "idempotency": "api-report-1"},
    ).json()
    assert created["order"]["status"] in {"blocked", "blocked_disabled"}

    response = client.post(
        "/api/execution/report",
        json={
            "idempotency": "api-report-1",
            "status": "filled",
            "broker_order_id": "SIM-123",
            "broker_status": "FILLED_ALL",
            "filled_qty": 2,
            "avg_price": 500.0,
        },
    )
    assert response.status_code == 200
    order = response.json()["order"]
    assert order["status"] == "filled"
    assert order["broker_order_id"] == "SIM-123"

    status = client.get("/api/execution").json()
    assert any(row["idempotency"] == "api-report-1" for row in status["fills"])
    assert status["positions"][0]["symbol"] == "QQQ"


def test_flatten_without_positions_does_nothing(client):
    _agent_state(client, positions={})
    body = client.post("/api/execution/flatten").json()
    assert body["results"] == []


def test_journal_exposes_paper_orders_separately(client):
    body = client.get("/api/journal").json()
    assert body["paper_orders"] == []
    assert body["backtest_trades"] is not None
    assert "paper" in body["note"].lower()
