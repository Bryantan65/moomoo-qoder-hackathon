"""Operator write endpoints must fail closed behind the control token."""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app import risk
from app.db import init_db, session
from app.main import app

CONTROL = "test-control-token"
TABLES = (
    "paper_orders",
    "execution_fills",
    "execution_positions",
    "reconciliation_runs",
    "decisions",
    "risk_events",
    "system_state",
)

INTENT = {
    "strategy": "A",
    "symbol": "SPY",
    "side": "buy",
    "qty": 1,
    "price": 600.0,
    "idempotency": "control-token-probe",
}

CALLS = [
    ("/api/execution/heartbeat", None),
    ("/api/execution/reconcile", None),
    ("/api/execution/flatten", None),
    ("/api/execution/submit", INTENT),
    ("/api/risk/kill-switch", {"engaged": False, "reason": "control token test"}),
]


def _clear() -> None:
    with session() as conn:
        for table in TABLES:
            conn.execute(f"DELETE FROM {table}")


@pytest.fixture()
def configured(monkeypatch):
    init_db()
    _clear()
    monkeypatch.setattr(main_module, "settings", replace(main_module.settings, control_token=CONTROL))
    try:
        risk.set_kill_switch(False, "control token test reset")
        with TestClient(app) as client:
            yield client
    finally:
        risk.set_kill_switch(False, "control token test reset")
        _clear()


def test_protected_endpoints_reject_a_missing_token(configured):
    for path, body in CALLS:
        response = configured.post(path, json=body)
        assert response.status_code == 401, f"{path} accepted a request without the control token"
        assert "control token" in response.json()["detail"].lower()


def test_protected_endpoints_reject_a_wrong_token(configured):
    for path, body in CALLS:
        response = configured.post(path, json=body, headers={"X-Control-Token": "not-the-token"})
        assert response.status_code == 401, f"{path} accepted a wrong control token"


def test_protected_endpoints_fail_closed_when_unconfigured(monkeypatch):
    init_db()
    _clear()
    monkeypatch.setattr(main_module, "settings", replace(main_module.settings, control_token=""))
    try:
        with TestClient(app) as client:
            for path, body in CALLS:
                response = client.post(path, json=body, headers={"X-Control-Token": CONTROL})
                assert response.status_code == 503, f"{path} responded while CONTROL_TOKEN was unset"
                assert "CONTROL_TOKEN" in response.json()["detail"]
    finally:
        _clear()


def test_heartbeat_records_a_tick_with_the_token(configured):
    with session() as conn:
        assert conn.execute("SELECT value FROM system_state WHERE key='execution.last_tick'").fetchone() is None
    response = configured.post("/api/execution/heartbeat", headers={"X-Control-Token": CONTROL})
    assert response.status_code == 200
    with session() as conn:
        assert conn.execute("SELECT value FROM system_state WHERE key='execution.last_tick'").fetchone() is not None


def test_kill_switch_toggles_only_with_the_token(configured):
    engaged = configured.post(
        "/api/risk/kill-switch",
        json={"engaged": True, "reason": "control token test"},
        headers={"X-Control-Token": CONTROL},
    )
    assert engaged.status_code == 200 and engaged.json()["kill_switch"] is True
    released = configured.post(
        "/api/risk/kill-switch",
        json={"engaged": False, "reason": "control token test"},
        headers={"X-Control-Token": CONTROL},
    )
    assert released.status_code == 200 and released.json()["kill_switch"] is False


def test_submit_stays_blocked_even_with_the_token(configured):
    response = configured.post("/api/execution/submit", json=INTENT, headers={"X-Control-Token": CONTROL})
    assert response.status_code == 200
    assert response.json()["status"] in {"blocked", "blocked_disabled"}
