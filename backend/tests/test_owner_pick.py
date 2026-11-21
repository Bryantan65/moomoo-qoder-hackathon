"""Owner discretionary pick (ANT IPO): capped limit entry, one shot, stop on a 30m close, overnight hold, flatten."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from app import config, execution, flatten_watch, sleeves
from app.db import session

from test_auto_execution import _agent_state, _engine  # noqa: F401
from test_sleeves import NY, SLEEVES, TABLES, _bar30, _settings, clean  # noqa: F401

PICK = {"ANT": {"notional": 10000, "max_price": 105, "stop_close_below": 83, "from": "2026-11-19", "until": "2026-11-25"}}
DAY = datetime(2026, 11, 19, 14, 3, tzinfo=NY)          # IPO day, after the first completed bars


def _owner(monkeypatch, picks=PICK, flatten=("2026-11-25",)):
    s = _settings(monkeypatch, sleeve_block=SLEEVES, universe=("SPY", "QQQ", "IWM", "XLK", "TLT", "GLD"))
    raw = {**s.raw, "owner_picks": picks, "overnight_flatten": {"dates": list(flatten)}}
    new = replace(s, raw=raw)
    for module in (execution, sleeves, config, flatten_watch):
        monkeypatch.setattr(module, "settings", new)


def _rows(now=DAY):
    return {(p["symbol"], p["action"]): p for p in execution.owner_proposals(_engine(), now)["proposals"]}


def test_entry_is_a_capped_limit_order_sized_to_notional(monkeypatch):
    _owner(monkeypatch)
    _bar30("ANT", DAY.replace(hour=14, minute=0), 98.0)
    _agent_state(at=DAY)
    entry = _rows()[("ANT", "enter_long")]
    assert entry["order_type"] == "limit" and entry["limit_price"] == pytest.approx(98.49)
    assert entry["qty"] == 10000 // 98.49 and entry["strategy"] == "OWNER"


def test_limit_never_exceeds_the_max_price_and_no_chasing(monkeypatch):
    _owner(monkeypatch)
    _bar30("ANT", DAY.replace(hour=14, minute=0), 104.5)
    _agent_state(at=DAY)
    assert _rows()[("ANT", "enter_long")]["limit_price"] == 105.0
    _bar30("ANT", DAY.replace(hour=14, minute=30), 112.0)
    later = DAY.replace(hour=14, minute=33)
    _agent_state(at=later)
    result = execution.owner_proposals(_engine(), later)
    assert result["proposals"] == [] and "not chasing" in result["notes"]["ANT"]


def test_no_entry_before_the_stock_has_a_completed_bar(monkeypatch):
    _owner(monkeypatch)
    _agent_state(at=DAY)
    result = execution.owner_proposals(_engine(), DAY)
    assert result["proposals"] == [] and "no completed 30m bar with volume" in result["notes"]["ANT"]


def test_zero_volume_placeholder_bars_never_price_an_entry(monkeypatch):
    """Pre-open IPO: moomoo emits $83 bars with no volume. No ticket until a bar actually trades."""
    _owner(monkeypatch)
    _bar30("ANT", DAY.replace(hour=14, minute=0), 83.0)
    with session() as conn:
        conn.execute("UPDATE bars SET volume=0 WHERE symbol='ANT'")
    _agent_state(at=DAY)
    result = execution.owner_proposals(_engine(), DAY)
    assert result["proposals"] == [] and "with volume" in result["notes"]["ANT"]
    _bar30("ANT", DAY.replace(hour=14, minute=0), 97.0)          # first real traded bar replaces the placeholder
    assert _rows()[("ANT", "enter_long")]["limit_price"] == pytest.approx(97.485, abs=0.006)


def test_stop_exits_on_a_close_below_83_and_never_reenters(monkeypatch):
    _owner(monkeypatch)
    _bar30("ANT", DAY.replace(hour=14, minute=0), 82.5)
    _agent_state(positions={"ANT": {"qty": 100, "avg_price": 100.0}}, at=DAY)
    with session() as conn:
        conn.execute("INSERT INTO execution_positions(account_id, symbol, qty, avg_price, source, updated_at) VALUES (?,?,?,?,?,?)",
                     (execution.settings.account_id, "ANT", 100, 100.0, "broker", DAY.isoformat()))
        conn.execute("INSERT INTO paper_orders(idempotency, strategy, symbol, side, qty, order_type, status, request_json, "
                     "created_at, updated_at, filled_qty, avg_fill_price) VALUES ('OWNER-enter-ANT-1','OWNER','ANT','buy',100,"
                     "'limit','filled','{}',?,?,100,100.0)", (DAY.isoformat(), DAY.isoformat()))
    stop = _rows()[("ANT", "exit_long")]
    assert stop["qty"] == 100 and stop["order_type"] == "market"
    with session() as conn:
        conn.execute("DELETE FROM execution_positions WHERE symbol='ANT'")
    _bar30("ANT", DAY.replace(hour=14, minute=30), 95.0)
    later = DAY.replace(hour=14, minute=33)
    _agent_state(at=later)
    result = execution.owner_proposals(_engine(), later)
    assert result["proposals"] == [] and "one shot" in result["notes"]["ANT"]


def test_held_overnight_inside_the_window_and_flattened_on_the_flatten_day(monkeypatch):
    _owner(monkeypatch)
    assert "ANT" in sleeves.overnight_symbols(DAY)
    nov25 = datetime(2026, 11, 25, 15, 45, tzinfo=NY)
    assert "ANT" not in sleeves.overnight_symbols(nov25)
    _bar30("ANT", nov25.replace(minute=30), 100.0)
    _agent_state(positions={"ANT": {"qty": 100, "avg_price": 100.0}}, at=nov25)
    by_symbol = {r["symbol"]: r for r in _engine().flatten_eod(now=nov25)["results"]}
    assert "close_qty" in by_symbol["ANT"]
    after = datetime(2026, 11, 26, 12, 0, tzinfo=NY)
    assert sleeves.owner_picks(after) == {}


def test_no_entry_on_a_flatten_day_and_scout_cannot_pick_it(monkeypatch):
    _owner(monkeypatch)
    nov25 = datetime(2026, 11, 25, 11, 3, tzinfo=NY)
    _bar30("ANT", nov25.replace(hour=11, minute=0), 95.0)
    _agent_state(at=nov25)
    assert execution.owner_proposals(_engine(), nov25)["proposals"] == []
    assert "ANT" in sleeves.static_symbols()


def test_invalid_pick_configs_fail_closed(monkeypatch):
    _owner(monkeypatch, picks={"ANT": {"notional": 50000, "max_price": 105, "stop_close_below": 83, "from": "2026-11-19",
                                       "until": "2026-11-25"},
                               "BAD": {"notional": 1000, "max_price": 80, "stop_close_below": 83, "from": "2026-11-19",
                                       "until": "2026-11-25"}})
    assert sleeves.owner_picks(DAY) == {}


def test_deployed_ant_pick_matches_the_owner_terms():
    import json

    deployed = json.loads((config.ROOT / "config" / "trading.json").read_text())["owner_picks"]["ANT"]
    assert (deployed["notional"], deployed["max_price"], deployed["stop_close_below"]) == (7000, 105, 83)
    assert deployed["until"] == "2026-11-25"


def test_deployed_ant_worst_case_fits_inside_the_daily_loss_limit():
    """Buy at the max price, stopped at the stop level: the loss must leave room (25%) under the daily loss limit
    for slippage, so one discretionary trade can never trip the desk-wide halt on new entries by itself."""
    import json

    from app.risk import LIMITS

    ant = json.loads((config.ROOT / "config" / "trading.json").read_text())["owner_picks"]["ANT"]
    shares = ant["notional"] // ant["max_price"]
    worst = shares * (ant["max_price"] - ant["stop_close_below"])
    assert worst <= 0.75 * LIMITS["daily_loss_limit"] * 100_000


def test_cycle_turns_the_pick_into_a_checked_limit_ticket(monkeypatch):
    _owner(monkeypatch)
    _bar30("ANT", DAY.replace(hour=14, minute=0), 98.0)
    _agent_state(at=DAY)
    result = execution.run_cycle(now=DAY, engine=_engine())
    tickets = {t["idempotency"]: t["status"] for t in result["tickets"]}
    key = [k for k in tickets if k.startswith("OWNER-enter-ANT-")]
    assert key, result["detail"]
    assert tickets[key[0]] == "approved_pending_dispatch"          # passed every deterministic check
    with session() as conn:
        row = conn.execute("SELECT order_type, limit_price, request_json FROM paper_orders WHERE idempotency=?", (key[0],)).fetchone()
    assert row["order_type"] == "limit" and row["limit_price"] == pytest.approx(98.49)


# --- Owner exit order (owner 2026-11-21 "just sell"): sell_from ------------------------------------------------

SELL = {"ANT": {**PICK["ANT"], "sell_from": "2026-11-23"}}
MON = datetime(2026, 11, 23, 10, 3, tzinfo=NY)                  # first cycle after the first completed bar


def _hold_ant(at, qty=69, price=100.831):
    _agent_state(positions={"ANT": {"qty": qty, "avg_price": price}}, at=at)
    with session() as conn:
        conn.execute("INSERT INTO execution_positions(account_id, symbol, qty, avg_price, source, updated_at) VALUES (?,?,?,?,?,?)",
                     (execution.settings.account_id, "ANT", qty, price, "broker", at.isoformat()))
        conn.execute("INSERT INTO paper_orders(idempotency, strategy, symbol, side, qty, order_type, status, request_json, "
                     "created_at, updated_at, filled_qty, avg_fill_price) VALUES ('OWNER-enter-ANT-1','OWNER','ANT','buy',?,"
                     "'limit','filled','{}',?,?,?,?)", (qty, DAY.isoformat(), DAY.isoformat(), qty, price))


def test_sell_from_exits_at_market_on_the_first_bar_above_the_stop(monkeypatch):
    _owner(monkeypatch, picks=SELL)
    _bar30("ANT", MON.replace(minute=0), 90.0)                   # above the $83 stop: only the owner order sells
    _hold_ant(MON)
    sell = _rows(MON)[("ANT", "exit_long")]
    assert sell["qty"] == 69 and sell["order_type"] == "market" and sell["side"] == "sell"
    assert sell["idempotency"].startswith("OWNER-sell-ANT-") and "sell from 2026-11-23" in sell["reason"]


def test_sell_from_does_nothing_before_its_date(monkeypatch):
    _owner(monkeypatch, picks=SELL)
    fri = datetime(2026, 11, 20, 10, 3, tzinfo=NY)
    _bar30("ANT", fri.replace(minute=0), 90.0)
    _hold_ant(fri)
    assert execution.owner_proposals(_engine(), fri)["proposals"] == []
    assert "ANT" in sleeves.overnight_symbols(fri)


def test_sell_from_never_buys_back_once_flat(monkeypatch):
    _owner(monkeypatch, picks=SELL)
    _bar30("ANT", MON.replace(minute=0), 90.0)
    _agent_state(at=MON)
    result = execution.owner_proposals(_engine(), MON)
    assert result["proposals"] == [] and "owner exit order" in result["notes"]["ANT"]


def test_sell_from_outside_the_window_fails_closed(monkeypatch):
    _owner(monkeypatch, picks={"ANT": {**PICK["ANT"], "sell_from": "2026-12-01"}})
    assert sleeves.owner_picks(MON) == {}


def test_cycle_turns_the_owner_sell_into_a_checked_market_ticket(monkeypatch):
    _owner(monkeypatch, picks=SELL)
    _bar30("ANT", MON.replace(minute=0), 90.0)
    _hold_ant(MON)
    result = execution.run_cycle(now=MON, engine=_engine())
    tickets = {t["idempotency"]: t["status"] for t in result["tickets"]}
    key = [k for k in tickets if k.startswith("OWNER-sell-ANT-")]
    assert key, result["detail"]
    assert tickets[key[0]] == "approved_pending_dispatch"


def test_deployed_ant_sell_order_is_monday():
    import json

    deployed = json.loads((config.ROOT / "config" / "trading.json").read_text())["owner_picks"]["ANT"]
    assert deployed["sell_from"] == "2026-11-23"
