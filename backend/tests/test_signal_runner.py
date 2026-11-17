from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import signal_runner
from app.db import init_db, session
from app.strategy_noise_band import latest_snapshot as real_latest_snapshot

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
        conn.execute("DELETE FROM system_state WHERE key='signal_runner.last_refresh'")
    monkeypatch.setattr(signal_runner, "LOCK_PATH", signal_runner.LOCK_PATH.with_name(".pytest_signal.lock"))
    signal_runner.LOCK_PATH.unlink(missing_ok=True)

    def bars(symbol: str, timeframe: str):
        import pandas as pd

        return pd.DataFrame([{"ts": BAR_TS, "close": 100.0}])

    monkeypatch.setattr(signal_runner.market_data, "load_bars", bars)

    def snapshot(frame, _params, symbol: str, **kwargs) -> dict:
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
    first = signal_runner.run_once(now=NOW, symbols=["SPY", "QQQ"], refresh=False)
    assert first["status"] == "completed"
    assert first["signals_recorded"] == 2
    assert first["actionable"] is True
    assert first["execution"].startswith("disabled")
    runs = _runs()
    assert len(runs) == 1 and runs[0]["status"] == "completed"

    second = signal_runner.run_once(now=NOW + timedelta(minutes=2), symbols=["SPY", "QQQ"], refresh=False)
    assert second["status"] == "duplicate"
    assert _signal_count() == 2
    assert len(_runs()) == 1


def test_new_bar_starts_a_new_run(monkeypatch: pytest.MonkeyPatch) -> None:
    signal_runner.run_once(now=NOW, symbols=["SPY"], refresh=False)
    later_ts = BAR_TS + 1800

    def later_bars(symbol: str, timeframe: str):
        import pandas as pd

        return pd.DataFrame([{"ts": later_ts, "close": 100.0}])

    monkeypatch.setattr(signal_runner.market_data, "load_bars", later_bars)
    out = signal_runner.run_once(now=NOW + timedelta(minutes=30), symbols=["SPY"], refresh=False)
    assert out["status"] == "completed"
    assert out["run_id"] == f"signal_A_{later_ts}"
    assert len(_runs()) == 2


def test_closed_market_is_skipped_without_signals() -> None:
    saturday = datetime(2026, 11, 21, 11, 0, tzinfo=NY)
    out = signal_runner.run_once(now=saturday, symbols=["SPY"], refresh=False)
    assert out["status"] == "skipped"
    assert out["reason"] == "market closed"
    assert _signal_count() == 0
    again = signal_runner.run_once(now=saturday + timedelta(minutes=30), symbols=["SPY"], refresh=False)
    assert again["status"] == "duplicate"


def test_stale_bars_are_reported_without_recording_a_signal() -> None:
    old = datetime(2026, 11, 17, 14, 0, tzinfo=NY)
    out = signal_runner.run_once(now=old, symbols=["SPY"], refresh=False)
    assert out["status"] == "stale"
    assert out["stale"] == ["SPY"]
    assert out["actionable"] is False
    assert out["signals_recorded"] == 0
    assert out["symbols"][0]["fresh"] is False
    assert _signal_count() == 0
    assert _runs()[0]["status"] == "stale"


def test_refresh_pulls_bars_before_evaluation(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, int]] = []

    def fake_import(symbol: str, timeframe: str, max_pages: int = 8) -> int:
        calls.append((symbol, timeframe, max_pages))
        return 7

    monkeypatch.setattr(signal_runner.market_data, "import_intraday", fake_import)
    out = signal_runner.run_once(now=NOW, symbols=["SPY"])
    assert calls == [("SPY", "30m", signal_runner.REFRESH_PAGES)]
    assert out["refresh"]["status"] == "ok"
    assert out["refresh"]["rows"] == {"SPY": 7}
    assert out["status"] == "completed"


def test_refresh_failure_is_reported_and_cache_still_evaluated(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(symbol: str, timeframe: str, max_pages: int = 8) -> int:
        raise RuntimeError("cli unavailable")

    monkeypatch.setattr(signal_runner.market_data, "import_intraday", broken)
    out = signal_runner.run_once(now=NOW, symbols=["SPY"])
    assert out["refresh"]["status"] == "unavailable"
    assert "cli unavailable" in out["refresh"]["errors"]["SPY"]
    assert out["status"] == "completed"
    assert _runs()[0]["status"] == "completed"


def test_refresh_attempts_are_rate_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_import(symbol: str, timeframe: str, max_pages: int = 8) -> int:
        calls.append(symbol)
        return 1

    monkeypatch.setattr(signal_runner.market_data, "import_intraday", fake_import)
    first = signal_runner._refresh_bars(["SPY"], NOW)
    second = signal_runner._refresh_bars(["SPY"], NOW + timedelta(seconds=5))
    later = signal_runner._refresh_bars(["SPY"], NOW + timedelta(minutes=2))
    assert first["status"] == "ok" and second["status"] == "cooldown" and later["status"] == "ok"
    assert calls == ["SPY", "SPY"]


def test_lock_prevents_overlapping_runs() -> None:
    signal_runner.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    signal_runner.LOCK_PATH.write_text("other-process")
    try:
        out = signal_runner.run_once(now=NOW, symbols=["SPY"], refresh=False)
    finally:
        signal_runner.LOCK_PATH.unlink(missing_ok=True)
    assert out["status"] == "locked"
    assert _runs() == []


def test_missing_bars_fail_without_fabricating_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    import pandas as pd

    monkeypatch.setattr(signal_runner.market_data, "load_bars", lambda symbol, timeframe: pd.DataFrame())
    out = signal_runner.run_once(now=NOW, symbols=["SPY"], refresh=False)
    assert out["status"] == "failed"
    assert out["signals_recorded"] == 0
    assert out["actionable"] is False
    assert _signal_count() == 0
    assert _runs()[0]["status"] == "failed"


def test_future_placeholder_bar_is_not_evaluated(monkeypatch: pytest.MonkeyPatch) -> None:
    """moomoo can return a zero-volume bar labelled for a slot that has not opened."""
    from datetime import date, timedelta as td

    import pandas as pd

    from tests.test_strategy_and_data import synthetic_bars

    frame = synthetic_bars()
    last_ts = int(frame["ts"].iloc[-1])
    placeholder = frame.iloc[[-1]].copy()
    placeholder["ts"] = int(NOW.timestamp()) + 1800
    placeholder["close"] = 999.0
    placeholder["volume"] = 0.0
    frame = pd.concat([frame, placeholder], ignore_index=True)

    monkeypatch.setattr(signal_runner.market_data, "load_bars", lambda symbol, timeframe: frame)
    monkeypatch.setattr(signal_runner.strat, "latest_snapshot", real_latest_snapshot)

    snap = signal_runner._snapshot("SPY", NOW)
    assert snap["ts"] == last_ts
    assert snap["close"] != 999.0

    out = signal_runner.run_once(now=NOW, symbols=["SPY"], refresh=False)
    assert out["run_id"] == f"signal_A_{last_ts}"
    assert out["symbols"][0]["ts"] == last_ts
    assert all(sig.get("bar_ts") != int(NOW.timestamp()) + 1800 for sig in out["symbols"])


def test_lock_path_sits_next_to_database(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "state" / "trading.db"
    result = subprocess.run(
        [sys.executable, "-c", "from app.signal_runner import LOCK_PATH; print(LOCK_PATH)"],
        cwd=backend_dir,
        env={**os.environ, "TRADING_DB_PATH": str(db_path)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert Path(result.stdout.strip()) == db_path.parent / ".signal_runner.lock"
