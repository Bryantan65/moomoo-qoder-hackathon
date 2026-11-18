"""Stocks-in-Play sleeve: scout nominates, VPS price + volume confirm, long-only, first-bar stop, intraday."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import ai_agents, config, execution, flatten_watch, sleeves
from app.db import init_db, session

from test_ai_agents import _sip
from test_auto_execution import _agent_state, _engine

NY = ZoneInfo("America/New_York")
SCOUT_AT = datetime(2026, 11, 18, 9, 20, tzinfo=NY)
DECIDE = datetime(2026, 11, 18, 10, 3, tzinfo=NY)
SLEEVES = {"A": {"weight": 0.25}, "DIP": {"kind": "dip", "weight": 0.33, "symbols": ["SPY"]},
           "TREND": {"kind": "trend", "weight": 0.32, "symbols": ["TLT"]},
           "SIP": {"kind": "sip", "weight": 0.10, "max_names": 2, "min_rvol": 1.5, "min_confidence": 0.6}}
TABLES = ("paper_orders", "execution_fills", "execution_positions", "reconciliation_runs", "decisions", "risk_events", "system_state")


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    init_db()
    with session() as conn:
        ai_agents._ensure(conn)
        for table in TABLES + ("stocks_in_play_runs", "allocator_decisions"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM bars")
    raw = dict(execution.settings.raw)
    raw.update({"sleeves": SLEEVES, "strategy_a": {"symbols": ["QQQ"]}, "allocator": {"enabled": False}})
    raw["execution"] = {**(raw.get("execution") or {}), "limits": {"symbol_budget": 0.34, "gross_budget": 1.0}}
    new = replace(execution.settings, raw=raw, universe=("SPY", "QQQ", "IWM", "TLT"), allow_order_submission=True,
                  automation_enabled=True, execution_mode="paper", require_human_approval=False)
    for module in (execution, sleeves, config, ai_agents, flatten_watch):
        monkeypatch.setattr(module, "settings", new)
    yield


def _bar(symbol, label, o, h, l, c, v):
    with session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, ingested_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (symbol, "30m", int(label.timestamp()), o, h, l, c, v, 0, "test", label.isoformat()))


def _history(symbol, first_volume=100_000.0, sessions=22):
    day, made = DECIDE - timedelta(days=1), 0
    while made < sessions:
        if day.weekday() < 5:
            _bar(symbol, day.replace(hour=10, minute=0), 100, 101, 99, 100, first_volume)
            _bar(symbol, day.replace(hour=16, minute=0), 100, 101, 99, 100, 50_000)
            made += 1
        day -= timedelta(days=1)


def _scout(ticker="NVDA", **cand):
    payload = _sip()
    payload["candidates"][0]["ticker"] = ticker
    payload["candidates"][0].update(cand)
    code, body = ai_agents.submit_stocks_in_play(payload, now=SCOUT_AT)
    assert code == 201, body


def _first(symbol, o=100.0, c=102.0, low=99.5, v=300_000.0):
    _bar(symbol, DECIDE.replace(hour=10, minute=0), o, max(o, c) + 0.5, low, c, v)


def test_nominated_stock_with_heavy_volume_and_up_bar_is_bought() -> None:
    _scout()
    _history("NVDA")
    _first("NVDA")
    _agent_state(at=DECIDE)
    result = execution.sip_proposals(_engine(), DECIDE)
    (entry,) = result["proposals"]
    assert entry["symbol"] == "NVDA" and entry["side"] == "buy" and entry["strategy"] == "SIP"
    slot = 100_000 * 1.0 * 0.10 * execution.PROPOSAL_BUDGET_FILL / 2
    assert entry["qty"] == pytest.approx(slot // 102.0)
    assert entry["reference"]["rvol"] == pytest.approx(3.0)
    assert entry["reference"]["stop"] == pytest.approx(99.5)
    assert entry["idempotency"] == "SIP-enter-NVDA-2026-11-18"


@pytest.mark.parametrize("case", ["down_bar", "low_volume", "late", "short_bias", "low_confidence", "static_symbol", "no_scout"])
def test_entry_needs_every_confirmation(case) -> None:
    ticker = "QQQ" if case == "static_symbol" else "NVDA"
    if case == "short_bias":
        _scout(direction_bias="short")
    elif case == "low_confidence":
        _scout(confidence=0.4)
    elif case != "no_scout":
        _scout(ticker)
    _history(ticker)
    _first(ticker, c=99.0 if case == "down_bar" else 102.0, v=120_000.0 if case == "low_volume" else 300_000.0)
    now = DECIDE
    if case == "late":
        _bar(ticker, DECIDE.replace(hour=10, minute=30), 102, 103, 101, 102.5, 90_000)
        now = DECIDE.replace(minute=33)
    _agent_state(at=now)
    assert execution.sip_proposals(_engine(), now)["proposals"] == []


def _filled_sip_buy(symbol, qty, price):
    with session() as conn:
        conn.execute(
            "INSERT INTO paper_orders(idempotency, strategy, symbol, side, qty, order_type, status, request_json, response_json, "
            "created_at, updated_at, account_id, filled_qty, avg_fill_price) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"SIP-enter-{symbol}-2026-11-18", "SIP", symbol, "buy", qty, "market", "filled", "{}", "{}",
             DECIDE.astimezone().isoformat(), DECIDE.isoformat(), execution.settings.account_id, qty, price))
        conn.execute("INSERT INTO execution_positions(account_id, symbol, qty, avg_price, source, updated_at) VALUES (?,?,?,?,?,?)",
                     (execution.settings.account_id, symbol, qty, price, "broker", DECIDE.isoformat()))


def test_stop_exits_when_a_bar_closes_below_the_first_bar_low() -> None:
    _history("NVDA")
    _first("NVDA", low=99.5)
    _filled_sip_buy("NVDA", 46, 102.0)
    later = DECIDE.replace(hour=11, minute=3)
    _bar("NVDA", DECIDE.replace(hour=10, minute=30), 102, 102, 100, 100.5, 90_000)   # above the stop: hold
    _agent_state(positions={"NVDA": {"qty": 46, "avg_price": 102.0}}, at=DECIDE.replace(minute=33))
    assert execution.sip_proposals(_engine(), DECIDE.replace(minute=33))["proposals"] == []
    _bar("NVDA", DECIDE.replace(hour=11, minute=0), 100.5, 100.6, 98.0, 99.2, 90_000)  # closes below 99.5
    _agent_state(positions={"NVDA": {"qty": 46, "avg_price": 102.0}}, at=later)
    (stop,) = execution.sip_proposals(_engine(), later)["proposals"]
    assert stop["side"] == "sell" and stop["qty"] == 46 and stop["idempotency"] == "SIP-stop-NVDA-2026-11-18"


def test_sip_positions_are_flattened_at_the_close() -> None:
    flatten_at = datetime(2026, 11, 18, 15, 45, tzinfo=NY)
    _bar("NVDA", flatten_at.replace(minute=30), 100, 100, 100, 100, 1)
    _agent_state(positions={"NVDA": {"qty": 46, "avg_price": 102.0}}, at=flatten_at)
    by_symbol = {r["symbol"]: r for r in _engine().flatten_eod(now=flatten_at)["results"]}
    assert "close_qty" in by_symbol["NVDA"]  # not held overnight


def test_allocator_leaves_room_for_the_sip_weight() -> None:
    assert ai_agents.allocatable() == pytest.approx(0.90)
    d = ai_agents.default_weights()
    assert d == {"A": 0.25, "DIP": 0.33, "TREND": 0.32}
    weights, _, reason = ai_agents.clamp({"A": 0.30, "DIP": 0.33, "TREND": 0.32}, d)  # 0.95 > 0.90
    assert reason == "sum_exceeds_one" and weights == d
