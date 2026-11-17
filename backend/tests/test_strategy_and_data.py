from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from app import accounts, market_data, moomoo, strategy_noise_band as strat

NY = ZoneInfo("America/New_York")
# Bar timestamps are slot *end* times in ET: the 09:30 slot is labelled 10:00 and the
# 15:30 slot is labelled 16:00, the regular session close.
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


def _session_bars(day: date, tods: list[str], closes: list[float], open_: float = 100.0) -> pd.DataFrame:
    rows = []
    for tod, close in zip(tods, closes):
        hour, minute = map(int, tod.split(":"))
        ts = int(pd.Timestamp(day.year, day.month, day.day, hour, minute, tz=NY).timestamp())
        rows.append(
            {
                "ts": ts,
                "open": open_,
                "high": max(open_, close) + 0.01,
                "low": min(open_, close) - 0.01,
                "close": close,
                "volume": 1_000_000.0,
                "turnover": 0.0,
            }
        )
    return pd.DataFrame(rows)


def test_in_progress_session_is_not_the_last_bar():
    bars = pd.concat(
        [synthetic_bars(), _session_bars(date(2026, 10, 1), TODS[:5], [100.0, 100.0, 100.0, 100.0, 110.0])],
        ignore_index=True,
    )
    as_of = datetime(2026, 10, 1, 12, 1, tzinfo=NY)
    snap = strat.latest_snapshot(bars, strat.Params(), "SPY", as_of=as_of)

    assert snap["ts"] == int(pd.Timestamp(2026, 10, 1, 12, 0, tz=NY).timestamp())
    assert snap["tod"] == "12:00"
    assert snap["location"] == "above_band"
    assert snap["implied_signal"] == "long", "an in-progress bar outside the band must not be forced flat"
    assert snap["is_last_bar"] is False


def test_only_the_calendar_close_bar_is_last_including_early_closes():
    bars = synthetic_bars()
    frame = strat.build_features(bars, strat.Params())
    newest = frame[frame["session"] == frame["session"].max()]
    assert list(newest.loc[newest["is_last_bar"], "tod"]) == ["16:00"]

    early = pd.concat(
        [
            bars,
            _session_bars(date(2026, 11, 25), TODS, [100.0] * len(TODS)),
            _session_bars(date(2026, 11, 27), TODS[:7], [100.0] * 7),
        ],
        ignore_index=True,
    )
    features = strat.build_features(early, strat.Params())
    thanksgiving_eve = features[features["session"] == date(2026, 11, 25)]
    assert list(thanksgiving_eve.loc[thanksgiving_eve["is_last_bar"], "tod"]) == ["16:00"]
    early_close = features[features["session"] == date(2026, 11, 27)]
    assert list(early_close.loc[early_close["is_last_bar"], "tod"]) == ["13:00"]
    assert early_close["is_last_bar"].sum() == 1


def test_complete_sessions_keep_the_old_bar_count_labelling():
    bars = synthetic_bars()
    frame = strat.build_features(bars, strat.Params())
    newest_per_session = frame["ts"] == frame.groupby("session")["ts"].transform("max")
    pd.testing.assert_series_equal(frame["is_last_bar"], newest_per_session, check_names=False)

    result = strat.run_backtest(bars, strat.Params())
    last_bar = pd.to_datetime(result["diagnostics"]["last_bar"], unit="s", utc=True).tz_convert(NY)
    assert last_bar.strftime("%H:%M") == "16:00"


def test_features_for_a_bar_do_not_change_when_later_bars_exist():
    bars = synthetic_bars()
    full = strat.build_features(bars, strat.Params())
    sessions = sorted(full["session"].unique())
    cutoff = full[(full["session"] == sessions[16]) & (full["tod"] == "12:00")].iloc[0]
    assert pd.notna(cutoff["session_vol"])

    truncated = strat.build_features(bars[bars["ts"] <= cutoff["ts"]], strat.Params())
    row = truncated[truncated["ts"] == cutoff["ts"]].iloc[0]

    for column in ("session", "tod", "close"):
        assert row[column] == cutoff[column]
    for column in ("session_open", "prev_session_close", "sigma", "band_upper", "band_lower", "vwap", "session_vol"):
        same = (pd.isna(row[column]) and pd.isna(cutoff[column])) or np.isclose(row[column], cutoff[column])
        assert same, f"{column} changed when later bars were hidden"
    assert bool(row["is_last_bar"]) is bool(cutoff["is_last_bar"]) is False


def _daily_bars(days: list[date], closes: list[float]) -> pd.DataFrame:
    rows = []
    for day, close in zip(days, closes):
        ts = int(pd.Timestamp(day.year, day.month, day.day, 16, 0, tz=NY).timestamp())
        rows.append({"ts": ts, "open": close, "high": close, "low": close, "close": close, "volume": 1_000_000.0, "turnover": 0.0})
    return pd.DataFrame(rows)


def test_strategy_a_never_reads_the_in_progress_daily_bar(monkeypatch):
    from app import backtests

    day = date(2026, 10, 1)
    bars30 = pd.concat([synthetic_bars(), _session_bars(day, TODS[:5], [100.0] * 5)], ignore_index=True)
    prior_days = _weekdays(date(2026, 9, 1), 20)
    completed_daily = _daily_bars(prior_days, [100.0 + idx for idx in range(len(prior_days))])
    # The importer stores today's 1d bar stamped at the 16:00 close, a future timestamp while RTH runs.
    today_close_ts = int(pd.Timestamp(day.year, day.month, day.day, 16, 0, tz=NY).timestamp())
    with_partial = pd.concat([completed_daily, _daily_bars([day], [999.0])], ignore_index=True)
    assert today_close_ts > int(bars30["ts"].max())

    window = backtests._daily_window(with_partial, int(bars30["ts"].min()), int(bars30["ts"].max()))
    assert today_close_ts not in set(window["ts"]), "a future-stamped daily bar must fall outside the backtest window"

    feeds = {"daily": completed_daily}
    monkeypatch.setattr(
        backtests.market_data,
        "load_bars",
        lambda symbol, timeframe: bars30.copy() if timeframe == "30m" else feeds["daily"].copy(),
    )
    monkeypatch.setattr(backtests, "_persist", lambda *args, **kwargs: None)

    clean = backtests.run_single("SPY", strat.Params())
    feeds["daily"] = with_partial
    poisoned = backtests.run_single("SPY", strat.Params())

    benchmark_keys = {"buy_hold", "benchmarks", "excess_vs_buy_hold", "excess_vs_matched_risk"}
    assert {k: v for k, v in poisoned["metrics"].items() if k not in benchmark_keys} == {
        k: v for k, v in clean["metrics"].items() if k not in benchmark_keys
    }
    assert poisoned["metrics"]["buy_hold"]["total_return"] == clean["metrics"]["buy_hold"]["total_return"]
    assert poisoned["diagnostics"]["bars_used"] == clean["diagnostics"]["bars_used"]
