"""Overnight sleeves (DIP / TREND): shared rules, no lookahead, config validation, proposals, flatten exemptions."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from app import config, daily_strategies as ds, execution, flatten_watch, market_calendar, sleeves
from app.db import init_db, session

from test_auto_execution import _agent_state, _engine  # noqa: F401 - shared helpers

NY = ZoneInfo("America/New_York")
DECISION_NOW = datetime(2026, 11, 17, 15, 33, tzinfo=NY)  # Tuesday; 15:30 bar just closed
DIP_SYMS = ["SPY", "IWM", "XLK"]
TREND_SYMS = ["TLT", "GLD"]
UNIVERSE = ("SPY", "QQQ", "IWM", "XLK", "TLT", "GLD")
SLEEVES = {
    "A": {"weight": 0.30},
    "DIP": {"kind": "dip", "weight": 0.35, "symbols": DIP_SYMS},
    "TREND": {"kind": "trend", "weight": 0.35, "symbols": TREND_SYMS},
}
TABLES = ("paper_orders", "execution_fills", "execution_positions", "reconciliation_runs", "decisions", "risk_events", "system_state")


@pytest.fixture(autouse=True)
def clean():
    init_db()
    with session() as conn:
        for table in TABLES:
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM bars")
    yield
    with session() as conn:
        for table in TABLES:
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM bars")


def _settings(monkeypatch, sleeve_block=SLEEVES, universe=UNIVERSE, live=True):
    raw = dict(execution.settings.raw)
    raw["sleeves"] = sleeve_block
    raw["strategy_a"] = {"symbols": ["QQQ"]}
    raw["execution"] = {**(raw.get("execution") or {}), "limits": {"symbol_budget": 0.34, "gross_budget": 1.0}}
    new = replace(execution.settings, raw=raw, universe=universe,
                  allow_order_submission=live, automation_enabled=live, execution_mode="paper" if live else "dry_run",
                  require_human_approval=not live)
    for module in (execution, sleeves, config, flatten_watch):
        monkeypatch.setattr(module, "settings", new)
    return new


# ---------------------------------------------------------------- shared rules
def _reference_dip(closes: pd.Series) -> list[float]:
    """The research script's loop (scratch research.py d_rsi2), reproduced as the parity oracle."""
    c = closes.reset_index(drop=True)
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / 2, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 2, adjust=False).mean()
    rsi = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    sma200, sma5 = c.rolling(200).mean(), c.rolling(5).mean()
    held, out = 0.0, []
    for t in range(len(c)):
        if t >= ds.MIN_HISTORY - 1:
            if held and c[t] > sma5[t]:
                held = 0.0
            elif not held and rsi[t] < 10 and c[t] > sma200[t]:
                held = 1.0
        out.append(held)
    return out


def _walk(seed: int, n: int = 320, drift: float = 0.0004) -> pd.Series:
    rng = np.random.default_rng(seed)
    return pd.Series(100 * np.exp(np.cumsum(rng.normal(drift, 0.012, n))))


def test_dip_rules_match_the_research_backtest_exactly() -> None:
    for seed in (1, 2, 3):
        closes = _walk(seed)
        assert ds.replay(closes, "dip").tolist() == _reference_dip(closes)
    assert sum(ds.replay(_walk(2), "dip")) > 0  # the walk actually trades


def test_trend_rules_hold_only_above_sma200() -> None:
    closes = _walk(5, drift=0.0)
    held = ds.replay(closes, "trend")
    sma = closes.rolling(200).mean()
    for t in range(ds.MIN_HISTORY, len(closes)):
        assert held.iloc[t] == (1.0 if closes.iloc[t] > sma.iloc[t] else 0.0)


def test_not_enough_history_means_no_decision() -> None:
    assert ds.dip_action(_walk(1, n=100), held=False) is None
    assert ds.trend_action(_walk(1, n=100), held=True) is None


# ---------------------------------------------------------------- config
def test_sleeve_config_validates_and_fails_closed(monkeypatch) -> None:
    _settings(monkeypatch)
    active, problems = sleeves.configured()
    assert problems == [] and {s.key for s in active} == {"A", "DIP", "TREND"}
    assert sleeves.overnight_symbols() == set(DIP_SYMS + TREND_SYMS)
    assert sleeves.a_weight() == pytest.approx(0.30)

    overlap = {**SLEEVES, "TREND": {"kind": "trend", "weight": 0.35, "symbols": ["TLT", "SPY"]}}
    _settings(monkeypatch, overlap)
    assert any("owned by both" in p for p in sleeves.configured()[1])
    assert sleeves.overnight_symbols() == set()          # invalid -> nothing may stay open overnight
    assert sleeves.a_weight() is None                    # A falls back to its pre-sleeve sizing

    _settings(monkeypatch, {**SLEEVES, "DIP": {"kind": "dip", "weight": 0.6, "symbols": DIP_SYMS}})
    assert any("weights sum" in p for p in sleeves.configured()[1])
    _settings(monkeypatch, {**SLEEVES, "DIP": {"kind": "dip", "weight": 0.35, "symbols": ["NVDA"]}})
    assert any("outside the universe" in p for p in sleeves.configured()[1])
    _settings(monkeypatch, {**SLEEVES, "X": {"kind": "martingale", "weight": 0.0, "symbols": ["GLD"]}})
    assert any("unknown kind" in p for p in sleeves.configured()[1])


def test_deployed_config_is_a_valid_sleeve_setup(monkeypatch) -> None:
    deployed = json.loads((config.ROOT / "config" / "trading.json").read_text())
    new = replace(execution.settings, raw=deployed, universe=tuple(deployed["universe"]))
    for module in (execution, sleeves, config):
        monkeypatch.setattr(module, "settings", new)
    active, problems = sleeves.configured(deployed["execution"]["limits"]["gross_budget"])
    assert problems == []
    assert {s.key for s in active} == {"A", "DIP", "TREND", "SIP"}
    assert "QQQ" not in sleeves.overnight_symbols()      # A owns QQQ and stays intraday
    assert all(not s.overnight or s.kind in {"dip", "trend"} for s in active)


# ---------------------------------------------------------------- data + proposals
def _daily(symbol: str, closes: list[float], last_session: datetime) -> None:
    days = []
    cursor = last_session.date()
    while len(days) < len(closes):
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    days.reverse()
    with session() as conn:
        for day, close in zip(days, closes):
            ts = int(datetime(day.year, day.month, day.day, 16, 0, tzinfo=NY).timestamp())
            conn.execute(
                "INSERT OR REPLACE INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, ingested_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (symbol, "1d", ts, close, close, close, close, 1e6, 0, "test", day.isoformat()))


def _bar30(symbol: str, label: datetime, close: float) -> None:
    with session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, ingested_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (symbol, "30m", int(label.timestamp()), close, close, close, close, 1e5, 0, "test", label.isoformat()))


def _oversold_history() -> list[float]:
    """Long uptrend (above SMA200) ending in three sharp down days -> RSI(2) far below 10."""
    up = [100 * (1.002 ** i) for i in range(260)]
    return up + [up[-1] * 0.98, up[-1] * 0.96]


def _setup_symbol(symbol: str, prior: list[float], decision_close: float, now: datetime = DECISION_NOW) -> None:
    yesterday = now - timedelta(days=1)
    _daily(symbol, prior, yesterday)
    _bar30(symbol, now.replace(hour=15, minute=30), decision_close)


def test_daily_closes_use_prior_sessions_plus_the_decision_bar_never_todays_daily_bar(monkeypatch) -> None:
    _settings(monkeypatch)
    prior = _oversold_history()
    _setup_symbol("SPY", prior, decision_close=prior[-1] * 0.99)
    # An in-progress daily bar for today (labelled at today's close) must be ignored.
    _daily("SPY", [999.0], DECISION_NOW)
    closes = execution.daily_closes("SPY", DECISION_NOW)
    assert closes is not None
    assert closes.iloc[-1] == pytest.approx(prior[-1] * 0.99)
    assert 999.0 not in closes.tolist()
    assert len(closes) == len(prior) + 1


def test_no_decision_unless_the_newest_bar_is_todays_decision_bar(monkeypatch) -> None:
    _settings(monkeypatch)
    prior = _oversold_history()
    _setup_symbol("SPY", prior, decision_close=prior[-1] * 0.99)
    assert execution.daily_closes("SPY", DECISION_NOW.replace(hour=15, minute=3)) is None  # 15:00 run: too early
    _bar30("SPY", DECISION_NOW.replace(hour=16, minute=0), prior[-1])
    assert execution.daily_closes("SPY", DECISION_NOW.replace(hour=16, minute=3)) is None  # after the close


def test_dip_sleeve_proposes_an_entry_sized_per_slot_and_a_later_exit(monkeypatch) -> None:
    _settings(monkeypatch)
    _agent_state(at=DECISION_NOW)
    prior = _oversold_history()
    price = prior[-1] * 0.99
    _setup_symbol("SPY", prior, decision_close=price)
    result = execution.daily_sleeve_proposals(_engine(), DECISION_NOW)
    rows = {(p["strategy"], p["symbol"], p["action"]): p for p in result["proposals"]}
    entry = rows[("DIP", "SPY", "enter_long")]
    slot = 100_000 * 1.0 * 0.35 * execution.PROPOSAL_BUDGET_FILL / len(DIP_SYMS)
    assert entry["qty"] == pytest.approx(np.floor(slot / price))
    assert entry["side"] == "buy" and entry["order_type"] == "market"
    assert entry["idempotency"] == "DIP-enter-SPY-2026-11-17"
    assert entry["reference"]["rsi2"] < 10

    # Next session: holding, price bounces above SMA(5) -> exit the whole position.
    nxt = DECISION_NOW + timedelta(days=1)
    with session() as conn:
        conn.execute("INSERT INTO execution_positions(account_id, symbol, qty, avg_price, source, updated_at) VALUES (?,?,?,?,?,?)",
                     (execution.settings.account_id, "SPY", entry["qty"], price, "broker", nxt.isoformat()))
    _setup_symbol("SPY", prior + [price], decision_close=prior[-3] * 1.02, now=nxt)  # back above the 5-day mean
    _agent_state(at=nxt)
    rows = {(p["symbol"], p["action"]): p for p in execution.daily_sleeve_proposals(_engine(), nxt)["proposals"]}
    assert rows[("SPY", "exit_long")]["qty"] == pytest.approx(entry["qty"])
    assert rows[("SPY", "exit_long")]["side"] == "sell"


def test_trend_sleeve_enters_above_sma200(monkeypatch) -> None:
    _settings(monkeypatch)
    _agent_state(at=DECISION_NOW)
    prior = [100 * (1.001 ** i) for i in range(260)]
    _setup_symbol("TLT", prior, decision_close=prior[-1])
    rows = {(p["strategy"], p["symbol"], p["action"]) for p in execution.daily_sleeve_proposals(_engine(), DECISION_NOW)["proposals"]}
    assert ("TREND", "TLT", "enter_long") in rows


def test_invalid_sleeves_propose_nothing(monkeypatch) -> None:
    _settings(monkeypatch, {**SLEEVES, "TREND": {"kind": "trend", "weight": 0.35, "symbols": ["SPY"]}})
    _agent_state(at=DECISION_NOW)
    _setup_symbol("SPY", _oversold_history(), decision_close=_oversold_history()[-1] * 0.99)
    result = execution.daily_sleeve_proposals(_engine(), DECISION_NOW)
    assert result["status"] == "invalid_config" and result["proposals"] == []


def test_a_capital_respects_its_sleeve_weight(monkeypatch) -> None:
    _settings(monkeypatch)
    _agent_state(at=DECISION_NOW)
    capital = execution._proposal_capital(_engine(), DECISION_NOW)
    assert capital == pytest.approx(100_000 * min(0.34, 0.30) * execution.PROPOSAL_BUDGET_FILL)


# ---------------------------------------------------------------- close handling
FLATTEN_NOW = datetime(2026, 11, 17, 15, 45, tzinfo=NY)


def test_flatten_keeps_overnight_longs_but_closes_everything_else(monkeypatch) -> None:
    _settings(monkeypatch)
    for symbol in ("SPY", "QQQ", "TLT", "GLD"):
        _bar30(symbol, FLATTEN_NOW.replace(minute=30), 100.0)
    _agent_state(positions={"SPY": {"qty": 30, "avg_price": 100.0},     # DIP long  -> held
                            "TLT": {"qty": 20, "avg_price": 100.0},     # TREND long -> held
                            "QQQ": {"qty": 10, "avg_price": 100.0},     # A (intraday) -> flattened
                            "GLD": {"qty": -5, "avg_price": 100.0}},    # short in a long-only sleeve -> flattened
                 at=FLATTEN_NOW)
    result = _engine().flatten_eod(now=FLATTEN_NOW)
    by_symbol = {r["symbol"]: r for r in result["results"]}
    assert by_symbol["SPY"]["status"] == "held_overnight"
    assert by_symbol["TLT"]["status"] == "held_overnight"
    assert "close_qty" in by_symbol["QQQ"] and "close_qty" in by_symbol["GLD"]


def test_flatten_watch_is_not_critical_for_overnight_holdings_only(monkeypatch) -> None:
    _settings(monkeypatch)
    late = datetime(2026, 11, 17, 15, 55, tzinfo=NY)
    _bar30("SPY", late.replace(minute=30), 100.0)
    _agent_state(positions={"SPY": {"qty": 30, "avg_price": 100.0}}, at=late)
    result = flatten_watch.check(now=late, engine=_engine())
    assert result["critical"] is False
    assert result["held_overnight"] == ["SPY"]

    _agent_state(positions={"SPY": {"qty": 30, "avg_price": 100.0}, "QQQ": {"qty": 5, "avg_price": 100.0}}, at=late)
    result = flatten_watch.check(now=late, engine=_engine())
    assert result["critical"] is True and "QQQ" in result["reason"]


def test_decision_bar_is_calendar_anchored_including_early_closes() -> None:
    assert sleeves.decision_bar_ts(DECISION_NOW) == int(datetime(2026, 11, 17, 15, 30, tzinfo=NY).timestamp())
    early = datetime(2026, 11, 27, 12, 33, tzinfo=NY)
    assert market_calendar.session_for(early).rth_close.hour == 13
    assert sleeves.decision_bar_ts(early) == int(datetime(2026, 11, 27, 12, 30, tzinfo=NY).timestamp())
    assert sleeves.decision_bar_ts(datetime(2026, 11, 21, 15, 33, tzinfo=NY)) is None  # Saturday


# ---------------------------------------------------------------- owner sizing (equal split, capped, size-down)
def _sized(monkeypatch, cap=0.15, floor=98_000.0):
    s = _settings(monkeypatch)
    raw = dict(s.raw)
    raw["overnight_sizing"] = {"max_position": cap, "size_down_equity": floor}
    new = replace(s, raw=raw)
    for module in (execution, sleeves, config, flatten_watch):
        monkeypatch.setattr(module, "settings", new)


def _hold(symbol: str, qty: float, price: float, at: datetime = DECISION_NOW) -> None:
    with session() as conn:
        conn.execute("INSERT INTO execution_positions(account_id, symbol, qty, avg_price, source, updated_at) VALUES (?,?,?,?,?,?)",
                     (execution.settings.account_id, symbol, qty, price, "broker", at.isoformat()))


def test_owner_sizing_caps_a_lone_entry_at_max_position(monkeypatch) -> None:
    _sized(monkeypatch)
    _agent_state(at=DECISION_NOW)
    prior = _oversold_history()
    price = prior[-1] * 0.99
    _setup_symbol("SPY", prior, decision_close=price)
    result = execution.daily_sleeve_proposals(_engine(), DECISION_NOW)
    entry = {(p["symbol"], p["action"]): p for p in result["proposals"]}[("SPY", "enter_long")]
    assert result["sizing"]["mode"] == "equal_split"
    assert entry["qty"] == pytest.approx(np.floor(15_000 / price))   # cap binds: 15% of 100k < sleeve budget


def test_owner_sizing_splits_the_sleeve_budget_and_never_exceeds_it(monkeypatch) -> None:
    _sized(monkeypatch, cap=0.34)
    _agent_state(at=DECISION_NOW)
    prior = _oversold_history()
    price = prior[-1] * 0.99
    for symbol in DIP_SYMS:
        _setup_symbol(symbol, prior, decision_close=price)
    rows = [p for p in execution.daily_sleeve_proposals(_engine(), DECISION_NOW)["proposals"] if p["strategy"] == "DIP"]
    budget = 100_000 * 0.35 * execution.PROPOSAL_BUDGET_FILL
    assert len(rows) == 3
    assert all(r["qty"] == pytest.approx(np.floor(budget / 3 / price)) for r in rows)
    assert sum(r["qty"] * price for r in rows) <= budget + 1e-6


def test_owner_sizing_tops_up_small_holdings_within_the_budget(monkeypatch) -> None:
    _sized(monkeypatch)
    prior = [100 * (1.001 ** i) for i in range(260)]              # steady uptrend: TREND keeps holding
    _setup_symbol("TLT", prior, decision_close=prior[-1])
    price = prior[-1]
    _hold("TLT", 10, price)                                        # ~$1.3k, far under the 15% target
    _agent_state(at=DECISION_NOW)
    rows = {(p["symbol"], p["action"]): p for p in execution.daily_sleeve_proposals(_engine(), DECISION_NOW)["proposals"]}
    add = rows[("TLT", "add_long")]
    assert add["side"] == "buy" and add["idempotency"] == "TREND-topup-TLT-2026-11-17"
    assert (10 + add["qty"]) * price <= 15_000 + 1e-6
    assert (10 + add["qty"] + 1) * price > 15_000                  # filled to the target, not past it
    assert ("TLT", "enter_long") not in rows


def test_owner_sizing_leaves_a_holding_near_target_alone(monkeypatch) -> None:
    _sized(monkeypatch)
    prior = [100 * (1.001 ** i) for i in range(260)]
    _setup_symbol("TLT", prior, decision_close=prior[-1])
    _hold("TLT", np.floor(14_000 / prior[-1]), prior[-1])          # 93% of target: no fee-burning top-up
    _agent_state(at=DECISION_NOW)
    assert execution.daily_sleeve_proposals(_engine(), DECISION_NOW)["proposals"] == []


def test_owner_sizing_sizes_down_below_the_equity_floor(monkeypatch) -> None:
    _sized(monkeypatch, floor=100_001.0)                           # start-of-day equity 100k is below the floor
    _agent_state(at=DECISION_NOW)
    prior = _oversold_history()
    price = prior[-1] * 0.99
    _setup_symbol("SPY", prior, decision_close=price)
    result = execution.daily_sleeve_proposals(_engine(), DECISION_NOW)
    entry = {(p["symbol"], p["action"]): p for p in result["proposals"]}[("SPY", "enter_long")]
    assert result["sizing"]["mode"] == "slots" and result["sizing"]["sized_down"] is True
    slot = 100_000 * 0.35 * execution.PROPOSAL_BUDGET_FILL / len(DIP_SYMS)
    assert entry["qty"] == pytest.approx(np.floor(slot / price))


def test_owner_sizing_rejects_a_cap_above_the_symbol_budget(monkeypatch) -> None:
    _sized(monkeypatch, cap=0.5)
    assert execution.overnight_sizing()["mode"] == "slots"


def test_deployed_overnight_sizing_is_valid(monkeypatch) -> None:
    deployed = json.loads((config.ROOT / "config" / "trading.json").read_text())
    new = replace(execution.settings, raw=deployed, universe=tuple(deployed["universe"]))
    monkeypatch.setattr(execution, "settings", new)
    sizing = execution.overnight_sizing()
    assert sizing["mode"] == "equal_split" and sizing["max_position"] == 0.15


# ---------------------------------------------------------------- owner pre-holiday flatten
def _flatten_on(monkeypatch, dates=("2026-11-17",), sized=True):
    if sized:
        _sized(monkeypatch)
    s = execution.settings if sized else _settings(monkeypatch)
    raw = dict(s.raw)
    raw["overnight_flatten"] = {"dates": list(dates)}
    new = replace(s, raw=raw)
    for module in (execution, sleeves, config, flatten_watch):
        monkeypatch.setattr(module, "settings", new)


def test_flatten_day_exits_every_holding_and_takes_no_new_risk(monkeypatch) -> None:
    _flatten_on(monkeypatch)
    prior = _oversold_history()
    price = prior[-1] * 0.99
    for symbol in ("SPY", "IWM"):
        _setup_symbol(symbol, prior, decision_close=price)        # both oversold: DIP would hold SPY and buy IWM
    trend = [100 * (1.001 ** i) for i in range(260)]
    _setup_symbol("TLT", trend, decision_close=trend[-1])         # TREND would hold and top up
    _hold("SPY", 5, price)
    _hold("TLT", 5, trend[-1])
    _agent_state(at=DECISION_NOW)
    result = execution.daily_sleeve_proposals(_engine(), DECISION_NOW)
    rows = {(p["symbol"], p["action"]): p for p in result["proposals"]}
    assert result["flatten_day"] is True
    assert set(rows) == {("SPY", "exit_long"), ("TLT", "exit_long")}
    assert rows[("SPY", "exit_long")]["qty"] == 5 and rows[("SPY", "exit_long")]["reason"].startswith("pre-holiday")


def test_flatten_day_removes_the_close_exemption_and_the_watch_escalates(monkeypatch) -> None:
    _flatten_on(monkeypatch)
    for symbol in ("SPY", "TLT"):
        _bar30(symbol, FLATTEN_NOW.replace(minute=30), 100.0)
    _agent_state(positions={"SPY": {"qty": 30, "avg_price": 100.0}, "TLT": {"qty": 20, "avg_price": 100.0}}, at=FLATTEN_NOW)
    by_symbol = {r["symbol"]: r for r in _engine().flatten_eod(now=FLATTEN_NOW)["results"]}
    assert "close_qty" in by_symbol["SPY"] and "close_qty" in by_symbol["TLT"]

    late = datetime(2026, 11, 17, 15, 55, tzinfo=NY)
    _agent_state(positions={"SPY": {"qty": 30, "avg_price": 100.0}}, at=late)
    result = flatten_watch.check(now=late, engine=_engine())
    assert result["critical"] is True and result["held_overnight"] == []


def test_other_days_are_unaffected_by_the_flatten_list(monkeypatch) -> None:
    _flatten_on(monkeypatch, dates=("2026-11-25",))
    assert sleeves.flatten_day(DECISION_NOW) is False
    assert "SPY" in sleeves.overnight_symbols(DECISION_NOW)


def test_deployed_flatten_dates_are_the_pre_thanksgiving_and_final_sessions(monkeypatch) -> None:
    deployed = json.loads((config.ROOT / "config" / "trading.json").read_text())
    monkeypatch.setattr(sleeves, "settings", replace(sleeves.settings, raw=deployed))
    assert sleeves.flatten_day(datetime(2026, 11, 25, 15, 33, tzinfo=NY))
    assert sleeves.flatten_day(datetime(2026, 11, 27, 12, 33, tzinfo=NY))
    assert not sleeves.flatten_day(datetime(2026, 11, 24, 15, 33, tzinfo=NY))
    assert market_calendar.session_for(datetime(2026, 11, 25, 15, 33, tzinfo=NY)).trading_day
    assert not market_calendar.session_for(datetime(2026, 11, 26, 12, 0, tzinfo=NY)).trading_day
