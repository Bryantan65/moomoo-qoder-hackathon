from __future__ import annotations

import threading
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from app import execution, risk
from app.db import init_db, session
from app.execution import ExecutionEngine, Intent, MockBroker

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 17, 11, 0, tzinfo=NY)  # Tuesday, regular session
EOD = datetime(2026, 11, 17, 15, 56, tzinfo=NY)

TABLES = (
    "paper_orders",
    "execution_fills",
    "execution_positions",
    "reconciliation_runs",
    "decisions",
    "risk_events",
    "system_state",
)


def _clear() -> None:
    init_db()
    with session() as conn:
        for table in TABLES:
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM bars")


@pytest.fixture(autouse=True)
def clean_state():
    _clear()
    yield
    risk.set_kill_switch(False)
    _clear()


def _seed_bar(symbol: str, now: datetime, close: float) -> None:
    ts = int((now - timedelta(minutes=5)).timestamp())
    with session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, ingested_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (symbol, "30m", ts, close, close, close, close, 1000, 0, "test-exec", now.isoformat()),
        )


def _seed_ledger(symbol: str, qty: float, price: float, account_id: str | None = None) -> None:
    with session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO execution_positions(account_id, symbol, qty, avg_price, source, updated_at) VALUES (?,?,?,?,?,?)",
            (account_id or execution.settings.account_id, symbol, qty, price, "broker", NOW.isoformat()),
        )


def _intent(**overrides) -> Intent:
    values = dict(
        strategy="A",
        symbol="SPY",
        side="buy",
        qty=10,
        price=100.0,
        idempotency=f"test-{uuid4().hex[:8]}",
        order_type="market",
    )
    values.update(overrides)
    return Intent(**values)


def _engine(broker: MockBroker | None = None, *, allow_delivery: bool = True) -> tuple[MockBroker, ExecutionEngine]:
    broker = broker or MockBroker()
    return broker, ExecutionEngine(broker, allow_delivery=allow_delivery)


def _rules(out: dict) -> dict[str, dict]:
    return {row["rule"]: row for row in (out.get("evaluation") or {}).get("checks", [])}


def _order_row(idempotency: str) -> dict:
    with session() as conn:
        row = conn.execute("SELECT * FROM paper_orders WHERE idempotency=?", (idempotency,)).fetchone()
    return dict(row) if row else {}


def test_successful_buy_fills_and_updates_ledger() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine()
    out = engine.submit(_intent(), now=NOW)

    assert out["status"] == "filled"
    assert out["order"]["broker_order_id"].startswith("MOCK-")
    assert out["order"]["filled_qty"] == pytest.approx(10)
    assert out["order"]["avg_fill_price"] == pytest.approx(100)
    ledger = execution._ledger_positions(engine.account_id)
    assert ledger["SPY"]["qty"] == pytest.approx(10)
    assert broker.cash_balance == pytest.approx(99_000)
    assert len(broker.orders) == 1
    with session() as conn:
        fills = conn.execute("SELECT COUNT(*) FROM execution_fills").fetchone()[0]
    assert fills == 1


def test_successful_sell_closes_position() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine()
    entry = _intent(qty=10)
    assert engine.submit(entry, now=NOW)["status"] == "filled"

    exit_intent = _intent(side="sell", qty=10, idempotency=f"exit-{entry.idempotency}")
    out = engine.submit(exit_intent, now=NOW)
    assert out["status"] == "filled"
    assert execution._ledger_positions(engine.account_id) == {}
    assert broker.positions() == {}
    assert broker.cash_balance == pytest.approx(100_000)


def test_insufficient_cash_is_blocked() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine(MockBroker(cash=500.0))
    out = engine.submit(_intent(qty=10), now=NOW)

    assert out["status"] == "blocked"
    assert _rules(out)["buying_power"]["passed"] is False
    assert broker.orders == []
    assert _order_row(out["order"]["idempotency"])["status"] == "blocked"


def test_concentration_cap_blocks_oversized_order() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine()
    out = engine.submit(_intent(qty=450), now=NOW)  # 45% of equity

    assert out["status"] == "blocked"
    rules = _rules(out)
    assert rules["execution_symbol_budget"]["passed"] is False
    assert rules["symbol_weight"]["passed"] is False
    assert broker.orders == []


def test_duplicate_idempotency_never_resubmits() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine()
    intent = _intent()
    assert engine.submit(intent, now=NOW)["status"] == "filled"
    second = engine.submit(intent, now=NOW)

    assert second["status"] == "duplicate"
    assert len(broker.orders) == 1
    with session() as conn:
        count = conn.execute("SELECT COUNT(*) FROM paper_orders").fetchone()[0]
    assert count == 1


def test_rejected_order_is_recorded_without_position() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine(MockBroker(outcome="rejected"))
    out = engine.submit(_intent(), now=NOW)

    assert out["status"] == "rejected"
    assert out["order"]["error"] == "simulated rejection"
    assert execution._ledger_positions(engine.account_id) == {}
    with session() as conn:
        events = conn.execute("SELECT rule FROM risk_events WHERE rule='order_rejected'").fetchall()
    assert len(events) == 1


def test_partial_fill_only_books_filled_quantity() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine(MockBroker(outcome="partial"))
    out = engine.submit(_intent(qty=10), now=NOW)

    assert out["status"] == "partially_filled"
    assert out["order"]["filled_qty"] == pytest.approx(5)
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(5)


def test_timeout_after_accept_is_resolved_by_reconciliation_without_resubmission() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine(MockBroker(outcome="timeout"))
    out = engine.submit(_intent(), now=NOW)

    assert out["status"] == "unknown"
    assert out["order"]["error"]
    assert len(broker.orders) == 1

    recon = engine.reconcile(now=NOW)
    assert [row["status"] for row in recon["resolved_orders"]] == ["filled"]
    assert recon["status"] == "match"
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(10)
    assert _order_row(out["order"]["idempotency"])["status"] == "filled"
    assert len(broker.orders) == 1  # never resubmitted


def test_simultaneous_orders_cannot_breach_symbol_budget() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine()
    results: list[dict] = []
    barrier = threading.Barrier(2)

    # 60% of the active per-symbol budget each: one fits, both together breach it (budget comes from config).
    qty = int(execution.execution_limits()["symbol_budget"] * 100_000 / 100.0 * 0.6)

    def run() -> None:
        intent = _intent(qty=qty)
        barrier.wait()
        results.append(engine.submit(intent, now=NOW))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    statuses = sorted(row["status"] for row in results)
    assert statuses == ["blocked", "filled"]
    assert len(broker.orders) == 1


def test_stale_or_missing_data_blocks_entry() -> None:
    _seed_bar("SPY", NOW, 90.0)  # order priced at 100 is >1% away from last close
    broker, engine = _engine()
    out = engine.submit(_intent(), now=NOW)
    assert out["status"] == "blocked"
    assert _rules(out)["stale_price"]["passed"] is False

    with session() as conn:
        conn.execute("DELETE FROM bars")
    no_data = engine.evaluate(_intent(), now=NOW)
    assert no_data["allowed"] is False
    rules = {row["rule"]: row for row in no_data["checks"]}
    assert rules["data_freshness"]["passed"] is False


def test_eod_liquidation_flattens_and_never_flips() -> None:
    _seed_bar("SPY", EOD, 101.0)
    broker = MockBroker(positions={"SPY": 10})
    engine = ExecutionEngine(broker, allow_delivery=True)
    _seed_ledger("SPY", 10, 100.0)

    result = engine.flatten_eod(now=EOD)

    assert [row["symbol"] for row in result["results"]] == ["SPY"]
    row = result["results"][0]
    assert row["submit"] == "filled"
    assert row["flipped"] is False
    assert row["remaining"] == 0
    assert broker.positions() == {}
    order = broker.orders[0]
    assert order["filled_qty"] == pytest.approx(10)


def test_eod_liquidation_blocks_new_entry_in_window() -> None:
    _seed_bar("SPY", EOD, 100.0)
    broker, engine = _engine()
    out = engine.submit(_intent(), now=EOD)
    assert out["status"] == "blocked"
    assert _rules(out)["eod_entries"]["passed"] is False
    assert broker.orders == []


def test_account_mismatch_and_wrong_account_type_block() -> None:
    _seed_bar("SPY", NOW, 100.0)
    for broker in (
        MockBroker(account_id="5825014"),
        MockBroker(account_type=1),
        MockBroker(title="US futures paper"),
        MockBroker(account_id="5825020"),
    ):
        engine = ExecutionEngine(broker, allow_delivery=True)
        out = engine.submit(_intent(), now=NOW)
        assert out["status"] == "blocked", broker.account_id
        assert broker.orders == []


def test_missing_trading_permission_blocks() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine(MockBroker(permissions="read"))
    out = engine.submit(_intent(), now=NOW)
    assert out["status"] == "blocked"
    assert _rules(out)["trading_permission"]["passed"] is False
    assert broker.orders == []


def test_delivery_disabled_records_intent_but_sends_nothing() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine(allow_delivery=False)
    out = engine.submit(_intent(), now=NOW)

    assert out["status"] == "blocked_disabled"
    assert out["evaluation"]["allowed"] is True
    assert broker.orders == []


def test_kill_switch_blocks_entry_but_allows_liquidation() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker = MockBroker(positions={"SPY": 10})
    engine = ExecutionEngine(broker, allow_delivery=True)
    _seed_ledger("SPY", 10, 100.0)
    risk.set_kill_switch(True, "test")

    entry = engine.submit(_intent(), now=NOW)
    assert entry["status"] == "blocked"
    assert _rules(entry)["kill_switch"]["passed"] is False

    exit_intent = _intent(side="sell", qty=10, idempotency="kill-switch-exit")
    out = engine.submit(exit_intent, now=NOW)
    assert out["status"] == "filled"
    assert broker.positions() == {}


def test_short_entry_requires_verified_capacity() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine(MockBroker(short_capacity=100.0))
    out = engine.submit(_intent(side="sell", qty=50), now=NOW)
    assert out["status"] == "filled"
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(-50)

    blocked_broker, blocked_engine = _engine(MockBroker(short_capacity=None))
    out = blocked_engine.submit(_intent(side="sell", qty=10), now=NOW)
    assert out["status"] == "blocked"
    assert _rules(out)["short_capacity"]["passed"] is False


def test_missed_scheduler_heartbeat_blocks_automated_entries() -> None:
    _seed_bar("SPY", NOW, 100.0)
    _, engine = _engine()
    stale = engine.evaluate(_intent(), now=NOW, require_heartbeat=True)
    assert stale["allowed"] is False
    assert {row["rule"] for row in stale["violations"]} == {"scheduler_heartbeat"}

    execution.heartbeat(NOW - timedelta(minutes=5))
    fresh = engine.evaluate(_intent(), now=NOW, require_heartbeat=True)
    assert fresh["allowed"] is True


def test_reconcile_detects_unmanaged_broker_position() -> None:
    broker, engine = _engine(MockBroker(positions={"QQQ": 3}))
    recon = engine.reconcile(now=NOW)
    assert recon["status"] == "mismatch"
    assert recon["mismatches"][0]["symbol"] == "QQQ"
    with session() as conn:
        row = conn.execute("SELECT status FROM reconciliation_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert row["status"] == "mismatch"


def test_ticket_broker_reports_missing_agent_state_instead_of_guessing() -> None:
    _, engine = _engine()
    engine.broker = execution.McpTicketBroker()
    preflight = engine.preflight()
    assert preflight["passed"] is False
    rules = {row["rule"]: row for row in preflight["checks"]}
    assert rules["broker_reachable"]["passed"] is False

    execution.record_agent_state(
        account={"ok": True, "account_id": execution.settings.account_id, "market": 100, "account_type": 2, "title": execution.COMPETITION_TITLE, "permissions": "trade"},
        cash={"ok": True, "cash": 100_000.0, "total_asset": 100_000.0, "buying_power": 200_000.0},
        positions={},
        short_capacity={"SPY": 225.0},
    )
    assert engine.preflight()["passed"] is True


def _fills_count() -> int:
    with session() as conn:
        return conn.execute("SELECT COUNT(*) FROM execution_fills").fetchone()[0]


def _ticket_engine() -> ExecutionEngine:
    """An engine whose broker is the ticket path, with verified agent state so the gate passes.

    Submitting stores a ticket (the backend never sends). `_dispatched_ticket` then approves and claims it, which
    is the only state in which a broker report is accepted.
    """
    execution.record_agent_state(
        account={
            "ok": True,
            "account_id": execution.settings.account_id,
            "market": 100,
            "account_type": 2,
            "title": execution.COMPETITION_TITLE,
            "permissions": "trade",
        },
        cash={"ok": True, "cash": 100_000.0, "total_asset": 100_000.0, "buying_power": 200_000.0},
        positions={},
        short_capacity={"SPY": 225.0},
    )
    return ExecutionEngine(execution.McpTicketBroker(), allow_delivery=True)


def _dispatched_ticket(engine: ExecutionEngine, **overrides) -> Intent:
    """Create -> owner approval -> agent claim: the ticket ends `dispatching`, ready for a broker report."""
    intent = _intent(**overrides)
    out = engine.submit(intent, now=NOW)
    assert out["status"] == "awaiting_approval", out  # require_human_approval defaults to true
    execution.approve_ticket(intent.idempotency, now=NOW)
    claim = execution.claim_tickets("agent-test", now=NOW, engine=engine)
    assert [row["idempotency"] for row in claim["claimed"]] == [intent.idempotency], claim
    assert engine._load_order(intent.idempotency)["status"] == "dispatching"
    return intent


def test_repeated_and_cumulative_fill_reports_apply_only_the_delta() -> None:
    _seed_bar("SPY", NOW, 100.0)
    engine = _ticket_engine()
    ticket = _dispatched_ticket(engine).idempotency

    execution.record_report(ticket, {"status": "partially_filled", "broker_order_id": "SIM-1", "filled_qty": 4, "avg_price": 100.0})
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(4)

    execution.record_report(ticket, {"status": "partially_filled", "broker_order_id": "SIM-1", "filled_qty": 4, "avg_price": 100.0})
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(4)

    execution.record_report(ticket, {"status": "filled", "broker_order_id": "SIM-1", "filled_qty": 10, "avg_price": 100.0})
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(10)
    execution.record_report(ticket, {"status": "filled", "broker_order_id": "SIM-1", "filled_qty": 10, "avg_price": 100.0})
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(10)
    assert _fills_count() == 2  # 4 + 6, not 4 + 4 + 10 + 10

    execution.record_report(ticket, {"status": "partially_filled", "broker_order_id": "SIM-1", "filled_qty": 6, "avg_price": 100.0})
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(10)
    order = _order_row(ticket)
    assert order["status"] == "filled"  # a stale partial report cannot downgrade a fill
    assert order["filled_qty"] == pytest.approx(10)


def test_report_cannot_fill_more_than_the_ticket() -> None:
    _seed_bar("SPY", NOW, 100.0)
    engine = _ticket_engine()
    ticket = _dispatched_ticket(engine).idempotency

    with pytest.raises(ValueError):
        execution.record_report(ticket, {"status": "filled", "filled_qty": 11, "avg_price": 100.0})
    with pytest.raises(ValueError):
        execution.record_report(ticket, {"status": "FILLED_ALL", "filled_qty": 1, "avg_price": 100.0})
    with pytest.raises(ValueError):
        execution.record_report(ticket, {"status": "filled", "filled_qty": 1, "avg_price": 0})

    assert execution._ledger_positions(engine.account_id) == {}
    assert _fills_count() == 0
    assert _order_row(ticket)["filled_qty"] == pytest.approx(0)


def test_report_for_blocked_ticket_is_rejected() -> None:
    _seed_bar("SPY", NOW, 100.0)
    _, engine = _engine(MockBroker(cash=500.0))
    out = engine.submit(_intent(qty=10), now=NOW)
    assert out["status"] == "blocked"

    with pytest.raises(ValueError, match="not reportable"):
        execution.record_report(out["order"]["idempotency"], {"status": "filled", "filled_qty": 10, "avg_price": 100.0})
    assert execution._ledger_positions(engine.account_id) == {}
    assert _fills_count() == 0
    assert _order_row(out["order"]["idempotency"])["status"] == "blocked"


def test_report_for_delivery_disabled_ticket_is_rejected() -> None:
    _seed_bar("SPY", NOW, 100.0)
    _, engine = _engine(allow_delivery=False)
    out = engine.submit(_intent(), now=NOW)
    assert out["status"] == "blocked_disabled"

    with pytest.raises(ValueError, match="not reportable"):
        execution.record_report(out["order"]["idempotency"], {"status": "filled", "filled_qty": 10, "avg_price": 100.0})
    assert execution._ledger_positions(engine.account_id) == {}
    assert _fills_count() == 0


def test_report_for_failed_ticket_is_rejected() -> None:
    _seed_bar("SPY", NOW, 100.0)
    _, engine = _engine(MockBroker(outcome="failed"))
    out = engine.submit(_intent(), now=NOW)
    assert out["status"] == "failed"

    with pytest.raises(ValueError, match="not reportable"):
        execution.record_report(out["order"]["idempotency"], {"status": "filled", "filled_qty": 10, "avg_price": 100.0})
    assert execution._ledger_positions(engine.account_id) == {}


def test_after_hours_entries_are_blocked_for_strategy_a() -> None:
    after_hours = datetime(2026, 11, 17, 17, 0, tzinfo=NY)
    _seed_bar("SPY", after_hours, 100.0)
    broker, engine = _engine()
    out = engine.submit(_intent(), now=after_hours)

    assert out["status"] == "blocked"
    rules = _rules(out)
    assert rules["strategy_session"]["passed"] is False
    assert rules["order_type_session"]["passed"] is False  # market orders do not exist after 16:00
    assert broker.orders == []


def test_after_hours_exit_is_allowed_only_as_a_limit_order() -> None:
    after_hours = datetime(2026, 11, 17, 17, 0, tzinfo=NY)
    _seed_bar("SPY", after_hours, 100.0)
    broker = MockBroker(positions={"SPY": 10})
    engine = ExecutionEngine(broker, allow_delivery=True)
    _seed_ledger("SPY", 10, 100.0)

    market_exit = engine.evaluate(_intent(side="sell", qty=10), now=after_hours)
    market_rules = {row["rule"]: row for row in market_exit["checks"]}
    assert market_rules["order_type_session"]["passed"] is False
    assert market_rules["strategy_session"]["passed"] is True  # exits may reduce exposure

    limit_exit = engine.evaluate(
        _intent(side="sell", qty=10, order_type="limit", limit_price=100.0), now=after_hours
    )
    limit_rules = {row["rule"]: row for row in limit_exit["checks"]}
    assert limit_rules["order_type_session"]["passed"] is True
    assert limit_exit["allowed"] is True


def test_early_close_blocks_new_entries_from_1255() -> None:
    early = datetime(2026, 11, 27, 12, 56, tzinfo=NY)
    _seed_bar("SPY", early, 100.0)
    broker, engine = _engine()
    out = engine.submit(_intent(), now=early)

    assert out["status"] == "blocked"
    assert _rules(out)["eod_entries"]["passed"] is False
    assert broker.orders == []


def test_holiday_blocks_all_orders() -> None:
    holiday = datetime(2026, 11, 26, 12, 0, tzinfo=NY)
    _seed_bar("SPY", holiday, 100.0)
    broker, engine = _engine()
    out = engine.submit(_intent(), now=holiday)

    assert out["status"] == "blocked"
    assert _rules(out)["market_open"]["passed"] is False
    assert broker.orders == []


def test_short_lifecycle_stop_cover_flattens_the_ledger() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker, engine = _engine(MockBroker(short_capacity=100.0))
    entry = engine.submit(_intent(side="sell", qty=50, idempotency="short-entry"), now=NOW)
    assert entry["status"] == "filled"
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(-50)
    assert broker.cash_balance == pytest.approx(105_000)

    _seed_bar("SPY", NOW, 99.0)  # short stop triggers: price falls through the entry
    cover = engine.submit(
        _intent(side="buy", qty=50, price=99.0, order_type="limit", limit_price=99.0, idempotency="short-cover"),
        now=NOW,
    )
    assert cover["status"] == "filled"
    assert cover["order"]["avg_fill_price"] == pytest.approx(99.0)
    assert execution._ledger_positions(engine.account_id) == {}
    assert broker.positions() == {}
    assert broker.cash_balance == pytest.approx(100_050)


def test_cover_reduces_exposure_without_fresh_short_capacity() -> None:
    _seed_bar("SPY", NOW, 100.0)
    broker = MockBroker(positions={"SPY": -50}, short_capacity=None)
    engine = ExecutionEngine(broker, allow_delivery=True)
    _seed_ledger("SPY", -50, 100.0)

    out = engine.submit(_intent(side="buy", qty=50), now=NOW)

    assert out["status"] == "filled"
    assert "short_capacity" not in _rules(out)
    assert execution._ledger_positions(engine.account_id) == {}
    assert broker.positions() == {}


def test_agent_report_after_timeout_books_once_and_reconcile_does_not_double_book() -> None:
    _seed_bar("SPY", NOW, 100.0)
    _, engine = _engine(MockBroker(outcome="timeout"))
    out = engine.submit(_intent(), now=NOW)
    assert out["status"] == "unknown"
    assert execution._ledger_positions(engine.account_id) == {}

    execution.record_report(
        out["order"]["idempotency"],
        {"status": "filled", "broker_order_id": "MOCK-00001", "filled_qty": 10, "avg_price": 100.0},
    )
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(10)
    assert _fills_count() == 1

    recon = engine.reconcile(now=NOW)
    assert recon["resolved_orders"] == []  # already resolved by the agent report
    assert recon["status"] == "match"
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(10)
    assert _fills_count() == 1


def test_report_after_reconciliation_is_a_no_op() -> None:
    _seed_bar("SPY", NOW, 100.0)
    _, engine = _engine(MockBroker(outcome="timeout"))
    out = engine.submit(_intent(), now=NOW)
    ticket = out["order"]["idempotency"]

    recon = engine.reconcile(now=NOW)
    assert [row["status"] for row in recon["resolved_orders"]] == ["filled"]
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(10)
    assert _fills_count() == 1

    execution.record_report(ticket, {"status": "filled", "broker_order_id": "MOCK-00001", "filled_qty": 10, "avg_price": 100.0})
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(10)
    assert _fills_count() == 1
    assert _order_row(ticket)["status"] == "filled"


def test_after_hours_flatten_uses_limit_orders_and_never_flips() -> None:
    after_hours = datetime(2026, 11, 17, 17, 0, tzinfo=NY)
    _seed_bar("SPY", after_hours, 100.0)
    _seed_bar("QQQ", after_hours, 100.0)
    broker = MockBroker(positions={"SPY": 10, "QQQ": -5})
    engine = ExecutionEngine(broker, allow_delivery=True)
    _seed_ledger("SPY", 10, 100.0)
    _seed_ledger("QQQ", -5, 100.0)

    result = engine.flatten_eod(now=after_hours)

    assert {row["symbol"]: row["submit"] for row in result["results"]} == {"SPY": "filled", "QQQ": "filled"}
    assert all(row["flipped"] is False and row["remaining"] == 0 for row in result["results"])
    assert broker.positions() == {}
    for symbol, side in (("SPY", "sell"), ("QQQ", "buy")):
        order = _order_row(f"eod-2026-11-17-{symbol}-late")  # outside the pre-close window: the "late" attempt key
        assert order["status"] == "filled"
        assert order["order_type"] == "limit"
        assert order["side"] == side
        assert order["limit_price"] == pytest.approx(100.0)


def test_buy_to_cover_is_not_blocked_by_low_cash() -> None:
    """2026-11-19: the overnight sleeves used the cash, then the QQQ short's flatten (a buy) failed the cash check
    four times and the short stayed open overnight. Covering returns borrowed shares; it needs no free cash."""
    _seed_bar("QQQ", NOW, 645.7)
    _seed_ledger("QQQ", -39, 649.84)
    broker, engine = _engine(MockBroker(cash=19_257.0, positions={"QQQ": -39}))
    cover = engine.submit(Intent(strategy="execution", symbol="QQQ", side="buy", qty=39, price=645.7,
                                 idempotency="cover-QQQ"), now=NOW)
    assert _rules(cover)["buying_power"]["passed"] is True
    assert "buy-to-cover exempt" in _rules(cover)["buying_power"]["detail"]


def test_a_buy_that_flips_a_short_to_a_long_still_needs_cash() -> None:
    _seed_bar("QQQ", NOW, 645.7)
    _seed_ledger("QQQ", -39, 649.84)
    broker, engine = _engine(MockBroker(cash=19_257.0, positions={"QQQ": -39}))
    flip = engine.submit(Intent(strategy="A", symbol="QQQ", side="buy", qty=70, price=645.7, idempotency="flip-QQQ"), now=NOW)
    assert _rules(flip)["buying_power"]["passed"] is False
    assert flip["status"] == "blocked" and broker.orders == []
