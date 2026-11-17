from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import signal_runner
from app.db import init_db, session

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 17, 11, 0, tzinfo=NY)  # Tuesday, regular session
BAR_TS = int(NOW.timestamp()) - 600


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch):
    init_db()
    with session() as conn:
        conn.execute("DELETE FROM signals WHERE meta_json LIKE '%\"signal-runner\"%'")
        conn.execute("DELETE FROM agent_runs WHERE source='signal-runner'")
        conn.execute("DELETE FROM decisions WHERE actor='signal-runner'")
    monkeypatch.setattr(signal_runner, "LOCK_PATH", signal_runner.LOCK_PATH.with_name(".pytest_signal.lock"))
    signal_runner.LOCK_PATH.unlink(missing_ok=True)

    def bars(symbol: str, timeframe: str):
        import pandas as pd

        return pd.DataFrame([{"ts": BAR_TS, "close": 100.0}])

    monkeypatch.setattr(signal_runner.market_data, "load_bars", bars)

    def snapshot(frame, _params, symbol: str) -> dict:
        ts = int(frame["ts"].iloc[-1]) if len(frame) else BAR_TS
        return {
            "symbol": symbol,
            "status": "ready",
            "ts": ts,
            "session": "2026-11-17",
            "tod": "11:00",
            "close": 100.0,
            "band_upper": 101.0,
            "band_lower": 99.0,
            "vwap": 100.0,
            "sigma": 0.005,
            "location": "inside_band",
            "implied_signal": "flat",
            "is_last_bar": False,
        }

    monkeypatch.setattr(signal_runner.strat, "latest_snapshot", snapshot)
    yield
    signal_runner.LOCK_PATH.unlink(missing_ok=True)


def _runs() -> list[dict]:
    with session() as conn:
        rows = conn.execute("SELECT * FROM agent_runs WHERE source='signal-runner'").fetchall()
    return [dict(row) for row in rows]


def _signal_count() -> int:
    with session() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM signals WHERE meta_json LIKE '%\"signal-runner\"%'"
        ).fetchone()[0]


def test_one_run_per_bar_and_no_duplicate_processing() -> None:
    first = signal_runner.run_once(now=NOW, symbols=["SPY", "QQQ"])
    assert first["status"] == "completed"
    assert first["new_signals"] == 2
    assert first["execution"].startswith("disabled")
    runs = _runs()
    assert len(runs) == 1 and runs[0]["status"] == "completed"

    second = signal_runner.run_once(now=NOW + timedelta(minutes=2), symbols=["SPY", "QQQ"])
    assert second["status"] == "duplicate"
    assert _signal_count() == 2
    assert len(_runs()) == 1


def test_new_bar_starts_a_new_run(monkeypatch: pytest.MonkeyPatch) -> None:
    signal_runner.run_once(now=NOW, symbols=["SPY"])
    later_ts = BAR_TS + 1800

    def later_bars(symbol: str, timeframe: str):
        import pandas as pd

        return pd.DataFrame([{"ts": later_ts, "close": 100.0}])

    monkeypatch.setattr(signal_runner.market_data, "load_bars", later_bars)
    out = signal_runner.run_once(now=NOW + timedelta(minutes=30), symbols=["SPY"])
    assert out["status"] == "completed"
    assert out["run_id"] == f"signal_A_{later_ts}"
    assert len(_runs()) == 2


def test_closed_market_is_skipped_without_signals() -> None:
    saturday = datetime(2026, 11, 21, 11, 0, tzinfo=NY)
    out = signal_runner.run_once(now=saturday, symbols=["SPY"])
    assert out["status"] == "skipped"
    assert out["reason"] == "market closed"
    assert _signal_count() == 0
    again = signal_runner.run_once(now=saturday + timedelta(minutes=30), symbols=["SPY"])
    assert again["status"] == "duplicate"


def test_stale_bars_are_flagged_not_hidden() -> None:
    old = datetime(2026, 11, 17, 14, 0, tzinfo=NY)
    out = signal_runner.run_once(now=old, symbols=["SPY"])
    assert out["status"] == "completed"
    assert out["stale"] == ["SPY"]
    assert out["symbols"][0]["fresh"] is False


def test_lock_prevents_overlapping_runs() -> None:
    signal_runner.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    signal_runner.LOCK_PATH.write_text("other-process")
    try:
        out = signal_runner.run_once(now=NOW, symbols=["SPY"])
    finally:
        signal_runner.LOCK_PATH.unlink(missing_ok=True)
    assert out["status"] == "locked"
    assert _runs() == []


def test_missing_bars_fail_without_fabricating_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    import pandas as pd

    monkeypatch.setattr(signal_runner.market_data, "load_bars", lambda symbol, timeframe: pd.DataFrame())
    out = signal_runner.run_once(now=NOW, symbols=["SPY"])
    assert out["status"] == "failed"
    assert out["new_signals"] == 0
    assert _signal_count() == 0
    assert _runs()[0]["status"] == "failed"
