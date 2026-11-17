from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from app import execution, strategy_noise_band as strat
from app.db import init_db, session
from app.execution import ExecutionEngine, MockBroker

TODS = [
    "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00",
    "13:30", "14:00", "14:30", "15:00", "15:30", "16:00",
]
NY = "America/New_York"


def _weekdays(start: date, count: int) -> list[date]:
    out, cursor = [], start
    while len(out) < count:
        if cursor.weekday() < 5:
            out.append(cursor)
        cursor += timedelta(days=1)
    return out


def scripted_bars() -> pd.DataFrame:
    """15 quiet sessions (tiny sigma) then one session that rises, stops, reverses and recovers."""
    closes = [100.05, 100.10, 100.15, 100.20, 99.90, 99.80, 100.30, 100.35, 100.40, 100.45, 100.50, 100.55, 100.60]
    rows = []
    for idx, day in enumerate(_weekdays(date(2026, 9, 1), 16)):
        for bar, tod in enumerate(TODS):
            hour, minute = map(int, tod.split(":"))
            ts = int(pd.Timestamp(day.year, day.month, day.day, hour, minute, tz=NY).timestamp())
            close = closes[bar] if idx == 15 else 100.0 * (1 + 0.00002 * ((idx * 5 + bar) % 3 - 1))
            open_ = 100.0 if idx == 15 else close
            rows.append(
                {
                    "ts": ts,
                    "open": round(open_, 4),
                    "high": round(max(open_, close) + 0.01, 4),
                    "low": round(min(open_, close) - 0.01, 4),
                    "close": round(close, 4),
                    "volume": 1_000_000.0,
                    "turnover": 0.0,
                }
            )
    return pd.DataFrame(rows)


def _feature_frame(params: strat.Params | None = None) -> pd.DataFrame:
    params = params or strat.Params()
    frame = strat.build_features(scripted_bars(), params)
    return frame[frame["sigma"].notna()].reset_index(drop=True)


def test_decide_bar_matches_each_tested_rule() -> None:
    base = dict(band_upper=101.0, band_lower=99.0, vwap=100.5, is_last_bar=False, mode="long_short", allow_same_bar_reversal=True)

    assert strat.decide_bar(close=101.5, position=0.0, qty_for_day=50.0, **base) == [
        {"action": "enter_long", "reason": "cross_above_upper_band", "qty": 50.0}
    ]
    assert strat.decide_bar(close=98.5, position=0.0, qty_for_day=50.0, **base) == [
        {"action": "enter_short", "reason": "cross_below_lower_band", "qty": 50.0}
    ]
    assert strat.decide_bar(close=100.6, position=0.0, qty_for_day=50.0, **base) == []
    assert strat.decide_bar(close=100.2, position=40.0, qty_for_day=50.0, **base) == [
        {"action": "exit_long", "reason": "trailing_stop"}
    ]
    assert strat.decide_bar(close=98.5, position=40.0, qty_for_day=50.0, **base) == [
        {"action": "exit_long", "reason": "trailing_stop"},
        {"action": "enter_short", "reason": "cross_below_lower_band", "qty": 50.0},
    ]
    assert strat.decide_bar(close=101.2, position=-40.0, qty_for_day=50.0, **base) == [
        {"action": "exit_short", "reason": "trailing_stop"},
        {"action": "enter_long", "reason": "cross_above_upper_band", "qty": 50.0},
    ]
    assert strat.decide_bar(close=100.2, position=40.0, qty_for_day=50.0, **{**base, "is_last_bar": True}) == [
        {"action": "exit_long", "reason": "session_close"}
    ]
    assert strat.decide_bar(close=98.5, position=0.0, qty_for_day=50.0, **{**base, "mode": "long_only"}) == []


def test_backtest_signals_replay_exactly_through_decide_bar() -> None:
    params = strat.Params()
    frame = _feature_frame(params)
    result = strat.run_backtest(scripted_bars(), params)
    by_ts = {int(row["ts"]): row for _, row in frame.iterrows()}
    grouped: dict[int, list[str]] = {}
    for signal in result["signals"]:
        grouped.setdefault(int(signal["bar_ts"]), []).append(f"{signal['action']}:{signal['reason']}")

    position = 0.0
    replayed = 0
    for ts in sorted(grouped):
        row = by_ts[ts]
        actions = strat.decide_bar(
            close=float(row["close"]),
            band_upper=float(row["band_upper"]),
            band_lower=float(row["band_lower"]),
            vwap=float(row["vwap"]),
            is_last_bar=bool(row["is_last_bar"]),
            position=position,
            qty_for_day=10.0,
            mode=params.mode,
            allow_same_bar_reversal=params.allow_same_bar_reversal,
        )
        kinds = [
            f"{'enter' if kind['action'].startswith('enter') else 'exit'}_"
            f"{kind['action'].split('_')[1]}:{kind['reason']}"
            for kind in actions
        ]
        assert kinds == grouped[ts], f"bar {ts} diverged: {kinds} != {grouped[ts]}"
        for action in actions:
            if action["action"] == "enter_long":
                position = 10.0
            elif action["action"] == "enter_short":
                position = -10.0
            else:
                position = 0.0
        replayed += 1

    assert replayed >= 3
    assert {"enter_long", "exit_long", "enter_short", "exit_short"} <= {
        signal["action"] for signal in result["signals"]
    }


@pytest.fixture()
def clean_state():
    init_db()
    with session() as conn:
        for table in ("paper_orders", "execution_fills", "execution_positions", "decisions", "risk_events", "system_state"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM bars")
    yield
    with session() as conn:
        for table in ("paper_orders", "execution_fills", "execution_positions", "decisions", "risk_events", "system_state"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM bars")


def _proposal_engine(monkeypatch, bars: pd.DataFrame, positions: dict[str, float] | None = None) -> ExecutionEngine:
    monkeypatch.setattr(execution.market_data, "load_bars", lambda symbol, timeframe: bars.copy())
    engine = ExecutionEngine(MockBroker(positions=positions or {}, short_capacity=225.0), allow_delivery=False)
    return engine


def test_proposals_enter_long_from_the_ledger_flat_state(monkeypatch, clean_state) -> None:
    bars = scripted_bars()
    frame = strat.build_features(bars, strat.Params())
    newest_ts = int(frame["ts"].max())
    last = frame[(frame["sigma"].notna()) & (frame["ts"] < newest_ts)].iloc[-1]
    assert last["close"] > last["band_upper"]
    now = pd.Timestamp(int(last["ts"]) + 60, unit="s", tz="UTC").tz_convert(execution.NY)

    real_build = strat.build_features

    def truncated(bars_frame, params, vwap_bars=None):
        out = real_build(bars_frame, params, vwap_bars=vwap_bars)
        return out[out["ts"] < newest_ts].copy()

    monkeypatch.setattr(execution.strat, "build_features", truncated)
    engine = _proposal_engine(monkeypatch, bars)
    result = engine.proposals(capital=90_000.0, now=now)

    assert result["status"] == "ok"
    assert result["per_symbol_capital"] == pytest.approx(30_000.0)
    rows = {(p["symbol"], p["action"]): p for p in result["proposals"]}
    assert ("SPY", "enter_long") in rows
    proposal = rows[("SPY", "enter_long")]
    expected_qty = strat._size_for_day(strat.Params(), 30_000.0, float(last["session_open"]), float(last["session_vol"]))
    assert proposal["qty"] == pytest.approx(expected_qty)
    assert proposal["side"] == "buy"
    assert proposal["order_type"] == "market"
    assert proposal["idempotency"] == f"A-enter_long-SPY-{int(last['ts'])}"
    assert proposal["reference"]["band_upper"] == pytest.approx(round(float(last["band_upper"]), 4))


def test_proposals_exit_held_position_at_the_session_close(monkeypatch, clean_state) -> None:
    bars = scripted_bars()  # newest bar is the session close
    frame = strat.build_features(bars, strat.Params())
    last = frame[frame["sigma"].notna()].iloc[-1]
    now = pd.Timestamp(int(last["ts"]) + 60, unit="s", tz="UTC").tz_convert(execution.NY)

    engine = _proposal_engine(monkeypatch, bars, positions={"SPY": 40.0})
    with session() as conn:
        conn.execute(
            "INSERT INTO execution_positions(account_id, symbol, qty, avg_price, source, updated_at) VALUES (?,?,?,?,?,?)",
            (execution.settings.account_id, "SPY", 40.0, 100.0, "broker", now.isoformat()),
        )
    result = engine.proposals(capital=90_000.0, now=now)

    rows = {(p["symbol"], p["action"]): p for p in result["proposals"]}
    exit_row = rows[("SPY", "exit_long")]
    assert exit_row["side"] == "sell"
    assert exit_row["qty"] == pytest.approx(40.0)
    assert exit_row["reason"] == "session_close"
    # The 16:00 bar is stamped at the regular close, so the runner that reads it runs in the
    # after-hours phase; exits stay allowed but are priced as a limit instead of a market order.
    assert exit_row["order_type"] == "limit"
    assert exit_row["limit_price"] == pytest.approx(100.6)


def test_proposals_are_empty_when_the_bar_is_stale(monkeypatch, clean_state) -> None:
    bars = scripted_bars().iloc[:-1]
    frame = strat.build_features(bars, strat.Params())
    last = frame[frame["sigma"].notna()].iloc[-1]
    now = pd.Timestamp(int(last["ts"]) + 3 * 3600, unit="s", tz="UTC").tz_convert(execution.NY)

    engine = _proposal_engine(monkeypatch, bars)
    result = engine.proposals(capital=90_000.0, now=now)

    assert result["status"] == "stale"
    assert result["proposals"] == []
    assert result["stale"] == ["SPY", "QQQ", "IWM"]


def test_proposals_ignore_the_in_progress_placeholder_bar(monkeypatch, clean_state) -> None:
    """Reproduces 2026-11-17 14:08 ET on the VPS: moomoo returned the 14:30 slot (8 minutes old, partial volume)
    and proposals turned its partial close into enter_short. Only bars whose close time has passed may count."""
    bars = scripted_bars()
    frame = strat.build_features(bars, strat.Params())
    newest_ts = int(frame["ts"].max())
    last = frame[(frame["sigma"].notna()) & (frame["ts"] < newest_ts)].iloc[-1]
    assert last["close"] > last["band_upper"]
    now = pd.Timestamp(int(last["ts"]) + 8 * 60, unit="s", tz="UTC").tz_convert(execution.NY)
    # Placeholder for the slot still in progress: stamped at its future close, far below the band, tiny volume.
    later = bars[bars["ts"] > int(last["ts"])].copy()
    later["close"] = 90.0
    later["low"] = 89.99
    later["volume"] = 79_587.0
    poisoned = pd.concat([bars[bars["ts"] <= int(last["ts"])], later]).reset_index(drop=True)

    engine = _proposal_engine(monkeypatch, poisoned)  # no build_features truncation: the engine must filter itself
    result = engine.proposals(capital=90_000.0, now=now)

    actions = {(p["symbol"], p["action"]) for p in result["proposals"]}
    assert ("SPY", "enter_long") in actions
    assert not any(action == "enter_short" for _, action in actions)
    assert all(p["reference"]["ts"] == int(last["ts"]) for p in result["proposals"])
    assert all(p["reference"]["bar_age_seconds"] >= 0 for p in result["proposals"])
    ts, close = execution.latest_quote("SPY", now)
    assert ts == int(last["ts"]) and close == pytest.approx(float(last["close"]))
