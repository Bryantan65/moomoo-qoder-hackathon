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


def test_health_reports_latest_closed_bars_per_timeframe(tmp_path):
    from datetime import datetime, timezone

    from app import db, main

    path = tmp_path / "trading.db"
    db.init_db(path)
    conn = db.connect(path)
    now = datetime(2026, 11, 17, 17, 0, tzinfo=timezone.utc)  # 12:00 ET, mid-session
    now_ts = int(now.timestamp())
    closed_30m = now_ts - 600
    yesterday_daily = now_ts - 20 * 3600
    today_daily_future = now_ts + 4 * 3600  # 21:00Z, today's close stamped ahead of RTH
    conn.executemany(
        "INSERT INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, ingested_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("SPY", "30m", closed_30m, 100.0, 100.0, 100.0, 100.0, 1.0, 0.0, "test", now.isoformat()),
            ("SPY", "1d", yesterday_daily, 100.0, 100.0, 100.0, 100.0, 1.0, 0.0, "test", now.isoformat()),
            ("SPY", "1d", today_daily_future, 101.0, 101.0, 101.0, 101.0, 1.0, 0.0, "test", now.isoformat()),
        ],
    )
    clocks = main._latest_bar_clocks(conn, now_ts)
    conn.close()

    assert clocks["30m"]["latest_closed"] == datetime.fromtimestamp(closed_30m, timezone.utc).isoformat()
    assert clocks["1d"]["latest"] == datetime.fromtimestamp(today_daily_future, timezone.utc).isoformat()
    assert clocks["1d"]["latest_closed"] == datetime.fromtimestamp(yesterday_daily, timezone.utc).isoformat()


def test_missing_equity_reason_names_the_actual_sync_outcome():
    from app.main import _account_reason

    assert _account_reason([{"total_asset": 1.0}], None) is None
    assert "No broker sync" in _account_reason([], None)
    assert "funds unavailable" in _account_reason([], {"error": "funds: permission denied", "snapshot": "skipped"})
    assert "skipped the funds snapshot" in _account_reason([], {"error": None, "snapshot": "skipped"})
    assert "returned no account funds" in _account_reason([], {"error": None, "snapshot": "ok"})


def test_health_caches_the_cli_auth_call_and_drops_the_client_name(monkeypatch):
    from fastapi.testclient import TestClient

    from app import main

    calls = []

    def fake():
        calls.append(1)
        return {"token": {"status": "logged in", "client_name": "my-laptop"}}

    monkeypatch.setattr(moomoo, "auth_status", fake)
    with TestClient(main.app) as c:
        first = c.get("/api/health").json()
        second = c.get("/api/health").json()
    assert len(calls) == 1
    assert first["moomoo_cli"]["logged_in"] and second["moomoo_cli"]["logged_in"]
    assert "client_name" not in first["moomoo_cli"]["raw"]["token"]
