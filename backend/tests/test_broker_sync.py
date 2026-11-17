from __future__ import annotations

import pytest

from app import broker_sync, moomoo
from app.config import settings
from app.db import init_db, session

BUY_ID = "3326747"
SELL_ID = "3326755"

ORDERS_PAYLOAD = {
    "data": {
        "orders": [
            {
                "avg_fill_price": "737.954",
                "create_time": "1794927764000000",
                "cum_qty": "1",
                "market": 2,
                "order_id": SELL_ID,
                "order_trade_time_type": 1,
                "order_type": 3,
                "price": "614.967",
                "qty": "1",
                "side": 2,
                "status": 4,
                "stock_name": "SPDR S&P 500 ETF",
                "symbol": "SPY",
                "text": f"close-long-{BUY_ID}",
                "update_time": "1794927771000000",
            },
            {
                "avg_fill_price": "738.79",
                "create_time": "1794927653000000",
                "cum_qty": "1",
                "market": 2,
                "order_id": BUY_ID,
                "order_trade_time_type": 1,
                "order_type": 3,
                "price": "886.542",
                "qty": "1",
                "side": 1,
                "status": 4,
                "stock_name": "SPDR S&P 500 ETF",
                "symbol": "SPY",
                "text": "smoke-buy-1",
                "update_time": "1794927657000000",
            },
        ]
    },
    "pagination": {"has_more": False, "next_key": "0"},
}

POSITIONS_PAYLOAD = {
    "positions": [
        {
            "buy_avg_price": "0",
            "cost_price": "0",
            "cur_price": "737.27",
            "market": 100,
            "mv": "0",
            "profit": "-0.836",
            "qty": "0",
            "qty_avbl": "0",
            "stock_name": "SPDR S&P 500 ETF",
            "symbol": "SPY",
            "today_turnover": "-0.836",
        }
    ]
}

FUNDS_PAYLOAD = {
    "balance": "99997.174",
    "hold": "0",
    "long_mv": "0",
    "max_power_long": "199994.348",
    "mv": "0",
    "short_mv": "0",
    "total_asset": "99997.174",
}


def _ok(payload):
    return moomoo.CliResult(args=[], ok=True, payload=payload, stderr="", duration_ms=1)


def _failed(message="cli down"):
    return moomoo.CliResult(args=[], ok=False, payload=None, stderr=message, duration_ms=1)


@pytest.fixture(autouse=True)
def clean():
    init_db()
    with session() as conn:
        for table in (
            "broker_orders",
            "broker_fills",
            "broker_accounts",
            "broker_reconciliations",
            "broker_sync_runs",
            "paper_orders",
            "execution_fills",
            "execution_positions",
        ):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM decisions WHERE actor='broker-sync'")


@pytest.fixture
def broker(monkeypatch):
    calls: list[str] = []

    def funds(account_id):
        calls.append("funds")
        assert account_id == settings.account_id
        return _ok(dict(FUNDS_PAYLOAD))

    def positions(account_id, market="US"):
        calls.append("positions")
        return _ok(dict(POSITIONS_PAYLOAD))

    def history(account_id, market="US", start_us=None, end_us=None, page_size=50, next_key=None):
        calls.append("history")
        return _ok(ORDERS_PAYLOAD)

    monkeypatch.setattr(broker_sync.moomoo, "sim_funds", funds)
    monkeypatch.setattr(broker_sync.moomoo, "sim_positions", positions)
    monkeypatch.setattr(broker_sync.moomoo, "sim_history_orders", history)
    return calls


def _count(table: str) -> int:
    with session() as conn:
        return conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]


def test_sync_imports_broker_orders_without_touching_engine_ledgers(broker):
    result = broker_sync.sync()

    assert result["status"] == "ok"
    assert result["orders"] == {"seen": 2, "new": 2}
    assert result["fills"] == {"seen": 2, "new": 2}
    assert result["snapshot"] == "recorded"

    with session() as conn:
        orders = conn.execute("SELECT * FROM broker_orders ORDER BY create_us").fetchall()
        fills = conn.execute("SELECT * FROM broker_fills ORDER BY filled_us").fetchall()
    assert [o["broker_order_id"] for o in orders] == [BUY_ID, SELL_ID]
    assert [o["side"] for o in orders] == ["buy", "sell"]
    assert orders[0]["status"] == "filled" and orders[0]["cum_qty"] == 1
    assert orders[0]["avg_fill_price"] == pytest.approx(738.79)
    assert orders[0]["create_ts"] == "2026-11-17T15:00:53+00:00"
    assert orders[1]["avg_fill_price"] == pytest.approx(737.954)
    assert [f["fee"] for f in fills] == [None, None]
    assert fills[0]["fee_source"] == "not_reported"

    # Requirement: observations must not pose as engine-routed orders or fills.
    assert _count("paper_orders") == 0
    assert _count("execution_fills") == 0
    assert _count("execution_positions") == 0


def test_sync_records_read_only_reconciliation(broker):
    result = broker_sync.sync()
    recon = result["reconciliation"]
    assert recon["status"] == "match"
    assert recon["routing"] == "supervised_unrouted"
    assert recon["detail"]["broker_orders_not_routed_by_engine"] == sorted([BUY_ID, SELL_ID])
    assert recon["detail"]["position_mismatches"] == []
    with session() as conn:
        decision = conn.execute("SELECT * FROM decisions WHERE actor='broker-sync'").fetchone()
    assert decision["kind"] == "broker_reconciliation"


def test_repeated_sync_is_idempotent(broker):
    broker_sync.sync()
    broker_sync.sync()

    assert _count("broker_orders") == 2
    assert _count("broker_fills") == 2
    assert _count("broker_accounts") == 1  # identical funds/positions do not duplicate the equity point
    assert _count("broker_reconciliations") == 1
    with session() as conn:
        decisions = conn.execute("SELECT COUNT(*) AS n FROM decisions WHERE actor='broker-sync'").fetchone()["n"]
    assert decisions == 1
    assert _count("broker_sync_runs") == 2  # every pull attempt is audited


def test_sync_refuses_any_other_account(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(broker_sync.moomoo, "sim_funds", lambda account_id: calls.append(account_id))
    with pytest.raises(ValueError, match="configured account"):
        broker_sync.sync("5825020")
    assert calls == []


def test_position_mismatch_is_reported_not_healed(broker):
    broker_sync.sync()
    with session() as conn:
        conn.execute(
            "INSERT INTO execution_positions(account_id, symbol, qty, avg_price, source, updated_at) VALUES (?,?,?,?,?,?)",
            (settings.account_id, "SPY", 1.0, 738.79, "broker", "2026-11-17T15:00:00+00:00"),
        )
    result = broker_sync.reconcile_only()

    assert result["status"] == "mismatch"
    assert result["detail"]["position_mismatches"] == [{"symbol": "SPY", "broker_qty": 0.0, "ledger_qty": 1.0}]
    with session() as conn:
        ledger = conn.execute("SELECT qty FROM execution_positions WHERE symbol='SPY'").fetchone()
    assert ledger["qty"] == 1.0  # never auto-corrected


def test_failed_history_does_not_invent_missing_engine_orders(broker, monkeypatch):
    with session() as conn:
        conn.execute(
            "INSERT INTO paper_orders(idempotency, strategy, symbol, side, qty, order_type, status, broker_order_id,"
            " request_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("engine-1", "A", "SPY", "buy", 1, "market", "filled", "ENG-1", "{}", "2026-11-17T14:00:00+00:00", "2026-11-17T14:00:00+00:00"),
        )
    monkeypatch.setattr(broker_sync.moomoo, "sim_history_orders", lambda *a, **k: _failed("history down"))
    result = broker_sync.sync()

    assert result["status"] == "partial"
    assert result["reconciliation"]["status"] == "match"
    assert result["reconciliation"]["routing"] == "unavailable"
    assert result["reconciliation"]["detail"]["engine_orders_missing_at_broker"] == []


def test_journal_and_overview_expose_broker_trades(broker):
    from fastapi.testclient import TestClient

    from app.main import app

    broker_sync.sync()
    client = TestClient(app)

    journal = client.get("/api/journal").json()
    assert len(journal["broker_orders"]) == 2
    assert journal["paper_orders"] == []
    assert journal["broker_orders"][0]["broker_order_id"] in {BUY_ID, SELL_ID}
    assert "supervised" in journal["note"].lower()
    assert "read-only" in journal["broker_note"].lower()

    overview = client.get("/api/overview").json()
    assert overview["account"]["total_asset"] == pytest.approx(99997.174)
    assert overview["account"]["source"] == "moomoo-broker-sync"
    assert overview["account"]["read_only"] is True
    assert overview["pnl"]["cumulative"] == pytest.approx(-2.826)
    assert len(overview["equity_curve"]) == 1


def test_broker_endpoint_matches_journal(broker):
    from fastapi.testclient import TestClient

    from app.main import app

    broker_sync.sync()
    body = TestClient(app).get("/api/broker").json()
    assert body["account"]["total_asset"] == pytest.approx(99997.174)
    assert body["sync"]["status"] == "ok"
    assert len(body["orders"]) == 2
    assert body["fees_reported"] is False


def test_cli_guard_allows_only_read_order_commands():
    for args in (
        ["sim", "order", "history", "-a", "5829922", "-m", "US"],
        ["sim", "order", "list", "-a", "5829922", "-m", "US"],
        ["sim", "position", "-a", "5829922", "-m", "US"],
        ["sim", "account", "funds", "-a", "5829922"],
        ["sim", "account", "list"],
    ):
        moomoo._guard(args)

    for args in (
        ["sim", "order", "buy"],
        ["sim", "order", "sell"],
        ["sim", "order", "place"],
        ["sim", "order", "modify"],
        ["sim", "order", "cancel"],
        ["sim", "order", "max-qty"],
        ["sim", "order", "list", "place"],
        ["sim", "position", "buy"],
        ["order", "history"],
        ["trading", "order", "place"],
    ):
        with pytest.raises(moomoo.CommandNotAllowed):
            moomoo._guard(args)
