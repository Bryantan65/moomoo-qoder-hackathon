"""Strategy A trend-day filter: prior-session daily ADX gates new entries; exits are never filtered."""
from __future__ import annotations

import json
import math
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from app import execution, strategy_noise_band as strat
from app.config import ROOT

from test_proposals import _proposal_engine, clean_state, scripted_bars  # noqa: F401 - fixture reuse

NY = "America/New_York"
TODS = [
    "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00",
    "13:30", "14:00", "14:30", "15:00", "15:30", "16:00",
]


def _weekdays(start: date, count: int) -> list[date]:
    out, cursor = [], start
    while len(out) < count:
        if cursor.weekday() < 5:
            out.append(cursor)
        cursor += timedelta(days=1)
    return out


def daily_path_bars(daily_moves: list[float], start: float = 100.0) -> pd.DataFrame:
    """One 13-bar session per entry; each session drifts linearly by its daily move from the previous close."""
    rows, price = [], start
    for day, move in zip(_weekdays(date(2026, 1, 5), len(daily_moves)), daily_moves):
        open_ = price
        for bar, tod in enumerate(TODS):
            hour, minute = map(int, tod.split(":"))
            ts = int(pd.Timestamp(day.year, day.month, day.day, hour, minute, tz=NY).timestamp())
            close = open_ * (1 + move * (bar + 1) / len(TODS))
            prev = open_ * (1 + move * bar / len(TODS))
            rows.append(
                {
                    "ts": ts,
                    "open": round(prev, 4),
                    "high": round(max(prev, close) * 1.0005, 4),
                    "low": round(min(prev, close) * 0.9995, 4),
                    "close": round(close, 4),
                    "volume": 1_000_000.0,
                    "turnover": 0.0,
                }
            )
        price = close
    return pd.DataFrame(rows)


def _adx_by_session(bars: pd.DataFrame) -> pd.Series:
    frame = strat.build_features(bars, strat.Params())
    return frame.groupby("session")["adx_prev"].first()


def test_adx_warms_up_fail_closed_then_separates_trend_from_chop() -> None:
    trend = _adx_by_session(daily_path_bars([0.006] * 50))
    chop = _adx_by_session(daily_path_bars(list(np.random.default_rng(1).normal(0, 0.008, 60))))
    # 2 x period sessions of history before any value, plus the one-session shift.
    assert trend.iloc[: 2 * 14 + 1].isna().all()
    assert not math.isnan(trend.iloc[2 * 14 + 1])
    assert trend.iloc[-1] > 40
    assert chop.iloc[-1] < trend.iloc[-1] - 30


def test_adx_for_a_session_never_uses_that_session_or_later() -> None:
    """No lookahead: rewriting today's bars (or adding tomorrow) leaves today's gate value unchanged."""
    base = daily_path_bars(list(np.random.default_rng(7).normal(0, 0.008, 60)))
    sessions = pd.to_datetime(base["ts"], unit="s", utc=True).dt.tz_convert(NY).dt.date
    today = sorted(sessions.unique())[45]
    expected = _adx_by_session(base).loc[today]
    assert not math.isnan(expected)

    shocked = base.copy()
    mask = sessions == today
    for col in ("open", "high", "low", "close"):
        shocked.loc[mask, col] = shocked.loc[mask, col] * 1.08
    truncated = base[sessions <= today]

    assert _adx_by_session(shocked).loc[today] == pytest.approx(expected)
    assert _adx_by_session(truncated).loc[today] == pytest.approx(expected)
    # The shock does move the next session's value, so the test is not vacuous.
    tomorrow = sorted(sessions.unique())[46]
    assert _adx_by_session(shocked).loc[tomorrow] != pytest.approx(_adx_by_session(base).loc[tomorrow])


def test_entries_allowed_threshold_and_unknowns() -> None:
    off = strat.Params()
    on = strat.Params(trend_filter_adx=20)
    assert strat.entries_allowed(None, off) and strat.entries_allowed(float("nan"), off) and strat.entries_allowed(5.0, off)
    assert not strat.entries_allowed(None, on)
    assert not strat.entries_allowed(float("nan"), on)
    assert not strat.entries_allowed(20.0, on)
    assert strat.entries_allowed(20.01, on)


BASE = dict(band_upper=101.0, band_lower=99.0, vwap=100.0, qty_for_day=10.0, mode="long_short", allow_same_bar_reversal=True)


def test_filter_drops_entries_and_reversals_but_never_exits() -> None:
    # Flat breakout: entry only when allowed.
    assert strat.decide_bar(close=101.5, is_last_bar=False, position=0.0, allow_entries=True, **BASE)[0]["action"] == "enter_long"
    assert strat.decide_bar(close=101.5, is_last_bar=False, position=0.0, allow_entries=False, **BASE) == []
    # Long stopped out below the lower band: the exit survives, the same-bar reversal does not.
    blocked = strat.decide_bar(close=98.5, is_last_bar=False, position=10.0, allow_entries=False, **BASE)
    assert [a["action"] for a in blocked] == ["exit_long"]
    # Session close exits are untouched.
    closing = strat.decide_bar(close=98.5, is_last_bar=True, position=-10.0, allow_entries=False, **BASE)
    assert [a["action"] for a in closing] == ["exit_short"]


def test_backtest_only_enters_on_trend_days_and_default_is_unchanged() -> None:
    moves = [0.006 if (i // 4) % 2 == 0 else (0.003 if i % 2 else -0.003) for i in range(70)]
    bars = daily_path_bars(moves)
    plain = strat.run_backtest(bars, strat.Params())
    explicit_off = strat.run_backtest(bars, strat.Params(trend_filter_adx=None))
    assert plain["trades"] == explicit_off["trades"]

    params = strat.Params(trend_filter_adx=20)
    filtered = strat.run_backtest(bars, params)
    adx = strat.build_features(bars, params).set_index("ts")["adx_prev"]
    entries = [s for s in filtered["signals"] if s["action"].startswith("enter")]
    assert all(adx.loc[s["bar_ts"]] > 20 for s in entries)
    assert len(entries) < len([s for s in plain["signals"] if s["action"].startswith("enter")])
    # Every filtered entry still exits by the close.
    assert sum(1 for s in filtered["signals"] if s["action"].startswith("exit")) == len(entries)


def test_proposals_block_entries_when_the_trend_is_unknown_but_keep_exits(monkeypatch, clean_state) -> None:  # noqa: F811
    monkeypatch.setattr(strat, "live_params", lambda: strat.Params(trend_filter_adx=20))
    bars = scripted_bars()  # 16 sessions: ADX still warming up, so the filter must fail closed
    frame = strat.build_features(bars, strat.Params())
    newest_ts = int(frame["ts"].max())
    last = frame[(frame["sigma"].notna()) & (frame["ts"] < newest_ts)].iloc[-1]
    assert last["close"] > last["band_upper"]  # the unfiltered rules would enter long here
    now = pd.Timestamp(int(last["ts"]) + 60, unit="s", tz="UTC").tz_convert(execution.NY)
    real_build = strat.build_features
    monkeypatch.setattr(
        execution.strat, "build_features", lambda b, p, vwap_bars=None: real_build(b, p, vwap_bars)[lambda f: f["ts"] < newest_ts].copy()
    )
    result = _proposal_engine(monkeypatch, bars).proposals(capital=90_000.0, now=now)
    assert not [p for p in result["proposals"] if p["action"].startswith("enter")]
    assert result["trend_filter"]["threshold"] == 20
    assert result["trend_filter"]["symbols"]["SPY"] == {"adx_prev": None, "entries_allowed": False}
    assert "trend filter" in result["reason"]

    # Holding a position at the close: the exit is still proposed with the filter on.
    monkeypatch.setattr(execution.strat, "build_features", real_build)
    close_last = real_build(bars, strat.Params()).iloc[-1]
    close_now = pd.Timestamp(int(close_last["ts"]) + 60, unit="s", tz="UTC").tz_convert(execution.NY)
    from app.db import session

    with session() as conn:
        conn.execute(
            "INSERT INTO execution_positions(account_id, symbol, qty, avg_price, source, updated_at) VALUES (?,?,?,?,?,?)",
            (execution.settings.account_id, "SPY", 40.0, 100.0, "broker", close_now.isoformat()),
        )
    exits = _proposal_engine(monkeypatch, bars, positions={"SPY": 40.0}).proposals(capital=90_000.0, now=close_now)
    assert ("SPY", "exit_long") in {(p["symbol"], p["action"]) for p in exits["proposals"]}


def test_live_params_come_from_config_and_the_deployed_config_enables_the_filter(monkeypatch) -> None:
    monkeypatch.setitem(execution.settings.raw, "strategy_a", {"trend_filter_adx": 25, "note": "ignored"})
    assert strat.live_params().trend_filter_adx == 25
    monkeypatch.delitem(execution.settings.raw, "strategy_a")
    assert strat.live_params().trend_filter_adx is None
    deployed = json.loads((ROOT / "config" / "trading.json").read_text())
    assert deployed["strategy_a"]["trend_filter_adx"] == 20


def test_strategy_a_symbols_come_from_config_and_stay_inside_the_universe(monkeypatch) -> None:
    assert strat.live_symbols() == tuple(execution.settings.universe)  # no config -> whole universe
    monkeypatch.setitem(execution.settings.raw, "strategy_a", {"symbols": ["QQQ", "NOT_IN_UNIVERSE"]})
    assert strat.live_symbols() == ("QQQ",)
    deployed = json.loads((ROOT / "config" / "trading.json").read_text())
    assert deployed["strategy_a"]["symbols"] == ["QQQ"]


def test_proposals_only_cover_configured_symbols(monkeypatch, clean_state) -> None:  # noqa: F811
    monkeypatch.setitem(execution.settings.raw, "strategy_a", {"symbols": ["QQQ"]})
    bars = scripted_bars()
    frame = strat.build_features(bars, strat.Params())
    newest_ts = int(frame["ts"].max())
    last = frame[(frame["sigma"].notna()) & (frame["ts"] < newest_ts)].iloc[-1]
    now = pd.Timestamp(int(last["ts"]) + 60, unit="s", tz="UTC").tz_convert(execution.NY)
    real_build = strat.build_features
    monkeypatch.setattr(
        execution.strat, "build_features", lambda b, p, vwap_bars=None: real_build(b, p, vwap_bars)[lambda f: f["ts"] < newest_ts].copy()
    )
    result = _proposal_engine(monkeypatch, bars).proposals(capital=30_000.0, now=now)
    assert {p["symbol"] for p in result["proposals"]} == {"QQQ"}
    assert result["per_symbol_capital"] == pytest.approx(30_000.0)
