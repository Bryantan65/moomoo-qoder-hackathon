from __future__ import annotations

import pytest

from app import market_intelligence as mi
from app.db import init_db, session

RUN_TS = 1794900000  # 2026-11-17T17:20:00Z
BAR_KEY = "2026-11-17 12:00:00"


@pytest.fixture(autouse=True)
def clean():
    init_db()
    with session() as conn:
        conn.execute("DELETE FROM agent_runs WHERE agent=?", (mi.AGENT,))
        conn.execute("DELETE FROM decisions WHERE actor=?", (mi.AGENT,))


def _payload(**overrides) -> dict:
    base = {
        "run_ts": RUN_TS,
        "session_id": "sess_test_cloud",
        "credits": 1.11,
        "status": "completed",
        "summary": "one proposal from a fresh 30m bar",
        "bars": {"SPY": {"time_key": BAR_KEY, "close": 739.9, "age_seconds": 90}},
        "proposals": [
            {
                "symbol": "SPY",
                "side": "long",
                "strategy": "A",
                "price": 739.9,
                "data_age_seconds": 90,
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
    assert result["run_id"] == f"cloud_mi_{RUN_TS}"
    with session() as conn:
        run = conn.execute("SELECT * FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
        decision = conn.execute(
            "SELECT * FROM decisions WHERE kind=?", (mi.CLOUD_DECISION_KIND,)
        ).fetchone()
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
        decisions = conn.execute(
            "SELECT COUNT(*) AS n FROM decisions WHERE kind=?", (mi.CLOUD_DECISION_KIND,)
        ).fetchone()
    assert runs["n"] == 1
    assert decisions["n"] == 1


def test_cloud_stale_proposal_is_rejected_not_relabelled():
    payload = _payload()
    payload["proposals"][0]["data_age_seconds"] = 7200
    result = mi.ingest_cloud(payload)
    assert result["proposals"] == 0
    assert result["rejected"] == 1
    with session() as conn:
        row = conn.execute("SELECT meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert '"reason": "stale"' in row["meta_json"]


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


def test_platform_event_time_overrides_cloud_claim():
    payload = _payload(run_ts="2026-11-17T14:00:00Z", session_finished_at="2026-11-17T12:57:48Z")
    result = mi.ingest_cloud(payload)
    assert result["run_id"] == "cloud_mi_1794920268"
    with session() as conn:
        row = conn.execute("SELECT started_at, meta_json FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()
    assert row["started_at"].startswith("2026-11-17T12:57:48")
    assert "differs from platform event time" in row["meta_json"]


def test_latest_returns_cloud_run_after_ingest():
    mi.ingest_cloud(_payload())
    latest = mi.latest()
    assert latest is not None
    assert latest["source"] == "qca-pull"
    assert latest["session_id"] == "sess_test_cloud"
    assert len(latest["proposals"]) == 1
    assert latest["proposals"][0]["status"] == "proposed_not_routed"
