"""Market regime detector: price-only, completed data only, blocks DIP entries/top-ups in RISK-OFF, never exits."""
from __future__ import annotations

from datetime import timedelta

import pytest

from app import execution, regime
from app.db import session

from test_auto_execution import _agent_state, _engine  # noqa: F401
from test_sleeves import DECISION_NOW, _bar30, _daily, _oversold_history, _settings, _setup_symbol, clean  # noqa: F401

YESTERDAY = DECISION_NOW - timedelta(days=1)


def _downtrend(n: int = 80) -> list[float]:
    return [200 * (0.995 ** i) for i in range(n)]


def _uptrend(n: int = 80) -> list[float]:
    return [100 * (1.003 ** i) for i in range(n)]


def test_majority_of_indexes_in_a_downtrend_is_risk_off():
    _daily("SPY", _uptrend(), YESTERDAY)
    _daily("QQQ", _downtrend(), YESTERDAY)
    _daily("IWM", _downtrend(), YESTERDAY)
    state = regime.current(DECISION_NOW)
    assert state["regime"] == "risk_off" and state["votes"] == "2/3 indexes risk-off"
    assert regime.blocks_entries("dip", state) and not regime.blocks_entries("trend", state)
    _daily("IWM", _uptrend(), YESTERDAY)
    assert regime.current(DECISION_NOW)["regime"] == "normal"


def test_no_data_is_unknown_and_fails_closed_for_entries():
    state = regime.current(DECISION_NOW)
    assert state["regime"] == "unknown" and regime.blocks_entries("dip", state)


def test_uses_completed_bars_only_never_todays_daily_bar_or_a_future_bar():
    """No lookahead: today's mid-session daily bar and a 30m bar that has not closed yet must not change the state."""
    for symbol in ("SPY", "QQQ", "IWM"):
        _daily(symbol, _uptrend(), YESTERDAY)
    before = regime.current(DECISION_NOW)
    for symbol in ("SPY", "QQQ", "IWM"):
        _daily(symbol, [1.0], DECISION_NOW)                                  # today's partial daily bar: crash to 1
        _bar30(symbol, DECISION_NOW.replace(hour=16, minute=0), 1.0)         # 16:00 bar, not complete at 15:33
    after = regime.current(DECISION_NOW)
    assert after["regime"] == before["regime"] == "normal"
    assert [s["close"] for s in after["indexes"]] == [s["close"] for s in before["indexes"]]
    _bar30("SPY", DECISION_NOW.replace(hour=15, minute=30), 50.0)            # a completed bar does count
    assert regime.current(DECISION_NOW)["indexes"][0]["close"] == 50.0


def test_risk_off_blocks_dip_entries_but_never_exits(monkeypatch):
    _settings(monkeypatch)
    _agent_state(at=DECISION_NOW)
    _daily("QQQ", _downtrend(), YESTERDAY)
    _daily("IWM", _downtrend(), YESTERDAY)
    prior = _oversold_history()
    _setup_symbol("SPY", prior, decision_close=prior[-1] * 0.99)             # DIP wants SPY
    result = execution.daily_sleeve_proposals(_engine(), DECISION_NOW)
    assert result["regime"]["regime"] == "risk_off"
    assert not [p for p in result["proposals"] if p["strategy"] == "DIP" and p["side"] == "buy"]
    assert "market regime risk_off" in result["skipped"]["SPY"]

    nxt = DECISION_NOW + timedelta(days=1)                                   # held SPY bounces: the exit still goes out
    with session() as conn:
        conn.execute("INSERT INTO execution_positions(account_id, symbol, qty, avg_price, source, updated_at) "
                     "VALUES (?,?,?,?,?,?)", (execution.settings.account_id, "SPY", 20, prior[-1], "broker", nxt.isoformat()))
    _setup_symbol("SPY", prior + [prior[-1] * 0.99], decision_close=prior[-3] * 1.02, now=nxt)
    _daily("QQQ", _downtrend(81), nxt - timedelta(days=1))
    _daily("IWM", _downtrend(81), nxt - timedelta(days=1))
    _agent_state(at=nxt)
    rows = {(p["symbol"], p["action"]) for p in execution.daily_sleeve_proposals(_engine(), nxt)["proposals"]}
    assert ("SPY", "exit_long") in rows


def test_disabled_regime_never_blocks(monkeypatch):
    from dataclasses import replace

    monkeypatch.setattr(regime, "settings", replace(regime.settings, raw={**regime.settings.raw, "regime": {"enabled": False}}))
    state = regime.current(DECISION_NOW)
    assert state["regime"] == "unknown" and not regime.blocks_entries("dip", state)


def test_a_regime_block_is_recorded_for_the_dream_replay_and_places_nothing(monkeypatch):
    import json as _json

    _settings(monkeypatch)
    _agent_state(at=DECISION_NOW)
    _daily("QQQ", _downtrend(), YESTERDAY)
    _daily("IWM", _downtrend(), YESTERDAY)
    prior = _oversold_history()
    _setup_symbol("SPY", prior, decision_close=prior[-1] * 0.99)
    result = execution.daily_sleeve_proposals(_engine(), DECISION_NOW)
    assert not [p for p in result["proposals"] if p["side"] == "buy"]
    with session() as conn:
        row = conn.execute("SELECT value FROM system_state WHERE key=?",
                           ("regime.blocked." + DECISION_NOW.date().isoformat(),)).fetchone()
        conn.execute("DELETE FROM system_state WHERE key LIKE 'regime.blocked.%'")
    blocked = {b["symbol"]: b for b in _json.loads(row["value"])}
    assert blocked["SPY"]["kind"] == "entry" and blocked["SPY"]["close"] > 0 and blocked["SPY"]["dollars"] > 0
