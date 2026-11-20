"""Every scout pick gets bars after the close so it can be scored, not only the picks the SIP gate let through."""
from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app import ai_agents, memory, signal_runner
from app.db import init_db, session

NY = ZoneInfo("America/New_York")
DAY = "2026-11-19"
AFTER_CLOSE = datetime(2026, 11, 19, 16, 1, tzinfo=NY)


@pytest.fixture(autouse=True)
def clean():
    init_db()

    def wipe():
        with session() as conn:
            ai_agents._ensure(conn)
            for table in ai_agents.SIP_TABLES.values():
                conn.execute(f"DELETE FROM {table}")
            conn.execute("DELETE FROM bars WHERE symbol IN ('PANW','WSM','BABA')")
            conn.execute("DELETE FROM risk_events WHERE rule='scout_bars_missing'")

    wipe()
    yield
    wipe()


def _run(table: str, run_id: str, tickers: list[str]) -> None:
    payload = {"candidates": [{"ticker": t, "direction_bias": "long", "confidence": 0.4} for t in tickers]}
    with session() as conn:
        conn.execute(f"INSERT INTO {table}(run_id, received_at, session_date, run_kind, payload_json, status) "
                     "VALUES (?,?,?,?,?,?)", (run_id, AFTER_CLOSE.isoformat(), DAY, "premarket", json.dumps(payload), "accepted"))


def _bar(symbol: str, close: float = 100.0) -> None:
    ts = int(datetime(2026, 11, 19, 10, 0, tzinfo=NY).timestamp())
    with session() as conn:
        conn.execute("INSERT OR REPLACE INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, "
                     "ingested_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (symbol, "30m", ts, 99.0, close, 99.0, close, 1000, 0, "test-scout", AFTER_CLOSE.isoformat()))


def test_unscored_picks_cover_both_arms_and_skip_scored_ones():
    _run("stocks_in_play_runs", "live-1", ["PANW", "WSM"])
    _run("stocks_in_play_shadow_runs", "shadow-1", ["BABA", "PANW"])
    _bar("WSM")
    assert memory.unscored_picks(14, through=DAY) == ["BABA", "PANW"]


def test_post_close_fetch_scores_every_pick_and_warns_on_the_rest(monkeypatch):
    _run("stocks_in_play_runs", "live-1", ["PANW", "WSM"])
    calls = []

    def fake_import(symbol, timeframe, max_pages=8):
        calls.append((symbol, max_pages))
        if symbol == "PANW":
            _bar("PANW")
            return 1
        return 0                                   # WSM: the source returned nothing

    monkeypatch.setattr(signal_runner.market_data, "import_intraday", fake_import)
    out = signal_runner._refresh_scout_outcome_bars(AFTER_CLOSE)
    assert calls == [("PANW", 1), ("WSM", 1)]
    assert out["still_unscored"] == ["WSM"] and out["status"] == "partial"
    assert memory._session_move("PANW", DAY)["bars"] == 1
    with session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM risk_events WHERE rule='scout_bars_missing'").fetchone()[0] == 1


def test_no_fetch_during_the_session(monkeypatch):
    _run("stocks_in_play_runs", "live-1", ["PANW"])
    monkeypatch.setattr(signal_runner.market_data, "import_intraday", lambda *a, **k: pytest.fail("fetched intraday"))
    assert signal_runner._refresh_scout_outcome_bars(datetime(2026, 11, 19, 11, 1, tzinfo=NY))["status"] == "skipped"
