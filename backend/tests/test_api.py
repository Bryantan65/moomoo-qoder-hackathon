from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import moomoo
from app.main import app


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(moomoo, "auth_status", lambda: {"token": {"status": "not logged_in"}})
    with TestClient(app) as c:
        yield c


def test_config_is_paper_only(client):
    body = client.get("/api/config").json()
    assert body["account"]["account_id"] == "5829922"
    assert body["account"]["paper_only"] is True
    assert body["execution"]["mode"] == "dry_run"
    assert body["execution"]["allow_order_submission"] is False
    assert body["execution"]["require_human_approval"] is True
    assert body["execution"]["routing_implemented"] is False


def test_health_marks_missing_data_instead_of_faking_it(client):
    body = client.get("/api/health").json()
    assert body["db"] is True
    assert body["moomoo_cli"]["logged_in"] is False
    assert body["latest_bar"] is None
    assert all(item["bars"] == 0 for item in body["coverage"])


def test_known_unimplemented_strategies_are_labelled(client):
    rows = {row["key"]: row for row in client.get("/api/strategies").json()}
    assert set(rows) == {"A", "B", "C"}
    assert rows["A"]["status"] == "BACKTEST"
    assert rows["B"]["status"] == "SHADOW"
    assert rows["C"]["status"] == "SHADOW"


def test_universe_is_enforced(client):
    response = client.get("/api/strategies/A?symbol=TSLA")
    assert response.status_code == 404
    response = client.post("/api/backtests/run", json={"symbols": ["TSLA"]})
    assert response.status_code == 400


def test_risk_rejects_non_paper_modes_and_unknown_data(client):
    response = client.post(
        "/api/risk/check-order",
        json={"symbol": "SPY", "side": "buy", "qty": 10, "price": 600, "idempotency": "t-1", "mode": "live"},
    )
    body = response.json()
    assert body["allowed"] is False
    rules = {c["rule"]: c for c in body["checks"]}
    assert rules["mode_allowed"]["passed"] is False
    assert rules["data_freshness"]["passed"] is False
    assert rules["execution_gate"]["passed"] is False
