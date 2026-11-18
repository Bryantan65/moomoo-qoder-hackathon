"""Scout / Allocator intake (docs/ai-agents.md): strict schemas, audit storage, clamp, shadow by default."""
from __future__ import annotations

import ast
import copy
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import ai_agents, config, execution, sleeves
from app.db import init_db, session
from app.main import app

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 18, 9, 20, tzinfo=NY)          # Wednesday pre-open, before the 09:25 cutoff
SLEEVE_CFG = {"A": {"weight": 0.30}, "DIP": {"kind": "dip", "weight": 0.35, "symbols": ["SPY"]},
              "TREND": {"kind": "trend", "weight": 0.35, "symbols": ["TLT"]}}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    init_db()
    with session() as conn:
        ai_agents._ensure(conn)
        conn.execute("DELETE FROM stocks_in_play_runs")
        conn.execute("DELETE FROM allocator_decisions")
    raw = dict(execution.settings.raw)
    raw["sleeves"] = SLEEVE_CFG
    raw["strategy_a"] = {"symbols": ["QQQ"]}
    raw.pop("allocator", None)
    new = replace(execution.settings, raw=raw, universe=("SPY", "QQQ", "IWM", "TLT"))
    for module in (execution, sleeves, config, ai_agents):
        monkeypatch.setattr(module, "settings", new)
    yield


def _sip(**over) -> dict:
    payload = {
        "schema_version": "sip.v1",
        "run_id": "sip_20261118_preopen_abcd1234",
        "agent_id": "scout-1",
        "run_kind": "preopen",
        "session_date": "2026-11-18",
        "generated_at": "2026-11-18T09:15:00-05:00",
        "sources_status": [{"skill": "news_search", "status": "ok"}],
        "candidates": [{
            "rank": 1,
            "ticker": "NVDA",
            "catalyst": {"type": "earnings", "summary": "Beat and raised", "first_reported_at": "2026-11-17T16:20:00-05:00"},
            "sources": [{"url": "https://news.example/a", "title": "NVDA beats", "published_at": "2026-11-17T16:21:00-05:00",
                         "timestamp_precision": "minute", "skill": "news_search"}],
            "surprise": {"judgement": "genuine_surprise", "rationale": "EPS well above consensus"},
            "direction_bias": "long",
            "confidence": 0.7,
            "relative_volume": {"status": "ok", "method": "premarket_vs_20d_same_time", "value": 4.2},
            "data_timestamps": {"quote_as_of": "2026-11-18T09:14:00-05:00", "news_latest_at": "2026-11-18T08:00:00-05:00"},
        }],
    }
    payload.update(over)
    return payload


def test_scout_payload_is_accepted_and_stored() -> None:
    code, body = ai_agents.submit_stocks_in_play(_sip(), now=NOW)
    assert code == 201 and body["status"] == "accepted" and body["flags"] == []
    latest = ai_agents.latest_stocks_in_play()
    assert latest["runs"][0]["payload"]["candidates"][0]["ticker"] == "NVDA"
    assert "shadow" in latest["mode"]


def test_routing_fields_are_rejected_and_the_rejection_is_audited() -> None:
    bad = _sip()
    bad["candidates"][0]["qty"] = 100
    bad["candidates"][0]["side"] = "buy"
    code, body = ai_agents.submit_stocks_in_play(bad, now=NOW)
    assert code == 422 and body["status"] == "rejected"
    assert any("qty" in r for r in body["reasons"]) and not any("100" in r for r in body["reasons"])  # never echo values
    with session() as conn:
        assert conn.execute("SELECT status FROM stocks_in_play_runs").fetchone()["status"] == "rejected"


def test_duplicate_conflict_and_non_trading_date() -> None:
    assert ai_agents.submit_stocks_in_play(_sip(), now=NOW)[0] == 201
    assert ai_agents.submit_stocks_in_play(_sip(), now=NOW)[1]["status"] == "duplicate"
    assert ai_agents.submit_stocks_in_play(_sip(agent_id="other"), now=NOW)[0] == 409
    code, _ = ai_agents.submit_stocks_in_play(_sip(run_id="sip_20261121_preopen_abcd1234", session_date="2026-11-21"),
                                              now=datetime(2026, 11, 21, 9, 20, tzinfo=NY))  # Saturday
    assert code == 403


def test_genuine_surprise_without_fresh_source_is_downgraded() -> None:
    stale = _sip()
    stale["candidates"][0]["sources"][0]["published_at"] = "2026-11-16T10:00:00-05:00"  # before the prior close
    code, body = ai_agents.submit_stocks_in_play(stale, now=NOW)
    assert code == 201 and body["flags"] == [{"ticker": "NVDA", "flag": "surprise_timestamp_unsupported"}]
    stored = ai_agents.latest_stocks_in_play()["runs"][0]["payload"]["candidates"][0]
    assert stored["surprise"]["judgement"] == "unclear"


def test_ranks_and_empty_runs() -> None:
    two = _sip()
    two["candidates"].append(copy.deepcopy(two["candidates"][0]) | {"rank": 3, "ticker": "TSLA"})
    assert ai_agents.submit_stocks_in_play(two, now=NOW)[0] == 422
    empty = _sip(run_id="sip_20261118_preopen_empty001", candidates=[], no_candidates_reason="no catalysts")
    assert ai_agents.submit_stocks_in_play(empty, now=NOW)[0] == 201


# ---------------------------------------------------------------- allocator
def _alloc(weights, run="alloc_20261118_abcd1234") -> dict:
    return {
        "schema_version": "alloc.v1", "run_id": run, "session_date": "2026-11-18",
        "generated_at": "2026-11-18T09:10:00-05:00",
        "inputs": {"vix": {"status": "unavailable"}, "calendar_events": [], "sleeve_pnl": {"status": "unavailable"}},
        "proposed_weights": weights, "explanation": "calm tape, tilt to trend", "confidence": 0.5,
    }


def test_clamp_bands_and_sum_rule() -> None:
    d = {"A": 0.30, "DIP": 0.35, "TREND": 0.35}
    w, clamped, reason = ai_agents.clamp({"A": 0.10, "DIP": 0.35, "TREND": 0.40}, d)
    assert reason is None and w["A"] == pytest.approx(0.15) and clamped == ["A"]
    w, _, reason = ai_agents.clamp({"A": 0.45, "DIP": 0.35, "TREND": 0.35}, d)
    assert reason == "sum_exceeds_one" and w == d                       # never rescaled
    assert ai_agents.clamp({"A": float("nan"), "DIP": 0.3, "TREND": 0.3}, d)[2] == "invalid_weight"


def test_allocator_is_shadow_by_default_and_once_per_day(monkeypatch) -> None:
    code, body = ai_agents.submit_allocation(_alloc({"A": 0.20, "DIP": 0.40, "TREND": 0.40}), now=NOW)
    assert code == 201 and body["applied"] is True and "shadow" in body["influence"]
    assert ai_agents.applied_weights(NOW) is None                      # disabled -> sleeves keep defaults
    assert sleeves.a_weight() == pytest.approx(0.30)
    second = ai_agents.submit_allocation(_alloc({"A": 0.30, "DIP": 0.35, "TREND": 0.35}, run="alloc_20261118_second01"), now=NOW)[1]
    assert second["applied"] is False and second["reason"] == "already_decided"


def test_enabled_allocator_tilts_sleeves_within_bands(monkeypatch) -> None:
    raw = {**execution.settings.raw, "allocator": {"enabled": True}}
    new = replace(execution.settings, raw=raw)
    for module in (execution, sleeves, config, ai_agents):
        monkeypatch.setattr(module, "settings", new)
    ai_agents.submit_allocation(_alloc({"A": 0.20, "DIP": 0.40, "TREND": 0.40}), now=NOW)
    monkeypatch.setattr(ai_agents, "_now", lambda now=None: NOW)
    active = {s.key: s.weight for s in sleeves.configured()[0]}
    assert active == {"A": pytest.approx(0.20), "DIP": pytest.approx(0.40), "TREND": pytest.approx(0.40)}


def test_after_cutoff_and_bad_payload_fall_back_to_defaults() -> None:
    late = datetime(2026, 11, 18, 9, 40, tzinfo=NY)
    body = ai_agents.submit_allocation(_alloc({"A": 0.20, "DIP": 0.40, "TREND": 0.40}), now=late)[1]
    assert body["applied"] is False and body["reason"] == "after_cutoff"
    bad = _alloc({"A": 0.2, "DIP": 0.4, "TREND": 0.4}, run="alloc_20261118_bad00001")
    bad["proposed_weights"]["QQQ_qty"] = 5
    code, body = ai_agents.submit_allocation(bad, now=NOW)
    assert code == 422 and body["applied"] is False and body["weights"] == {"A": 0.30, "DIP": 0.35, "TREND": 0.35}


# ---------------------------------------------------------------- boundaries
def test_intake_never_imports_the_execution_engine() -> None:
    tree = ast.parse(open(ai_agents.__file__, encoding="utf-8").read())
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
    assert not any("execution" in n or "risk" == n for n in names)


def test_endpoints_need_the_intel_token(monkeypatch) -> None:
    client = TestClient(app)
    monkeypatch.delenv("INTEL_AGENT_TOKEN", raising=False)
    assert client.post("/api/intelligence/stocks-in-play", json=_sip()).status_code == 503
    monkeypatch.setenv("INTEL_AGENT_TOKEN", "x" * 40)
    assert client.post("/api/allocator/weights", json=_alloc({"A": 0.3, "DIP": 0.35, "TREND": 0.35})).status_code == 401
    wrong = client.post("/api/allocator/weights", headers={"X-Intel-Token": "y" * 40}, json={})
    assert wrong.status_code == 401
    ok = client.post("/api/intelligence/stocks-in-play", headers={"X-Intel-Token": "x" * 40}, json=_sip())
    assert ok.status_code in (201, 403, 422)  # authenticated; outcome depends on the real clock
