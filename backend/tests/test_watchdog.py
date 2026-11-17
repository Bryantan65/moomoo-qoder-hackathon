from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app import watchdog
from app.db import init_db, session


def _insert_bar(symbol: str, timeframe: str, ts: int) -> None:
    with session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, ingested_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (symbol, timeframe, ts, 1, 1, 1, 1, 0, 0, "test", datetime.now(timezone.utc).isoformat()),
        )


def _clear_bars() -> None:
    init_db()
    with session() as conn:
        conn.execute("DELETE FROM bars")


def test_empty_cache_is_reported_as_no_data() -> None:
    _clear_bars()
    result = watchdog.data_health(now=datetime(2026, 11, 17, 11, 0, tzinfo=watchdog.NY))
    assert result["status"] == "no_data"
    assert result["streams"] == []


def test_stale_intraday_stream_during_rth() -> None:
    _clear_bars()
    now = datetime(2026, 11, 17, 11, 0, tzinfo=watchdog.NY)  # Tuesday, RTH
    _insert_bar("SPY", "30m", int((now - timedelta(hours=2)).timestamp()))
    result = watchdog.data_health(now=now)
    assert result["phase"] == "open"
    assert result["status"] == "stale"
    assert result["stale_streams"] == 1


def test_fresh_intraday_stream_is_ok() -> None:
    _clear_bars()
    now = datetime(2026, 11, 17, 11, 0, tzinfo=watchdog.NY)
    _insert_bar("QQQ", "30m", int((now - timedelta(minutes=10)).timestamp()))
    result = watchdog.data_health(now=now)
    qqq = next(row for row in result["streams"] if row["symbol"] == "QQQ")
    assert result["status"] == "ok"
    assert qqq["status"] == "ok"


def test_closed_market_is_not_flagged_stale() -> None:
    _clear_bars()
    saturday = datetime(2026, 11, 21, 12, 0, tzinfo=watchdog.NY)
    _insert_bar("IWM", "30m", int((saturday - timedelta(days=2)).timestamp()))
    result = watchdog.data_health(now=saturday)
    assert result["phase"] == "weekend"
    assert result["status"] == "ok"
