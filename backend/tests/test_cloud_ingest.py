from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app import market_intelligence as mi
from app.db import init_db, session
from app.market_intelligence import _local_band as real_local_band

NY = ZoneInfo("America/New_York")
BAR_ET = datetime(2026, 11, 17, 12, 0, tzinfo=NY)
BAR_TS = int(BAR_ET.timestamp())
ANCHOR_TS = BAR_TS + 90
ANCHOR_ISO = datetime.fromtimestamp(ANCHOR_TS, tz=timezone.utc).isoformat()
LOCAL_BAND = {"close": 739.9, "band_upper": 735.0, "band_lower": 720.0, "vwap": 730.0, "sigma": 0.01}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    with session() as conn:
        conn.execute("DELETE FROM agent_runs WHERE agent=?", (mi.AGENT,))
        conn.execute("DELETE FROM decisions WHERE actor=?", (mi.AGENT,))


@pytest.fixture(autouse=True)
def local_band(monkeypatch):
    monkeypatch.setattr(mi, "_local_band", lambda symbol, bar_ts: dict(LOCAL_BAND))


def _payload(**overrides) -> dict:
    base = {
        "run_ts": ANCHOR_TS,
        "session_id": "sess_test_cloud",
        "session_finished_at": ANCHOR_ISO,
        "credits": 1.11,
        "status": "completed",
        "summary": "one proposal from a fresh 30m bar",
        "bars": {"SPY": {"time_key": "2026-11-17 12:00:00", "close": 739.9}},
        "proposals": [
            {
                "symbol": "SPY",
                "side": "long",
                "strategy": "A",
                "price": 739.9,
                "rationale": "close above upper band",
                "confidence": "medium",
            }
        ],
        "stale": [],
        "errors": [],
    }
    base.update(overrides)
    return base


def test_cloud_run_is_persisted_with_source_and_no_orders():
    result = mi.ingest_cloud(_payload())
    assert result["status"] == "ingested"
    assert result["source"] == "qca-pull"
    assert result["run_id"] == f"cloud_mi_{ANCHOR_TS}"
    with session() as conn:
        run = conn.execute("SELECT * FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
        decision = conn.execute("SELECT * FROM decisions WHERE kind=?", (mi.CLOUD_DECISION_KIND,)).fetchone()
        orders = conn.execute("SELECT COUNT(*) AS n FROM paper_orders").fetchone()
        fills = conn.execute("SELECT COUNT(*) AS n FROM execution_fills").fetchone()
    assert run["source"] == "qca-pull"
    assert run["session_id"] == "sess_test_cloud"
    assert run["credits"] == pytest.approx(1.11)
    assert decision["summary"] == "one proposal from a fresh 30m bar"
    assert orders["n"] == 0
    assert fills["n"] == 0


def test_cloud_ingest_is_idempotent():
    first = mi.ingest_cloud(_payload())
    second = mi.ingest_cloud(_payload(summary="replayed"))
    assert first["status"] == "ingested"
    assert second["status"] == "duplicate"
    with session() as conn:
        runs = conn.execute("SELECT COUNT(*) AS n FROM agent_runs WHERE id=?", (first["run_id"],)).fetchone()
        decisions = conn.execute("SELECT COUNT(*) AS n FROM decisions WHERE kind=?", (mi.CLOUD_DECISION_KIND,)).fetchone()
    assert runs["n"] == 1
    assert decisions["n"] == 1


def test_agent_reported_age_is_ignored_and_recomputed():
    payload = _payload()
    payload["proposals"][0]["data_age_seconds"] = 5  # claim: fresh
    payload["bars"]["SPY"] = {"time_key": "2026-11-17 10:00:00", "close": 739.9}  # bar is 2h old
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 0
    assert result["rejected"] == 1
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert '"reason": "stale"' in row["meta_json"]
    assert '"age_seconds": 7290' in row["meta_json"]


def test_fresh_bar_records_computed_age_and_reported_drift():
    payload = _payload()
    payload["proposals"][0]["data_age_seconds"] = 300
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 1
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert '"data_age_seconds": 90' in row["meta_json"]
    assert '"reported_age_seconds": 300' in row["meta_json"]
    assert "agent reported 300s; recomputed 90s" in row["meta_json"]


def test_missing_bar_time_is_rejected():
    payload = _payload(bars={})
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 0
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert "missing_bar_time" in row["meta_json"]


def test_malformed_bar_time_is_rejected():
    payload = _payload(bars={"SPY": {"time_key": "17/11/2026 12:00", "close": 739.9}})
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 0
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert "malformed_bar_time" in row["meta_json"]


def test_future_dated_bar_is_rejected():
    payload = _payload(bars={"SPY": {"time_key": "2026-11-17 13:00:00", "close": 739.9}})
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 0
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert "future_dated" in row["meta_json"]


def test_misaligned_bar_is_rejected():
    payload = _payload(bars={"SPY": {"time_key": "2026-11-17 12:15:00", "close": 739.9}})
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 0
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert "misaligned_bar" in row["meta_json"]


def test_millisecond_time_key_is_accepted():
    payload = _payload(bars={"SPY": {"time_key": BAR_TS * 1000, "close": 739.9}})
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 1


def test_non_strategy_a_proposal_is_not_actionable():
    payload = _payload()
    payload["proposals"][0]["strategy"] = "B"
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 0
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert "strategy_not_actionable" in row["meta_json"]


def test_band_inconsistent_proposal_is_rejected():
    payload = _payload()
    payload["proposals"][0].update({"band_upper": 800.0, "band_lower": 700.0})  # long but below upper
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 0
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert "band_inconsistent" in row["meta_json"]


def test_cloud_proposal_must_agree_with_local_strategy(monkeypatch):
    monkeypatch.setattr(mi, "_local_band", lambda symbol, bar_ts: {**LOCAL_BAND, "band_upper": 745.0})
    result = mi.ingest_cloud(_payload())
    assert result["proposals"] == 0
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert "strategy_disagrees" in row["meta_json"]


def test_missing_local_bar_fails_closed(monkeypatch):
    monkeypatch.setattr(mi, "_local_band", lambda symbol, bar_ts: None)
    result = mi.ingest_cloud(_payload())
    assert result["proposals"] == 0
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert "local_bar_unavailable" in row["meta_json"]


def test_cloud_band_mismatch_is_rejected():
    payload = _payload()
    payload["proposals"][0]["band_upper"] = 725.0
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 0
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert "band_mismatch" in row["meta_json"]


def test_cloud_price_mismatch_is_rejected():
    payload = _payload()
    payload["proposals"][0]["price"] = 760.0
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 0
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert "price_mismatch" in row["meta_json"]


def test_verified_proposal_records_local_bands():
    result = mi.ingest_cloud(_payload())
    assert result["proposals"] == 1
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert '"band_check": "verified_against_local"' in row["meta_json"]
    assert '"local_band_upper": 735.0' in row["meta_json"]


def test_local_band_returns_none_without_local_rows(monkeypatch):
    import pandas as pd

    monkeypatch.setattr(mi, "_local_band", real_local_band)
    monkeypatch.setattr(mi.market_data, "load_bars", lambda symbol, timeframe: pd.DataFrame())
    assert mi._local_band("SPY", BAR_TS) is None


def test_cloud_proposal_drops_routing_fields():
    payload = _payload()
    payload["proposals"][0].update({"qty": 500, "order_type": "market", "acc_id": "5829922"})
    result = mi.ingest_cloud(payload)
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    stored = row["meta_json"]
    assert '"qty"' not in stored
    assert '"acc_id"' not in stored
    assert '"status": "proposed_not_routed"' in stored


def test_unknown_symbol_is_rejected():
    payload = _payload()
    payload["proposals"][0]["symbol"] = "TSLA"
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 0
    assert result["rejected"] == 1


def test_run_ts_is_required():
    with pytest.raises(ValueError):
        mi.ingest_cloud({"proposals": []})


def test_platform_event_time_is_required():
    with pytest.raises(ValueError, match="session_finished_at"):
        mi.ingest_cloud({"run_ts": ANCHOR_TS, "proposals": []})


def test_platform_event_time_overrides_cloud_claim():
    payload = _payload(run_ts="2026-11-17T14:00:00Z", session_finished_at=ANCHOR_ISO)
    result = mi.ingest_cloud(payload)
    assert result["run_id"] == f"cloud_mi_{ANCHOR_TS}"
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert "differs from platform event time" in row["meta_json"]


def test_latest_returns_cloud_run_after_ingest():
    mi.ingest_cloud(_payload())
    latest = mi.latest()
    assert latest is not None
    assert latest["source"] == "qca-pull"
    assert latest["session_id"] == "sess_test_cloud"
    assert len(latest["proposals"]) == 1
    assert latest["proposals"][0]["status"] == "proposed_not_routed"
