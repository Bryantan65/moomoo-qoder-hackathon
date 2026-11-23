"""Qoder polish: run ledger, learning chain, dream replay, unfilled-report price, regime-blocked record."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app import dream, execution, learning, qoder_ledger
from app.db import init_db, session

from test_execution_api import (  # noqa: F401
    _agent_state as _api_state,
    _dispatch_via_api,
    _enable_ticket_delivery,
    _seed_bar,
    client,
    fixed_trading_clock,
)
from test_sleeves import NY, _bar30


@pytest.fixture(autouse=True)
def _clean():
    init_db()
    yield
    with session() as conn:
        conn.execute("DELETE FROM agent_runs WHERE source=?", (qoder_ledger.SOURCE,))
        conn.execute("DELETE FROM system_state WHERE key LIKE 'regime.blocked.%' OR key='qoder_ledger.last'")


def _sess(i: int, credits: float, name: str = "Paper Execution Agent", status: str = "idle", **extra) -> dict:
    return {"id": f"sess_{i:04d}", "status": status, "title": f"run {i}", "created_at": f"2026-11-2{i % 3}T15:03:00Z",
            "updated_at": f"2026-11-2{i % 3}T15:05:00Z", "deployment_id": "dep_x" if i % 2 else None,
            "agent": {"id": "agent_x", "name": name, "version": 8},
            "usage": {"total_credits": credits, "model_credits": credits - 0.1, "sandbox_runtime_credits": 0.1},
            "environment_variables": {"SECRET": "never-store-me"}, "resources": [{"x": "y"}], **extra}


def test_ledger_row_keeps_only_whitelisted_metadata():
    row = qoder_ledger.row_for(_sess(1, 12.5))
    assert row["credits"] == 12.5 and row["role"] == "execution" and row["agent"] == "paper-execution-agent"
    blob = json.dumps(row)
    assert "never-store-me" not in blob and "SECRET" not in blob and "resources" not in blob
    assert qoder_ledger.row_for({"id": "not-a-session"}) is None


def test_ledger_pages_upserts_and_summarises():
    pages = {None: {"data": [_sess(i, 1.0) for i in range(3)], "has_more": True, "last_id": "sess_0002"},
             "sess_0002": {"data": [_sess(3, 2.0, name="Desk Advisor")], "has_more": False}}

    def call(path: str) -> dict:
        after = path.split("after_id=")[1] if "after_id=" in path else None
        return pages[after]

    first = qoder_ledger.sync(call)
    assert first["status"] == "ok" and first["sessions"] == 4 and first["inserted"] == 4
    pages[None]["data"][0]["usage"]["total_credits"] = 5.0                 # a running session finished: credits update
    again = qoder_ledger.sync(call)
    assert again["inserted"] == 0 and again["updated"] == 4
    view = qoder_ledger.summary()
    assert view["totals"]["runs"] == 4 and view["totals"]["credits"] == pytest.approx(9.0)
    agents = {a["agent"]: a for a in view["by_agent"]}
    assert agents["Desk Advisor"]["runs"] == 1 and agents["Paper Execution Agent"]["credits"] == pytest.approx(7.0)


def test_ledger_failure_reports_the_error_type_only():
    def call(path: str) -> dict:
        raise ValueError("Invalid header value b'Bearer pt-secret'")

    result = qoder_ledger.sync(call)
    assert result == {**result, "status": "error", "error": "ValueError"}
    assert "pt-secret" not in json.dumps(result)


def test_unfilled_report_with_zero_price_is_accepted_but_a_zero_price_fill_is_not(client, monkeypatch):
    _api_state(client)
    _enable_ticket_delivery(monkeypatch)
    _seed_bar("QQQ", 500.0)
    client.post("/api/execution/submit", json={"symbol": "QQQ", "side": "buy", "qty": 2, "price": 500.0,
                                               "idempotency": "zero-price-1"})
    _dispatch_via_api(client, "zero-price-1")
    ok = client.post("/api/execution/report", json={"idempotency": "zero-price-1", "status": "submitted",
                                                    "broker_order_id": "SIM-9", "filled_qty": 0, "avg_price": 0})
    assert ok.status_code == 200, ok.text
    bad = client.post("/api/execution/report", json={"idempotency": "zero-price-1", "status": "filled",
                                                     "broker_order_id": "SIM-9", "filled_qty": 2, "avg_price": 0})
    assert bad.status_code == 422


def test_dream_exit_replay_uses_stored_fills_and_the_latest_completed_bar():
    now = datetime(2026, 11, 23, 15, 0, tzinfo=NY)
    _bar30("ANT", now.replace(hour=14, minute=30), 95.0)
    _bar30("ANT", now.replace(hour=15, minute=30), 999.0)                   # not completed at `now`: never used
    with session() as conn:
        conn.execute("INSERT INTO paper_orders(idempotency, strategy, symbol, side, qty, order_type, status, request_json, "
                     "created_at, updated_at, filled_qty, avg_fill_price) VALUES ('OWNER-sell-ANT-1','OWNER','ANT','sell',"
                     "69,'market','filled','{}',?,?,69,88.97)", (now.isoformat(), (now - timedelta(hours=4)).isoformat()))
    try:
        rows = [e for e in dream.exits(now.astimezone(timezone.utc)) if e["symbol"] == "ANT"]
        assert rows and rows[0]["latest"] == 95.0
        assert rows[0]["holding_instead"] == pytest.approx(69 * (95.0 - 88.97), abs=0.01)
        assert "holding" in dream.markdown(dream.compute(now.astimezone(timezone.utc)))
    finally:
        with session() as conn:
            conn.execute("DELETE FROM paper_orders WHERE idempotency='OWNER-sell-ANT-1'")


def test_dream_blocked_entries_are_replayed_against_the_latest_price():
    now = datetime(2026, 11, 24, 15, 0, tzinfo=NY)
    dream.record_blocked("2026-11-23", [{"symbol": "XLF", "close": 50.0, "dollars": 10000.0, "kind": "entry",
                                         "sleeve": "DIP"}])
    _bar30("XLF", now.replace(hour=14, minute=30), 51.0)
    rows = dream.blocked(now.astimezone(timezone.utc))
    assert rows[0]["move_pct"] == 2.0 and rows[0]["entry_instead"] == pytest.approx(200.0)


def test_scout_bands_sign_the_move_by_the_pick_direction():
    picks = [{"bias": "long", "confidence": 0.72, "judgement": "genuine_surprise", "open_to_close_pct": -5.19},
             {"bias": "short", "confidence": 0.55, "judgement": "partially_priced", "open_to_close_pct": -9.26},
             {"bias": "none", "confidence": 0.5, "judgement": "unclear", "open_to_close_pct": 3.0}]
    bands = {b["group"]: b for b in dream.scout_bands(picks)["by_confidence"]}
    assert bands[">=0.60 (buyable)"]["avg_signed_move_pct"] == -5.19
    assert bands["0.50-0.59"]["right_way"] == 1 and bands["0.50-0.59"]["n"] == 1


def test_learning_chain_links_lessons_to_their_recommendation_and_finds_memory_citations():
    with session() as conn:
        conn.execute("INSERT INTO agent_notes(role, session_date, content, received_at) VALUES "
                     "('research','2099-01-02','**Memory applied:** NVDA fade kept me conservative','2099-01-02T09:00:00')")
    try:
        view = learning.chain()
        cited = [c for c in view["memory_citations"] if c["session_date"] == "2099-01-02"]
        assert cited and "NVDA fade" in cited[0]["lines"][0]
        assert all("recommendation" in l for l in view["lessons"])
    finally:
        with session() as conn:
            conn.execute("DELETE FROM agent_notes WHERE session_date='2099-01-02'")
