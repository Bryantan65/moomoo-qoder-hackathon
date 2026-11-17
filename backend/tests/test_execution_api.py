from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import execution
from app import main as main_module
from app.db import init_db, session
from app.main import app

TOKEN = "test-agent-token"
CONTROL = "test-control-token"
FIXED_NOW = datetime(2026, 11, 17, 11, 0, tzinfo=ZoneInfo("America/New_York"))


@pytest.fixture(autouse=True)
def fixed_trading_clock(monkeypatch):
    """Evaluation uses a deterministic regular-session clock instead of the wall clock."""
    monkeypatch.setattr(
        execution,
        "_ny_today",
        lambda now=None: now.astimezone(ZoneInfo("America/New_York")) if now else FIXED_NOW,
    )


@pytest.fixture()
def client(monkeypatch):
    init_db()
    with session() as conn:
        for table in ("paper_orders", "execution_fills", "execution_positions", "reconciliation_runs", "decisions", "risk_events", "system_state"):
            conn.execute(f"DELETE FROM {table}")
    monkeypatch.setattr(main_module, "settings", replace(main_module.settings, agent_token=TOKEN, control_token=CONTROL))
    with TestClient(app, headers={"X-Agent-Token": TOKEN, "X-Control-Token": CONTROL}) as c:
        yield c
    with session() as conn:
        for table in ("paper_orders", "execution_fills", "execution_positions", "reconciliation_runs", "decisions", "risk_events", "system_state"):
            conn.execute(f"DELETE FROM {table}")


def _account_payload(account_id: str = "5829922", market: int = 100) -> dict:
    return {
        "account": {
            "ok": True,
            "account_id": account_id,
            "market": market,
            "account_type": 2,
            "title": execution.COMPETITION_TITLE,
            "permissions": "trade",
        },
        "cash": {"ok": True, "cash": 100_000.0, "total_asset": 100_000.0, "buying_power": 200_000.0},
        "positions": {},
        "short_capacity": {"SPY": 225.0},
    }


def _agent_state(client: TestClient, **overrides) -> dict:
    payload = _account_payload()
    payload.update(overrides)
    return client.post("/api/execution/agent-state", json=payload).json()


def _enable_ticket_delivery(monkeypatch) -> None:
    """Approved tickets are dispatched to the (unreachable) agent; nothing reaches a broker from the API process."""
    monkeypatch.setattr(
        execution,
        "settings",
        replace(execution.settings, allow_order_submission=True, automation_enabled=True, execution_mode="paper"),
    )


def _dispatch_via_api(client: TestClient, idempotency: str) -> dict:
    """Owner approval (control token) then an atomic agent claim: the ticket is now reportable."""
    approved = client.post(f"/api/execution/tickets/{idempotency}/approve")
    assert approved.status_code == 200, approved.text
    claim = client.post("/api/execution/tickets/claim", json={"agent_id": "agent-api-test"})
    assert claim.status_code == 200, claim.text
    assert idempotency in [row["idempotency"] for row in claim.json()["claimed"]], claim.json()
    return claim.json()


def _seed_bar(symbol: str, close: float) -> None:
    ts = int(FIXED_NOW.timestamp()) - 300
    with session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, ingested_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (symbol, "30m", ts, close, close, close, close, 1000, 0, "test-api", FIXED_NOW.isoformat()),
        )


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
    legacy = _account_payload("5825020")
    legacy["account"]["account_type"] = 1
    legacy["account"]["title"] = "Standard Paper Trading Account"
    response = client.post("/api/execution/agent-state", json=legacy)
    assert response.status_code == 409

    response = client.post("/api/execution/agent-state", json={"account": legacy["account"]})
    assert response.status_code == 409


def test_agent_endpoints_require_the_configured_token(client):
    raw = TestClient(app)
    payload = _account_payload()
    assert raw.post("/api/execution/agent-state", json=payload).status_code == 401
    assert raw.post("/api/execution/agent-state", json=payload, headers={"X-Agent-Token": "wrong"}).status_code == 401
    assert raw.post("/api/execution/report", json={"idempotency": "x", "status": "filled"}).status_code == 401
    assert raw.post("/api/execution/report", json={"idempotency": "x", "status": "filled"}, headers={"X-Agent-Token": "wrong"}).status_code == 401


def test_agent_endpoints_fail_closed_when_token_not_configured(client, monkeypatch):
    monkeypatch.setattr(main_module, "settings", replace(main_module.settings, agent_token=""))
    raw = TestClient(app)
    response = raw.post("/api/execution/agent-state", json=_account_payload(), headers={"X-Agent-Token": "anything"})
    assert response.status_code == 503
    response = raw.post("/api/execution/report", json={"idempotency": "x", "status": "filled"}, headers={"X-Agent-Token": "anything"})
    assert response.status_code == 503


def test_agent_state_rejects_forged_identity_and_malformed_positions(client):
    assert client.post("/api/execution/agent-state", json=_account_payload(market=101)).status_code == 422

    empty_id = _account_payload("")
    assert client.post("/api/execution/agent-state", json=empty_id).status_code == 422

    bad_position = _account_payload()
    bad_position["positions"] = {"SPY": {"qty": "many", "avg_price": 100.0}}
    assert client.post("/api/execution/agent-state", json=bad_position).status_code == 422

    missing_cash = _account_payload()
    missing_cash["cash"] = {"ok": True}
    assert client.post("/api/execution/agent-state", json=missing_cash).status_code == 422

    assert client.get("/api/execution").json()["preflight"]["passed"] is False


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


def test_ticket_report_updates_order_and_ledger(client, monkeypatch):
    _agent_state(client)
    _enable_ticket_delivery(monkeypatch)
    _seed_bar("QQQ", 500.0)
    created = client.post(
        "/api/execution/submit",
        json={"symbol": "QQQ", "side": "buy", "qty": 2, "price": 500.0, "idempotency": "api-report-1"},
    ).json()
    assert created["status"] == "awaiting_approval"  # a ticket; the backend itself never sends
    _dispatch_via_api(client, "api-report-1")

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


def test_duplicate_report_through_api_does_not_double_count(client, monkeypatch):
    _agent_state(client)
    _enable_ticket_delivery(monkeypatch)
    _seed_bar("QQQ", 500.0)
    client.post(
        "/api/execution/submit",
        json={"symbol": "QQQ", "side": "buy", "qty": 2, "price": 500.0, "idempotency": "api-report-dup"},
    )
    _dispatch_via_api(client, "api-report-dup")
    report = {
        "idempotency": "api-report-dup",
        "status": "filled",
        "broker_order_id": "SIM-777",
        "filled_qty": 2,
        "avg_price": 500.0,
    }
    assert client.post("/api/execution/report", json=report).status_code == 200
    assert client.post("/api/execution/report", json=report).status_code == 200

    body = client.get("/api/execution").json()
    qqq = [row for row in body["positions"] if row["symbol"] == "QQQ"]
    assert len(qqq) == 1
    assert qqq[0]["qty"] == pytest.approx(2)
    assert len([fill for fill in body["fills"] if fill["idempotency"] == "api-report-dup"]) == 1


def test_report_endpoint_rejects_invalid_status_and_overfill(client, monkeypatch):
    _agent_state(client)
    _enable_ticket_delivery(monkeypatch)
    _seed_bar("QQQ", 500.0)
    client.post(
        "/api/execution/submit",
        json={"symbol": "QQQ", "side": "buy", "qty": 2, "price": 500.0, "idempotency": "api-report-bad"},
    )
    _dispatch_via_api(client, "api-report-bad")  # reportable, so the 422s below come from validation
    bad_status = {"idempotency": "api-report-bad", "status": "FILLED_ALL", "filled_qty": 1, "avg_price": 500.0}
    assert client.post("/api/execution/report", json=bad_status).status_code == 422
    overfill = {"idempotency": "api-report-bad", "status": "filled", "filled_qty": 3, "avg_price": 500.0}
    assert client.post("/api/execution/report", json=overfill).status_code == 422
    assert [row for row in client.get("/api/execution").json()["positions"] if row["symbol"] == "QQQ"] == []


def test_report_for_an_undispatched_ticket_is_rejected(client):
    _agent_state(client)
    _seed_bar("QQQ", 500.0)
    created = client.post(
        "/api/execution/submit",
        json={"symbol": "QQQ", "side": "buy", "qty": 2, "price": 500.0, "idempotency": "api-report-undispatched"},
    ).json()
    assert created["status"] == "blocked_disabled"  # delivery off: no ticket was dispatched

    response = client.post(
        "/api/execution/report",
        json={"idempotency": "api-report-undispatched", "status": "filled", "filled_qty": 2, "avg_price": 500.0},
    )
    assert response.status_code == 422
    assert "not reportable" in response.json()["detail"]
    assert [row for row in client.get("/api/execution").json()["positions"] if row["symbol"] == "QQQ"] == []
