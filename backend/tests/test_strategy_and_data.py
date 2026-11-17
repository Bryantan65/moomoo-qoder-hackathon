from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from app import accounts, market_data, moomoo, strategy_noise_band as strat

NY = ZoneInfo("America/New_York")
TODS = [
    "09:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30",
    "13:00", "13:30", "14:00", "14:30", "15:00", "15:30",
]


def _weekdays(start: date, count: int) -> list[date]:
    out, cursor = [], start
    while len(out) < count:
        if cursor.weekday() < 5:
            out.append(cursor)
        cursor += timedelta(days=1)
    return out


def synthetic_bars(sessions: int = 20, trend_sessions: int = 3) -> pd.DataFrame:
    rows = []
    days = _weekdays(date(2026, 9, 1), sessions)
    for idx, day in enumerate(days):
        base = 100.0
        big = idx >= sessions - trend_sessions
        for bar, tod in enumerate(TODS):
            hour, minute = map(int, tod.split(":"))
            ts = int(pd.Timestamp(day.year, day.month, day.day, hour, minute, tz=NY).timestamp())
            if big:
                close = base * (1 + 0.0018 * bar)
            else:
                wobble = 0.0004 * ((idx * 7 + bar * 3) % 5 - 2)
                close = base * (1 + wobble)
            open_ = close * (1 - 0.0002)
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


def test_guard_blocks_order_verbs():
    for args in (
        ["order", "place"],
        ["trade", "buy"],
        ["sim", "trade", "place"],
        ["quote", "SPY", "sell"],
        ["cancel", "abc"],
        [],
    ):
        with pytest.raises(moomoo.CommandNotAllowed):
            moomoo._guard(args)
    moomoo._guard(["quote", "SPY", "QQQ"])
    moomoo._guard(["history-kline", "SPY", "--ktype", "2"])


def test_parse_bars_handles_envelope_and_forms():
    payload = {
        "code": 0,
        "data": {
            "klines": [
                {"time": "2026-11-13 09:30:00", "open": 100, "high": 101, "low": 99, "close": 100.5, "volume": 10, "turnover": 1005},
                {"time": 1794582000000, "open": 100.5, "high": 102, "low": 100, "close": 101.5, "volume": 12},
            ]
        },
    }
    bars = market_data.parse_bars(payload, "30m")
    assert len(bars) == 2
    assert bars[0]["ts"] < bars[1]["ts"]
    for row in bars:
        assert row["close"] > row["open"]
    # NY 09:30 on 2026-11-13 is 14:30 UTC (EST)
    assert bars[0]["ts"] == int(pd.Timestamp("2026-11-13 14:30", tz="UTC").timestamp())


def test_parse_bars_ignores_garbage():
    assert market_data.parse_bars({"code": 0, "data": {"klines": [{"foo": 1}]}}, "30m") == []
    assert market_data.parse_bars("not json", "30m") == []


def test_parse_bars_real_moomoo_kline_payload():
    # Shape observed from `moomoo history-kline US.SPY --ktype 8`: kline_list rows
    # carry `time_key` (ms epoch, bar end in NY) and a `date` int (YYYYMMDD).
    payload = {
        "code": 0,
        "message": "success",
        "data": {
            "kline_list": [
                {
                    "time_key": 1794582000000,  # 2026-11-13 10:00 EST (bar end)
                    "date": 20261113,
                    "open": 749.66,
                    "high": 750.1,
                    "low": 749.0,
                    "close": 749.8,
                    "volume": 123456,
                    "turnover": 92500000.0,
                    "last_close": 748.0,
                    "time_zone": "America/New_York",
                }
            ],
            "next_time": 1794582000000,
        },
    }
    bars = market_data.parse_bars(payload, "30m")
    assert len(bars) == 1, "time_key must be preferred over the date int"
    assert bars[0]["ts"] == 1794582000
    assert bars[0]["close"] == 749.8
    assert bars[0]["turnover"] == 92500000.0
    assert market_data.next_cursor(payload) == 1794582000000


def test_parse_daily_bars_label_session_close():
    payload = {
        "code": 0,
        "data": {
            "kline_list": [
                {"time_key": 1794459600000, "date": 20261112, "open": 745.0, "high": 751.0, "low": 744.0, "close": 749.66, "volume": 1}
            ]
        },
    }
    bars = market_data.parse_bars(payload, "1d")
    assert len(bars) == 1
    local = pd.to_datetime(bars[0]["ts"], unit="s", utc=True).tz_convert(NY)
    assert (local.hour, local.minute) == (16, 0)
    assert local.date() == date(2026, 11, 12)


def test_to_epoch_accepts_yyyymmdd_fallback():
    # When only the date int is present the parser still dates the bar.
    assert market_data._to_epoch(20261112, "30m") == int(
        pd.Timestamp("2026-11-12 16:00", tz=NY).timestamp()
    )
    assert market_data._to_epoch("20261112", "30m") is not None
    assert market_data._to_epoch(20261350, "30m") is None


def test_sigma_never_uses_current_or_future_sessions():
    bars = synthetic_bars()
    features = strat.build_features(bars, strat.Params())
    ready = features[features["sigma"].notna()]
    assert not ready.empty, "synthetic data must produce signals"
    last_session = ready["session"].max()

    mutated = bars.copy()
    mask = pd.to_datetime(mutated["ts"], unit="s", utc=True).dt.tz_convert("America/New_York").dt.date == last_session
    mutated.loc[mask, ["close", "high", "low"]] *= 1.5
    after = strat.build_features(mutated, strat.Params())
    before_sigma = features[features["session"] == last_session]["sigma"].reset_index(drop=True)
    after_sigma = after[after["session"] == last_session]["sigma"].reset_index(drop=True)
    pd.testing.assert_series_equal(before_sigma, after_sigma, check_names=False)


def test_gap_adjusted_band_formula():
    bars = synthetic_bars()
    features = strat.build_features(bars, strat.Params())
    ready = features[features["sigma"].notna() & features["prev_session_close"].notna()]
    for row in ready.itertuples(index=False):
        expected_upper = max(row.session_open, row.prev_session_close) * (1 + row.sigma)
        expected_lower = min(row.session_open, row.prev_session_close) * (1 - row.sigma)
        assert row.band_upper == pytest.approx(expected_upper)
        assert row.band_lower == pytest.approx(expected_lower)


def test_backtest_is_flat_every_session_and_never_levered():
    bars = synthetic_bars()
    result = strat.run_backtest(bars, strat.Params())
    assert result["trades"], "synthetic trend must produce at least one trade"
    tz = lambda ts: pd.to_datetime(ts, unit="s", utc=True).tz_convert(NY).date()
    for trade in result["trades"]:
        assert tz(trade["entry_ts"]) == tz(trade["exit_ts"]), "positions may not cross the session close"
        assert trade["qty"] * trade["entry_price"] <= 100_000.0 * 1.01, "sizing is at most 100% of prior equity"
    assert result["metrics"]["trades"] == len(result["trades"])


def test_long_only_never_shorts():
    bars = synthetic_bars()
    result = strat.run_backtest(bars, strat.Params.from_dict({"mode": "long_only"}))
    assert all(t["side"] == "long" for t in result["trades"])


def test_partial_sessions_are_excluded_from_bands():
    bars = synthetic_bars()
    day = _weekdays(date(2026, 11, 30), 1)[0]
    rows = []
    for tod in TODS[7:12]:  # afternoon-only session, e.g. a data gap
        hour, minute = map(int, tod.split(":"))
        ts = int(pd.Timestamp(day.year, day.month, day.day, hour, minute, tz=NY).timestamp())
        rows.append({"ts": ts, "open": 100.0, "high": 100.1, "low": 99.9, "close": 100.0, "volume": 1e6, "turnover": 0.0})
    features = strat.build_features(pd.concat([bars, pd.DataFrame(rows)], ignore_index=True), strat.Params())
    assert day not in set(features["session"])
    assert features.attrs["partial_sessions"] == 1

    result = strat.run_backtest(pd.concat([bars, pd.DataFrame(rows)], ignore_index=True), strat.Params())
    assert result["diagnostics"]["partial_sessions"] == 1


def test_funds_snapshot_matches_configured_account(monkeypatch):
    from app.config import settings

    payload = {
        "code": 0,
        "data": {
            "cash_info_list": [
                {"acc_id": "5825020", "total_asset": 1_000_000, "cash": 1_000_000},
                {"acc_id": settings.account_id, "total_asset": 100_000, "cash": 100_000},
            ]
        },
    }
    monkeypatch.setattr(
        moomoo,
        "account_funds",
        lambda account_id: moomoo.CliResult(args=[], ok=True, payload=payload, stderr="", duration_ms=1),
    )
    snapshot = accounts.funds_snapshot()
    assert snapshot["total_asset"] == 100_000.0
    assert snapshot["account_id"] == settings.account_id


def test_snapshot_as_of_ignores_a_future_bar():
    from datetime import datetime

    bars = synthetic_bars()
    last_ts = int(bars["ts"].iloc[-1])
    future = bars.iloc[[-1]].copy()
    future["ts"] = int(datetime(2026, 12, 1, 10, 0, tzinfo=NY).timestamp())
    future["close"] = 999.0
    future["volume"] = 0.0
    frame = pd.concat([bars, future], ignore_index=True)

    as_of = datetime.fromtimestamp(last_ts + 60, tz=NY)
    snap = strat.latest_snapshot(frame, strat.Params(), "SPY", as_of=as_of)
    assert snap["status"] == "ready"
    assert snap["ts"] == last_ts
    assert snap["close"] != 999.0

    naive = strat.latest_snapshot(frame, strat.Params(), "SPY")
    assert naive["ts"] == future["ts"].iloc[0], "without as_of the caller opts into raw cached bars"
