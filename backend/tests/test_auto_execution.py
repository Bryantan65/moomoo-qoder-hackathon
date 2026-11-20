"""MCP ticket dispatch: lifecycle, claiming, exposure incl. pending orders, flatten window and failure modes.

Every test drives the real ExecutionEngine with the McpTicketBroker (the production adapter). Nothing here can
reach a broker: the backend only stores tickets, and "the agent" is simulated by claim/report calls.
"""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app import execution, risk
from app.db import init_db, session
from app.execution import ExecutionEngine, Intent

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 17, 11, 0, tzinfo=NY)          # Tuesday, regular session
TABLES = ("paper_orders", "execution_fills", "execution_positions", "reconciliation_runs", "decisions", "risk_events", "system_state")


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


@pytest.fixture()
def auto(monkeypatch):
    """Paper delivery on, no human approval, starter budgets 10% / 30% (the owner's go-live settings)."""
    raw = dict(execution.settings.raw)
    raw["execution"] = {**(raw.get("execution") or {}), "limits": {"symbol_budget": 0.10, "gross_budget": 0.30}}
    monkeypatch.setattr(
        execution,
        "settings",
        replace(
            execution.settings,
            allow_order_submission=True,
            automation_enabled=True,
            execution_mode="paper",
            require_human_approval=False,
            raw=raw,
        ),
    )


def _bar(symbol: str, close: float, at: datetime = NOW) -> None:
    ts = int((at - timedelta(minutes=5)).timestamp())
    with session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, ingested_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (symbol, "30m", ts, close, close, close, close, 1000, 0, "test-auto", at.isoformat()),
        )


def _agent_state(
    positions: dict | None = None,
    short_capacity: dict | None = None,
    orders: list | None = None,
    since: datetime | None = None,
    at: datetime = NOW,
) -> None:
    """Record agent facts as if reported at `at` (the test's clock), so freshness never depends on wall time."""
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
        positions=positions or {},
        short_capacity=short_capacity if short_capacity is not None else {"SPY": 500.0, "QQQ": 500.0, "IWM": 500.0},
        orders=orders,
        orders_since=since.isoformat() if since else None,
    )
    _stamp_state(at)


def _stamp_state(at: datetime) -> None:
    stamp = at.astimezone(timezone.utc).isoformat()
    with session() as conn:
        conn.execute("UPDATE system_state SET updated_at=? WHERE key LIKE 'execution.%'", (stamp,))
        row = conn.execute("SELECT value FROM system_state WHERE key='execution.broker_orders_meta'").fetchone()
        if row:
            meta = json.loads(row["value"])
            meta["reported_at"] = stamp
            conn.execute("UPDATE system_state SET value=? WHERE key='execution.broker_orders_meta'", (json.dumps(meta),))


def _engine() -> ExecutionEngine:
    return ExecutionEngine(execution.McpTicketBroker(), allow_delivery=True)


def _intent(symbol: str = "SPY", side: str = "buy", qty: float = 50, price: float = 100.0, key: str | None = None) -> Intent:
    return Intent(strategy="A", symbol=symbol, side=side, qty=qty, price=price, idempotency=key or f"t-{symbol}-{side}-{qty:g}")


def _status(key: str) -> str:
    with session() as conn:
        return conn.execute("SELECT status FROM paper_orders WHERE idempotency=?", (key,)).fetchone()["status"]


def _rules(evaluation: dict) -> dict:
    return {row["rule"]: row for row in evaluation["checks"]}


def _age_state(at: datetime, seconds: int) -> None:
    _stamp_state(at - timedelta(seconds=seconds))


# --------------------------------------------------------------------------- flatten window (calendar-anchored)


def test_flatten_window_tracks_the_calendar_close_not_a_fixed_clock() -> None:
    normal = lambda h, m: execution.flatten_window(datetime(2026, 11, 17, h, m, tzinfo=NY))  # noqa: E731
    assert normal(15, 39)["active"] is False
    assert normal(15, 40)["active"] is True and normal(15, 40)["slot"] == 0
    assert normal(15, 55)["slot"] == 3
    assert normal(16, 0)["active"] is False  # at the close it is too late; the window ends before it

    early = lambda h, m: execution.flatten_window(datetime(2026, 11, 27, h, m, tzinfo=NY))  # noqa: E731
    assert early(12, 39)["active"] is False
    assert early(12, 40)["active"] is True and early(12, 40)["early_close"] is True
    assert early(13, 0)["active"] is False
    assert early(13, 55)["active"] is False  # never an exit scheduled after the 13:00 early close
    assert execution.flatten_window(datetime(2026, 11, 26, 15, 45, tzinfo=NY))["active"] is False  # Thanksgiving


def test_entries_are_refused_in_the_flatten_window_but_exits_pass(auto) -> None:
    at = datetime(2026, 11, 17, 15, 42, tzinfo=NY)
    _bar("SPY", 100.0, at)
    _agent_state(positions={"SPY": {"qty": 50, "avg_price": 100.0}}, at=at)
    engine = _engine()
    long_entry = engine.evaluate(_intent(side="buy", qty=10), now=at)
    assert _rules(long_entry)["flatten_window_entries"]["passed"] is False
    exit_ = engine.evaluate(_intent(side="sell", qty=50), now=at)
    assert "flatten_window_entries" not in _rules(exit_)
    assert exit_["allowed"], exit_["violations"]


def test_risk_engine_blocks_short_entries_in_the_eod_window_too() -> None:
    portfolio = risk.Portfolio(equity=100_000.0, cash=100_000.0, positions={}, day_start_equity=100_000.0, peak_equity=100_000.0)
    at = datetime(2026, 11, 17, 15, 57, tzinfo=NY)
    from app import market_calendar

    market = risk.MarketContext(
        data_age_seconds=60, now=at, orders_today=0, session=market_calendar.session_for(at).to_dict()
    )
    short = risk.evaluate(risk.OrderIntent("A", "SPY", "sell", 10, 100.0, "short-eod"), portfolio, market)
    assert {c["rule"]: c for c in short["checks"]}["eod_window"]["passed"] is False


# --------------------------------------------------------------------------- budgets include pending orders


def test_symbol_budget_is_ten_percent_and_counts_pending_tickets(auto) -> None:
    _bar("SPY", 100.0)
    _agent_state()
    engine = _engine()
    assert _rules(engine.evaluate(_intent(qty=95), now=NOW))["execution_symbol_budget"]["passed"] is True
    assert _rules(engine.evaluate(_intent(qty=120), now=NOW))["execution_symbol_budget"]["passed"] is False

    first = engine.submit(_intent(qty=60, key="spy-1"), now=NOW)
    assert first["status"] == "approved_pending_dispatch"
    second = engine.evaluate(_intent(qty=60, key="spy-2"), now=NOW)
    rules = _rules(second)
    assert rules["execution_symbol_budget"]["passed"] is False  # 60 pending + 60 new = 12%
    assert rules["symbol_ticket_open"]["passed"] is False


def test_gross_budget_counts_pending_tickets_across_symbols(auto, monkeypatch) -> None:
    raw = dict(execution.settings.raw)
    raw["execution"] = {**raw["execution"], "limits": {"symbol_budget": 0.10, "gross_budget": 0.15}}
    monkeypatch.setattr(execution, "settings", replace(execution.settings, raw=raw))
    for symbol in ("SPY", "QQQ"):
        _bar(symbol, 100.0)
    _agent_state()
    engine = _engine()
    assert engine.submit(_intent("SPY", qty=90, key="g-spy"), now=NOW)["status"] == "approved_pending_dispatch"
    qqq = engine.evaluate(_intent("QQQ", qty=90, key="g-qqq"), now=NOW)  # 9% pending + 9% new = 18% > 15%
    assert _rules(qqq)["execution_gross_budget"]["passed"] is False


def test_config_can_only_tighten_budgets(monkeypatch) -> None:
    raw = dict(execution.settings.raw)
    raw["execution"] = {**(raw.get("execution") or {}), "limits": {"symbol_budget": 0.9, "gross_budget": 5.0}}
    monkeypatch.setattr(execution, "settings", replace(execution.settings, raw=raw))
    limits = execution.execution_limits()
    assert limits["symbol_budget"] == execution.EXECUTION_LIMITS["symbol_budget"]
    assert limits["gross_budget"] == execution.EXECUTION_LIMITS["gross_budget"]


def test_exposure_reducing_exit_is_never_blocked_by_a_budget(auto) -> None:
    _bar("SPY", 100.0)
    _agent_state(positions={"SPY": {"qty": 150, "avg_price": 100.0}})  # 15%: over budget after a price move
    out = _engine().evaluate(_intent(side="sell", qty=150), now=NOW)
    rules = _rules(out)
    assert rules["execution_symbol_budget"]["passed"] is True
    assert rules["execution_gross_budget"]["passed"] is True


def test_proposal_sizing_matches_the_budget_and_uses_start_of_day_equity(auto) -> None:
    _agent_state()
    engine = _engine()
    capital = execution._proposal_capital(engine, NOW)
    assert capital == pytest.approx(100_000 * 0.10 * len(execution.settings.universe) * execution.PROPOSAL_BUDGET_FILL)
    execution.record_agent_state(
        account={"ok": True, "account_id": execution.settings.account_id, "market": 100, "account_type": 2, "title": execution.COMPETITION_TITLE, "permissions": "trade"},
        cash={"ok": True, "cash": 110_000.0, "total_asset": 110_000.0},
    )
    assert execution._proposal_capital(engine, NOW + timedelta(hours=2)) == pytest.approx(capital)  # intraday gain ignored


# --------------------------------------------------------------------------- lifecycle, approval, claiming


def test_supervised_mode_holds_tickets_until_the_owner_approves(monkeypatch) -> None:
    monkeypatch.setattr(
        execution, "settings", replace(execution.settings, allow_order_submission=True, automation_enabled=True, execution_mode="paper")
    )
    assert execution.settings.require_human_approval is True
    _bar("SPY", 100.0)
    _agent_state()
    engine = _engine()
    assert engine.submit(_intent(qty=10, key="sup-1"), now=NOW)["status"] == "awaiting_approval"
    assert execution.claim_tickets("agent", now=NOW, engine=engine)["claimed"] == []
    execution.approve_ticket("sup-1", now=NOW)
    assert [row["idempotency"] for row in execution.claim_tickets("agent", now=NOW, engine=engine)["claimed"]] == ["sup-1"]
    with pytest.raises(ValueError):
        execution.approve_ticket("sup-1", now=NOW)  # already dispatching


def test_overlapping_agent_runs_never_claim_the_same_ticket(auto) -> None:
    for symbol in ("SPY", "QQQ", "IWM"):
        _bar(symbol, 100.0)
    _agent_state()
    engine = _engine()
    for symbol in ("SPY", "QQQ", "IWM"):
        assert engine.submit(_intent(symbol, qty=20, key=f"race-{symbol}"), now=NOW)["status"] == "approved_pending_dispatch"
    results: list[dict] = []
    barrier = threading.Barrier(4)

    def run(name: str) -> None:
        barrier.wait()
        results.append(execution.claim_tickets(name, now=NOW, engine=_engine()))

    threads = [threading.Thread(target=run, args=(f"agent-{i}",)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    claimed = [row["idempotency"] for result in results for row in result["claimed"]]
    assert sorted(claimed) == ["race-IWM", "race-QQQ", "race-SPY"]  # each exactly once


def test_duplicate_submission_for_the_same_bar_is_a_no_op(auto) -> None:
    _bar("SPY", 100.0)
    _agent_state()
    engine = _engine()
    assert engine.submit(_intent(qty=10, key="A-enter_long-SPY-1"), now=NOW)["status"] == "approved_pending_dispatch"
    assert engine.submit(_intent(qty=10, key="A-enter_long-SPY-1"), now=NOW)["status"] == "duplicate"
    with session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM paper_orders").fetchone()[0] == 1


def test_claim_payload_carries_the_ticket_id_as_order_text(auto) -> None:
    _bar("SPY", 100.0)
    _agent_state()
    engine = _engine()
    engine.submit(_intent(qty=10, key="txt-1"), now=NOW)
    ticket = execution.claim_tickets("agent", now=NOW, engine=engine)["claimed"][0]
    assert ticket["sim_order"]["text"].endswith("txt-1")
    assert ticket["sim_order"]["acc_id"] == execution.settings.account_id
    assert ticket["lease_expires_at"]


# --------------------------------------------------------------------------- failure modes


def test_stale_agent_state_blocks_cycle_and_claim(auto) -> None:
    _bar("SPY", 100.0)
    _agent_state()
    engine = _engine()
    engine.submit(_intent(qty=10, key="stale-1"), now=NOW)
    _age_state(NOW, 600)
    with pytest.raises(execution.StaleBrokerState):
        execution.claim_tickets("agent", now=NOW, engine=engine)
    with pytest.raises(execution.StaleBrokerState):
        execution.run_cycle(now=NOW, engine=engine)
    assert _rules(engine.evaluate(_intent(qty=5), now=NOW))["broker_state_fresh"]["passed"] is False


def test_agent_unavailable_unclaimed_tickets_expire_without_side_effects(auto) -> None:
    _bar("SPY", 100.0)
    _agent_state()
    engine = _engine()
    engine.submit(_intent(qty=10, key="ttl-1"), now=NOW)
    later = NOW + timedelta(minutes=11)
    result = execution.expire_tickets(later)
    assert result["expired"] == ["ttl-1"]
    assert _status("ttl-1") == "expired"
    assert execution._ledger_positions(engine.account_id) == {}
    assert execution._pending_legs() == {}  # expired tickets no longer count as exposure


def test_agent_crash_lapsed_lease_becomes_unknown_and_still_counts_as_exposure(auto) -> None:
    _bar("SPY", 100.0)
    _agent_state()
    engine = _engine()
    engine.submit(_intent(qty=60, key="crash-1"), now=NOW)
    execution.claim_tickets("agent", now=NOW, engine=engine)
    lapsed = execution.expire_tickets(NOW + timedelta(minutes=5))
    assert lapsed["lapsed"] == ["crash-1"]
    assert _status("crash-1") == "unknown"
    follow_up = engine.evaluate(_intent(qty=60, key="crash-2"), now=NOW + timedelta(minutes=5))
    assert _rules(follow_up)["execution_symbol_budget"]["passed"] is False  # the maybe-live order still counts
    assert _rules(follow_up)["symbol_ticket_open"]["passed"] is False


def test_unknown_resolves_from_complete_history_only(auto) -> None:
    _bar("SPY", 100.0)
    _agent_state()
    engine = _engine()
    engine.submit(_intent(qty=10, key="unk-1"), now=NOW)
    claim_at = NOW
    execution.claim_tickets("agent", now=claim_at, engine=engine)
    execution.expire_tickets(NOW + timedelta(minutes=5))

    # History that starts after the claim cannot prove absence: stays unknown.
    _agent_state(orders=[], since=claim_at + timedelta(minutes=1), at=NOW + timedelta(minutes=6))
    engine.reconcile(NOW + timedelta(minutes=6))
    assert _status("unk-1") == "unknown"

    # Complete history (from before the claim, reported after lease + grace) without the ticket: not_submitted.
    _agent_state(orders=[], since=claim_at - timedelta(minutes=1), at=NOW + timedelta(minutes=6))
    engine.reconcile(NOW + timedelta(minutes=6))
    assert _status("unk-1") == "not_submitted"
    assert execution._pending_legs() == {}


def test_unknown_with_a_matching_broker_fill_books_it_once(auto) -> None:
    _bar("SPY", 100.0)
    _agent_state()
    engine = _engine()
    engine.submit(_intent(qty=10, key="unk-fill"), now=NOW)
    execution.claim_tickets("agent", now=NOW, engine=engine)
    execution.expire_tickets(NOW + timedelta(minutes=5))
    history = [{"broker_order_id": "SIM-9", "status": "filled", "text": "A:unk-fill", "filled_qty": 10, "avg_price": 100.0}]
    _agent_state(positions={"SPY": {"qty": 10, "avg_price": 100.0}}, orders=history, since=NOW - timedelta(minutes=1), at=NOW + timedelta(minutes=6))
    engine.reconcile(NOW + timedelta(minutes=6))
    engine.reconcile(NOW + timedelta(minutes=7))
    assert _status("unk-fill") == "filled"
    assert execution._ledger_positions(engine.account_id)["SPY"]["qty"] == pytest.approx(10)


def test_partial_fill_keeps_the_remainder_as_pending_exposure(auto) -> None:
    _bar("SPY", 100.0)
    _agent_state()
    engine = _engine()
    engine.submit(_intent(qty=60, key="part-1"), now=NOW)
    execution.claim_tickets("agent", now=NOW, engine=engine)
    execution.record_report("part-1", {"status": "partially_filled", "filled_qty": 20, "avg_price": 100.0, "broker_order_id": "SIM-1"})
    assert _status("part-1") == "partially_filled"
    assert execution._pending_legs()["SPY"]["buy"] == pytest.approx(40)


def test_rejected_flatten_retries_on_the_next_slot_with_a_new_key(auto) -> None:
    at = datetime(2026, 11, 17, 15, 41, tzinfo=NY)
    _bar("SPY", 100.0, at)
    _agent_state(positions={"SPY": {"qty": 30, "avg_price": 100.0}}, at=at)
    engine = _engine()
    first = engine.flatten_eod(now=at)
    assert first["results"][0]["submit"] == "approved_pending_dispatch"
    key0 = "eod-2026-11-17-SPY-s0"
    assert _status(key0) == "approved_pending_dispatch"
    execution.claim_tickets("agent", now=at, engine=engine)
    execution.record_report(key0, {"status": "rejected", "error": "simulated reject"})

    _agent_state(positions={"SPY": {"qty": 30, "avg_price": 100.0}}, at=at + timedelta(minutes=5))
    again = engine.flatten_eod(now=at + timedelta(minutes=5))
    assert again["results"][0]["submit"] == "approved_pending_dispatch"
    assert _status("eod-2026-11-17-SPY-s1") == "approved_pending_dispatch"


def test_flatten_defers_a_symbol_with_an_in_flight_ticket_and_withdraws_queued_entries(auto) -> None:
    at = datetime(2026, 11, 17, 15, 30, tzinfo=NY)
    for symbol in ("SPY", "QQQ"):
        _bar(symbol, 100.0, at)
    _agent_state(positions={"SPY": {"qty": 30, "avg_price": 100.0}}, at=at)
    engine = _engine()
    engine.submit(_intent("SPY", side="sell", qty=10, key="inflight-exit"), now=at)
    execution.claim_tickets("agent", now=at, engine=engine)
    engine.submit(_intent("QQQ", side="buy", qty=10, key="queued-entry"), now=at)

    in_window = datetime(2026, 11, 17, 15, 42, tzinfo=NY)
    _agent_state(positions={"SPY": {"qty": 30, "avg_price": 100.0}}, at=in_window)
    result = engine.flatten_eod(now=in_window)
    assert result["withdrawn"] == ["queued-entry"]
    assert result["results"] == [{"symbol": "SPY", "status": "deferred", "reason": "open ticket in flight"}]


def test_flatten_with_stale_broker_state_creates_nothing(auto) -> None:
    at = datetime(2026, 11, 17, 15, 42, tzinfo=NY)
    _bar("SPY", 100.0, at)
    _agent_state(positions={"SPY": {"qty": 30, "avg_price": 100.0}}, at=at)
    _age_state(at, 600)
    out = _engine().flatten_eod(now=at)
    assert out["status"] == "stale_state"
    with session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM paper_orders").fetchone()[0] == 0


def test_short_entry_without_reported_capacity_is_denied(auto) -> None:
    _bar("SPY", 100.0)
    _agent_state(short_capacity={})
    out = _engine().submit(_intent(side="sell", qty=10, key="short-nocap"), now=NOW)
    assert out["status"] == "blocked"
    assert _rules(out["evaluation"])["short_capacity"]["passed"] is False


def test_kill_switch_rollback_withdraws_entries_at_claim_but_releases_exits(auto) -> None:
    for symbol in ("SPY", "QQQ"):
        _bar(symbol, 100.0)
    _agent_state(positions={"QQQ": {"qty": 20, "avg_price": 100.0}})
    engine = _engine()
    engine.submit(_intent("SPY", side="buy", qty=10, key="ks-entry"), now=NOW)
    engine.submit(_intent("QQQ", side="sell", qty=20, key="ks-exit"), now=NOW)
    risk.set_kill_switch(True, "rollback drill")
    claim = execution.claim_tickets("agent", now=NOW, engine=engine)
    assert [row["idempotency"] for row in claim["claimed"]] == ["ks-exit"]
    assert [row["idempotency"] for row in claim["withdrawn"]] == ["ks-entry"]
    assert _status("ks-entry") == "withdrawn"


def test_report_is_refused_for_tickets_the_agent_never_claimed(auto) -> None:
    _bar("SPY", 100.0)
    _agent_state()
    engine = _engine()
    engine.submit(_intent(qty=10, key="unclaimed"), now=NOW)
    with pytest.raises(ValueError):
        execution.record_report("unclaimed", {"status": "filled", "filled_qty": 10, "avg_price": 100.0})


# --------------------------------------------------------------------------- independent flatten watchdog


def test_flatten_watch_is_idle_outside_the_window_and_when_delivery_is_off(auto, monkeypatch) -> None:
    from app import flatten_watch

    assert flatten_watch.check(datetime(2026, 11, 17, 14, 0, tzinfo=NY))["status"] == "idle"
    monkeypatch.setattr(flatten_watch, "settings", replace(execution.settings, allow_order_submission=False))
    assert flatten_watch.check(datetime(2026, 11, 17, 15, 45, tzinfo=NY))["status"] == "idle"


def test_flatten_watch_queues_exits_then_escalates_if_still_open(auto, monkeypatch) -> None:
    from app import flatten_watch

    monkeypatch.setattr(flatten_watch, "settings", execution.settings)
    early = datetime(2026, 11, 17, 15, 41, tzinfo=NY)
    _bar("SPY", 100.0, early)
    _agent_state(positions={"SPY": {"qty": 30, "avg_price": 100.0}}, at=early)
    first = flatten_watch.check(early, engine=_engine())
    assert first["status"] == "ok" and first["critical"] is False
    assert _status("eod-2026-11-17-SPY-s0") == "approved_pending_dispatch"

    late = datetime(2026, 11, 17, 15, 52, tzinfo=NY)
    _agent_state(positions={"SPY": {"qty": 30, "avg_price": 100.0}}, at=late)
    escalated = flatten_watch.check(late, engine=_engine())
    assert escalated["critical"] is True and "positions still open" in escalated["reason"]


def test_flatten_watch_escalates_when_state_is_too_stale_to_confirm_flat(auto, monkeypatch) -> None:
    from app import flatten_watch

    monkeypatch.setattr(flatten_watch, "settings", execution.settings)
    at = datetime(2026, 11, 27, 12, 53, tzinfo=NY)  # early-close day: 7 minutes before the 13:00 close
    _agent_state(at=at)
    _age_state(at, 900)
    # A fill reported after that 15-minute-old snapshot: the snapshot can no longer vouch for being flat.
    with session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO system_state(key, value, updated_at) VALUES (?,?,?)",
            (execution.LAST_FILL_REPORT_KEY, (at - timedelta(minutes=5)).astimezone(timezone.utc).isoformat(), at.isoformat()),
        )
    out = flatten_watch.check(at, engine=_engine())
    assert out["critical"] is True and "cannot confirm flat" in out["reason"]


# --------------------------------------------------------------------------- broker permission vocabulary


@pytest.mark.parametrize(
    ("permissions", "market", "expected"),
    [
        ("trade", 100, True),
        ("US_STOCK", 100, True),            # what the moomoo MCP sim account actually reports
        (["US_STOCK", "HK_STOCK"], 100, True),
        ("HK_STOCK", 100, False),           # authorized for another market only
        ("US_STOCK", 1, False),             # US authorization does not cover a non-US market
        ("quote", 100, False),
        ("", 100, False),
        (None, 100, False),
    ],
)
def test_trading_permission_accepts_the_broker_market_authorization(permissions, market, expected) -> None:
    assert execution._has_trading_permission(permissions, market) is expected


def test_preflight_passes_with_the_real_us_stock_permission(auto) -> None:
    execution.record_agent_state(
        account={"ok": True, "account_id": execution.settings.account_id, "market": 100, "account_type": 2, "title": execution.COMPETITION_TITLE, "permissions": "US_STOCK"},
        cash={"ok": True, "cash": 99_997.174, "total_asset": 99_997.174},
        positions={},
    )
    preflight = _engine().preflight()
    assert preflight["passed"], [row for row in preflight["checks"] if not row["passed"]]


# --------------------------------------------------------------------------- snapshot older than a reported fill


def test_snapshot_taken_before_a_reported_fill_is_unusable_until_the_next_post(auto) -> None:
    """2026-11-17 15:45 ET: the flatten watchdog used the 15:42 snapshot (still short) after the covers had filled
    and queued a second set of buy-to-cover tickets. A snapshot older than the latest reported fill must not be used."""
    at = datetime(2026, 11, 17, 15, 41, tzinfo=NY)
    _bar("SPY", 100.0, at)
    _agent_state(positions={"SPY": {"qty": -30, "avg_price": 100.0}}, at=at)
    engine = _engine()
    first = engine.flatten_eod(now=at)
    key0 = "eod-2026-11-17-SPY-s0"
    assert first["results"][0]["submit"] == "approved_pending_dispatch"
    execution.claim_tickets("agent", now=at, engine=engine)
    execution.record_report(key0, {"status": "filled", "filled_qty": 30, "avg_price": 100.0, "broker_order_id": "SIM-C"})

    # Watchdog three minutes later, before the agent posts again: the snapshot still says short 30.
    later = at + timedelta(minutes=4)
    assert engine.broker.state_age_seconds(later) is None
    again = engine.flatten_eod(now=later)
    assert again["status"] == "stale_state"
    with session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM paper_orders WHERE idempotency LIKE 'eod-2026-11-17-SPY-s1%'").fetchone()[0] == 0

    # The agent's next post (flat) restores normal operation and nothing is queued.
    _agent_state(positions={}, at=datetime.now(NY) + timedelta(seconds=1))
    _stamp_state(later)
    with session() as conn:
        conn.execute("UPDATE system_state SET value=? WHERE key=?", ((at + timedelta(minutes=1)).astimezone(timezone.utc).isoformat(), execution.LAST_FILL_REPORT_KEY))
    assert engine.broker.state_age_seconds(later) is not None
    assert engine.flatten_eod(now=later)["results"] == []


def test_flatten_watch_accepts_an_old_flat_snapshot_when_nothing_changed_since(auto, monkeypatch) -> None:
    """2026-11-17 16:00 ET false alarm: the last agent run (15:52) showed flat, no run follows the close, and the
    watchdog escalated "cannot confirm flat". Flat with no ticket or fill since is confirmed flat."""
    from app import flatten_watch

    monkeypatch.setattr(flatten_watch, "settings", execution.settings)
    snap = datetime(2026, 11, 17, 15, 52, tzinfo=NY)
    _agent_state(positions={}, at=snap)
    after_close = datetime(2026, 11, 17, 16, 5, tzinfo=NY)
    out = flatten_watch.check(after_close, engine=_engine())
    assert out["critical"] is False and out["reason"].startswith("flat:")


def test_flatten_watch_still_escalates_an_old_snapshot_with_positions_or_activity(auto, monkeypatch) -> None:
    from app import flatten_watch

    monkeypatch.setattr(flatten_watch, "settings", execution.settings)
    snap = datetime(2026, 11, 17, 15, 52, tzinfo=NY)
    after_close = datetime(2026, 11, 17, 16, 5, tzinfo=NY)
    _agent_state(positions={"SPY": {"qty": -12, "avg_price": 100.0}}, at=snap)
    assert flatten_watch.check(after_close, engine=_engine())["critical"] is True  # still short

    before_window = datetime(2026, 11, 17, 15, 30, tzinfo=NY)
    _agent_state(positions={}, at=before_window)
    _bar("QQQ", 100.0, before_window)
    out = _engine().submit(_intent("QQQ", qty=5, key="late-open"), now=before_window)
    assert out["status"] == "approved_pending_dispatch"  # an open ticket: positions may have changed
    _agent_state(positions={}, at=snap)
    assert flatten_watch.check(after_close, engine=_engine())["critical"] is True


def test_proposal_capital_never_exceeds_the_gross_budget(auto, monkeypatch) -> None:
    """With a wider universe, symbol budget x N must still be clipped to the gross budget (no leverage)."""
    raw = execution.settings.raw
    monkeypatch.setitem(raw, "execution", {**raw["execution"], "limits": {"symbol_budget": 0.30, "gross_budget": 1.0}})
    _agent_state()
    engine = _engine()
    assert execution._proposal_capital(engine, NOW) == pytest.approx(100_000 * 0.30 * 3 * execution.PROPOSAL_BUDGET_FILL)
    monkeypatch.setitem(raw, "execution", {**raw["execution"], "limits": {"symbol_budget": 0.34, "gross_budget": 1.0}})
    assert execution._proposal_capital(engine, NOW) == pytest.approx(100_000 * 1.0 * execution.PROPOSAL_BUDGET_FILL)  # 102% clipped
    monkeypatch.setattr(execution, "settings", replace(execution.settings, universe=("SPY", "QQQ", "IWM", "TLT", "GLD")))
    assert execution._proposal_capital(engine, NOW) == pytest.approx(100_000 * 1.0 * execution.PROPOSAL_BUDGET_FILL)


def test_execution_costs_compare_fills_with_the_decision_price(auto) -> None:
    _bar("SPY", 100.0)
    _bar("QQQ", 100.0)
    _agent_state(positions={"QQQ": {"qty": 40, "avg_price": 100.0}})
    engine = _engine()
    engine.submit(_intent("SPY", "buy", qty=10, price=100.0, key="cost-buy"), now=NOW)
    engine.submit(_intent("QQQ", "sell", qty=40, price=100.0, key="cost-sell"), now=NOW)
    execution.claim_tickets("agent", now=NOW, engine=engine)
    execution.record_report("cost-buy", {"status": "filled", "filled_qty": 10, "avg_price": 100.05, "broker_order_id": "B1"})
    execution.record_report("cost-sell", {"status": "filled", "filled_qty": 40, "avg_price": 99.90, "broker_order_id": "S1"})
    costs = execution.execution_costs()
    by_key = {row["idempotency"]: row["cost_bp"] for row in costs["fills"]}
    assert by_key == {"cost-buy": pytest.approx(5.0), "cost-sell": pytest.approx(10.0)}  # both paid vs the decision price
    assert costs["n"] == 2 and costs["mean_bp"] == pytest.approx(7.5)
    assert costs["by_strategy"]["A"]["n"] == 2


def test_a_short_left_over_from_yesterday_is_closed_at_the_first_cycle(auto) -> None:
    """A position that should have been flat at the last close (2026-11-19: a blocked QQQ cover) gets a capped
    market exit at the next session's first cycle, through the normal checks."""
    _bar("QQQ", 645.7)
    _agent_state(positions={"QQQ": {"qty": -39, "avg_price": 649.84}})
    proposals = execution.carryover_exits(_engine(), NOW)["proposals"]
    assert [(p["symbol"], p["side"], p["qty"], p["order_type"]) for p in proposals] == [("QQQ", "buy", 39, "market")]
    result = execution.run_cycle(now=NOW, engine=_engine())
    carry = [t for t in result["tickets"] if t["idempotency"].startswith("carry-2026-11-17-QQQ-")]
    assert carry and carry[0]["status"] == "approved_pending_dispatch", result


def test_carryover_leaves_overnight_longs_and_todays_trades_alone(auto) -> None:
    from app import sleeves

    overnight = sorted(sleeves.overnight_symbols())
    held = {"QQQ": {"qty": -39, "avg_price": 649.84}}
    if overnight:
        held[overnight[0]] = {"qty": 10, "avg_price": 50.0}
        _bar(overnight[0], 50.0)
    _bar("QQQ", 645.7)
    _agent_state(positions=held)
    with session() as conn:          # QQQ short opened today: Strategy A owns it until the close flatten
        conn.execute("INSERT INTO paper_orders(idempotency, strategy, symbol, side, qty, order_type, status, request_json, "
                     "created_at, updated_at, filled_qty, avg_fill_price) VALUES ('A-enter_short-QQQ-1','A','QQQ','sell',39,"
                     "'market','filled','{}',?,?,39,649.84)", (NOW.isoformat(), NOW.isoformat()))
    assert execution.carryover_exits(_engine(), NOW)["proposals"] == []


def test_carryover_never_runs_in_the_flatten_window_or_outside_the_session(auto) -> None:
    _bar("QQQ", 645.7)
    _agent_state(positions={"QQQ": {"qty": -39, "avg_price": 649.84}})
    assert execution.carryover_exits(_engine(), datetime(2026, 11, 17, 15, 45, tzinfo=NY))["status"] == "inactive"
    assert execution.carryover_exits(_engine(), datetime(2026, 11, 17, 8, 0, tzinfo=NY))["status"] == "inactive"


def test_flatten_retry_after_1545_passes_freshness_with_a_live_quote(auto) -> None:
    """2026-11-19: at 15:45 ET the newest completed bar (15:30) is over 900s old, so retries failed data_freshness.
    A fresh last-trade quote from the watchdog is newer data, not a looser limit."""
    at = datetime(2026, 11, 17, 15, 50, tzinfo=NY)
    _bar("SPY", 100.0, datetime(2026, 11, 17, 15, 35, tzinfo=NY))          # bar labelled 15:30
    _agent_state(positions={"SPY": {"qty": -30, "avg_price": 100.0}}, at=at)
    stale = _engine().evaluate(_intent(side="buy", qty=30, key="cover-stale"), now=at)
    assert _rules(stale)["data_freshness"]["passed"] is False
    execution.store_live_quote("SPY", int(at.timestamp()) - 20, 100.2)
    fresh = _engine().evaluate(_intent(side="buy", qty=30, price=100.2, key="cover-fresh"), now=at)
    assert _rules(fresh)["data_freshness"]["passed"] is True, fresh["violations"]
    assert risk.LIMITS["max_data_age_seconds_intraday"] == 900                  # the limit itself is unchanged


def test_reference_quote_ignores_older_and_future_live_quotes(auto) -> None:
    at = datetime(2026, 11, 17, 15, 50, tzinfo=NY)
    _bar("SPY", 100.0, datetime(2026, 11, 17, 15, 35, tzinfo=NY))
    bar_ts = int(datetime(2026, 11, 17, 15, 30, tzinfo=NY).timestamp())
    execution.store_live_quote("SPY", bar_ts - 600, 99.0)                       # older than the bar
    assert execution.reference_quote("SPY", at) == (bar_ts, 100.0)
    execution.store_live_quote("SPY", int(at.timestamp()) + 600, 99.0)          # stamped in the future
    assert execution.reference_quote("SPY", at) == (bar_ts, 100.0)


def test_watchdog_stores_live_quotes_only_for_positions_it_will_close(auto, monkeypatch) -> None:
    from app import flatten_watch, moomoo, sleeves

    at = datetime(2026, 11, 17, 15, 45, tzinfo=NY)
    overnight = sorted(sleeves.overnight_symbols(at))
    held = {"QQQ": {"qty": -39, "avg_price": 649.84}}
    if overnight:
        held[overnight[0]] = {"qty": 10, "avg_price": 50.0}
    _agent_state(positions=held, at=at)
    asked = []

    def fake_quote(symbols):
        asked.append(list(symbols))
        payload = [{"code": "US.QQQ", "last_price": 645.04, "data_time": int(at.timestamp()) * 1000 - 5000,
                    "sec_status": "NORMAL", "suspension": False}]
        return moomoo.CliResult(args=[], ok=True, payload=payload, stderr="", duration_ms=1)

    monkeypatch.setattr(moomoo, "quote", fake_quote)
    out = flatten_watch.refresh_live_quotes(_engine(), at)
    assert asked == [["QQQ"]] and out["status"] == "ok"
    assert execution.reference_quote("QQQ", at) == (int(at.timestamp()) - 5, 645.04)
