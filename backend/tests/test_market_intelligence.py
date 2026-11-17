from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import market_intelligence as mi
from app.db import init_db, session

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 17, 11, 0, tzinfo=NY)
BAR_TS = int(NOW.timestamp()) - 300
GENERATED = NOW.isoformat()


def _snap(**overrides) -> dict:
    base = {
        "symbol": "SPY",
        "status": "ready",
        "ts": BAR_TS,
        "session": "2026-11-17",
        "tod": "10:30",
        "close": 101.0,
        "band_upper": 100.0,
        "band_lower": 98.0,
        "vwap": 100.4,
        "sigma": 0.004,
        "location": "above_band",
        "implied_signal": "long",
        "is_last_bar": False,
        "fresh": True,
        "bar_age_seconds": 120,
        "stale_limit_seconds": 2700,
    }
    base.update(overrides)
    return base


def test_proposal_keeps_strategy_attribution_and_evidence():
    proposals, rejected = mi.build_proposals([_snap()], GENERATED)
    assert rejected == []
    assert len(proposals) == 1
    p = proposals[0]
    assert p["strategy"] == "A"
    assert p["side"] == "long"
    assert p["status"] == "proposed_not_routed"
    assert p["bar_ts"] == BAR_TS
    assert p["edge_vs_band_pct"] == pytest.approx(1.0)
    assert p["data_age_seconds"] == 120
    assert "proposed_not_routed" in p["status"]


def test_stale_bar_is_rejected_not_relabelled():
    proposals, rejected = mi.build_proposals([_snap(fresh=False, bar_age_seconds=7200)], GENERATED)
    assert proposals == []
    assert rejected[0]["reason"] == "stale"
    assert rejected[0]["age_seconds"] == 7200


def test_flat_signal_produces_no_proposal():
    proposals, rejected = mi.build_proposals([_snap(implied_signal="flat", location="inside_band")], GENERATED)
    assert proposals == []
    assert rejected[0]["reason"] == "inside_band_or_session_close"


def test_short_only_when_mode_allows_it():
    proposals, _ = mi.build_proposals(
        [_snap(implied_signal="short", location="below_band", close=97.0)], GENERATED
    )
    assert proposals[0]["side"] == "short"


@pytest.fixture(autouse=True)
def clean(monkeypatch: pytest.MonkeyPatch):
    init_db()
    with session() as conn:
        conn.execute("DELETE FROM agent_runs WHERE agent=?", (mi.AGENT,))
        conn.execute("DELETE FROM decisions WHERE actor=?", (mi.AGENT,))
    monkeypatch.setattr(
        mi,
        "_news_context",
        lambda symbols: {"status": "skipped", "note": "test"},
    )
    monkeypatch.setattr(mi, "_strategy_c_shadow", lambda symbols: {"status": "skipped"})


def test_run_persists_once_per_bar_and_is_idempotent(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        mi.signal_runner,
        "run_once",
        lambda **_: {
            "status": "completed",
            "run_id": f"signal_A_{BAR_TS}",
            "signals_recorded": 1,
            "symbols": [_snap()],
            "session": {"phase": "open"},
            "refresh": {"status": "ok"},
        },
    )
    first = mi.run_once(now=NOW, include_news=False, include_strategy_c=False)
    assert first["status"] == "completed"
    assert first["run_id"] == f"mi_{BAR_TS}"
    assert len(first["proposals"]) == 1
    assert first["handoff"]["execution"].startswith("disabled")

    second = mi.run_once(now=NOW + timedelta(minutes=1), include_news=False, include_strategy_c=False)
    assert second["status"] == "duplicate"

    with session() as conn:
        runs = conn.execute("SELECT COUNT(*) AS n FROM agent_runs WHERE agent=?", (mi.AGENT,)).fetchone()
        decisions = conn.execute("SELECT COUNT(*) AS n FROM decisions WHERE actor=?", (mi.AGENT,)).fetchone()
        orders = conn.execute("SELECT COUNT(*) AS n FROM paper_orders").fetchone()
    assert runs["n"] == 1
    assert decisions["n"] == 1
    assert orders["n"] == 0


def test_stale_signal_run_records_no_proposal(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        mi.signal_runner,
        "run_once",
        lambda **_: {
            "status": "stale",
            "run_id": "signal_A_old",
            "symbols": [_snap(fresh=False)],
            "session": {"phase": "open"},
            "refresh": {"status": "ok"},
        },
    )
    result = mi.run_once(now=NOW, include_news=False, include_strategy_c=False)
    assert result["status"] == "stale"
    assert result["proposals"] == []
    assert result["rejected"][0]["reason"] == "stale"


def test_market_intelligence_never_imports_execution():
    import ast

    tree = ast.parse(open(mi.__file__, encoding="utf-8").read())
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
    assert not any(name == "execution" or name.endswith(".execution") for name in imported)
