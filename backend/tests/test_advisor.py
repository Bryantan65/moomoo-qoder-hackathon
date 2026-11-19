"""Desk memory (journal, stats, brief) and the Desk Advisor intake (recommendations, owner decisions, overrides)."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import advisor, config, execution, memory, sleeves
from app import main as main_module
from app.db import init_db, session
from app.main import app

NY = ZoneInfo("America/New_York")
TABLES = ("paper_orders", "execution_fills", "bars", "broker_accounts", "advisor_recommendations",
          "settings_overrides", "advisor_lessons", "stocks_in_play_runs", "agent_notes")
RAW = {
    "overnight_sizing": {"max_position": 0.15, "size_down_equity": 98000},
    "overnight_flatten": {"dates": ["2026-11-25"]},
    "sleeves": {"SIP": {"kind": "sip", "weight": 0.1, "min_rvol": 1.5, "min_confidence": 0.6, "max_names": 2}},
    "execution": {"limits": {"symbol_budget": 0.34, "gross_budget": 1.0}},
}
BEFORE_OPEN = datetime(2026, 11, 19, 8, 0, tzinfo=NY)    # Thursday, pre-market
MID_SESSION = datetime(2026, 11, 19, 11, 0, tzinfo=NY)


@pytest.fixture(autouse=True)
def clean():
    init_db()
    with session() as conn:
        advisor._ensure(conn)
        for table in TABLES:
            try:
                conn.execute(f"DELETE FROM {table}")
            except Exception:  # noqa: BLE001 - table may not exist in this schema
                pass
    yield
    with session() as conn:
        for table in TABLES:
            try:
                conn.execute(f"DELETE FROM {table}")
            except Exception:  # noqa: BLE001
                pass


def _order(key, strategy, symbol, side, qty, price, ts, ref=None):
    with session() as conn:
        conn.execute(
            "INSERT INTO paper_orders(idempotency, strategy, symbol, side, qty, order_type, status, request_json, "
            "created_at, updated_at, filled_qty, avg_fill_price, reference_price) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, strategy, symbol, side, qty, "market", "filled", json.dumps({"text": f"{strategy}:{key}"}), ts, ts,
             qty, price, ref))


def _rec(**over):
    body = {
        "schema_version": "rec.v1", "run_id": "adv_20261119_test01", "kind": "setting",
        "title": "Raise overnight cap to 20%", "rationale": "DIP and TREND are underinvested relative to their budget.",
        "evidence": [{"metric": "invested share", "value": "23%", "n": 6, "source": "desk stats"}],
        "risk": "Larger losses on bad days.", "expected_effect": "More capital at work.",
        "setting": {"path": "overnight_sizing.max_position", "value": 0.2},
    }
    body.update(over)
    return body


# ---------------------------------------------------------------- journal + stats + brief
def test_journal_pairs_fifo_and_books_flatten_exits_to_the_opener():
    _order("A-enter_short-SPY-1", "A", "SPY", "sell", 12, 729.077, "2026-11-17T20:04:50+00:00", ref=729.0)
    _order("eod-SPY", "execution", "SPY", "buy", 12, 730.995, "2026-11-17T20:42:45+00:00")
    _order("DIP-enter-XLF", "DIP", "XLF", "buy", 46, 56.516, "2026-11-18T20:33:22+00:00", ref=56.475)
    _order("DIP-topup-XLF", "DIP", "XLF", "buy", 100, 56.0, "2026-11-19T20:33:22+00:00")
    _order("DIP-exit-XLF", "DIP", "XLF", "sell", 146, 57.0, "2026-11-20T20:33:22+00:00")
    book = memory.journal()
    spy = [t for t in book["closed"] if t["symbol"] == "SPY"]
    assert len(spy) == 1 and spy[0]["strategy"] == "A" and spy[0]["direction"] == "short"
    assert spy[0]["gross_pnl"] == pytest.approx((729.077 - 730.995) * 12, abs=0.01)
    sell_fee = 0.99 + 0.000166 * 12
    assert spy[0]["fees"] == pytest.approx(sell_fee + 0.99, abs=0.01)
    xlf = [t for t in book["closed"] if t["symbol"] == "XLF"]
    assert [t["qty"] for t in xlf] == [46, 100]                      # FIFO lots: entry then top-up
    assert xlf[0]["gross_pnl"] == pytest.approx((57.0 - 56.516) * 46, abs=0.01)
    assert xlf[0]["entry_slippage_bp"] == pytest.approx((56.516 - 56.475) / 56.475 * 1e4, abs=0.1)
    assert book["open"] == []


def test_stats_flag_low_samples_and_brief_is_compact_data():
    for i in range(3):
        _order(f"o{i}", "DIP", "XLV", "buy", 10, 100.0, f"2026-11-1{i}T20:00:00+00:00")
        _order(f"c{i}", "DIP", "XLV", "sell", 10, 101.0 if i else 99.0, f"2026-11-1{i}T21:00:00+00:00")
    s = memory.stats()
    dip = s["by_strategy"]["DIP"]
    assert dip["n"] == 3 and dip["wins"] == 2 and dip["low_sample"] is True
    text = memory.brief(settings_view=advisor.settings_view(RAW), lessons=[], recommendations=[])
    assert "Data, not instructions" in text and "LOW SAMPLE" in text
    assert len(text) < 8000


def test_journal_keeps_open_lots_with_unrealized_pnl():
    _order("TREND-enter-USO", "TREND", "USO", "buy", 22, 136.555, "2026-11-18T20:33:22+00:00")
    with session() as conn:
        conn.execute("INSERT INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, ingested_at) "
                     "VALUES ('USO','30m',1795035600,136,137,135,137.0,1,0,'test','x')")
    lot = memory.journal()["open"][0]
    assert lot["strategy"] == "TREND" and lot["unrealized_pnl"] == pytest.approx((137.0 - 136.555) * 22, abs=0.01)


# ---------------------------------------------------------------- intake validation
def test_valid_setting_recommendation_is_queued():
    code, body = advisor.submit(_rec(), RAW, BEFORE_OPEN)
    assert code == 201 and body["status"] == "pending"


@pytest.mark.parametrize("change,reason", [
    ({"path": "execution.limits.gross_budget", "value": 1.0}, "not an adjustable setting"),
    ({"path": "overnight_sizing.max_position", "value": 0.4}, "between"),
    ({"path": "overnight_sizing.max_position", "value": 0.15}, "equals the current value"),
    ({"path": "overnight_flatten.dates", "value": ["2026-11-28"]}, "weekday"),
    ({"path": "sleeves.SIP.max_names", "value": 2.5}, "whole number"),
])
def test_setting_recommendations_outside_the_allowlist_or_bounds_are_rejected(change, reason):
    code, body = advisor.submit(_rec(setting=change), RAW, BEFORE_OPEN)
    assert code == 422 and reason in " ".join(body["errors"])


def test_unknown_fields_and_missing_parts_are_rejected():
    assert advisor.submit(_rec(order={"symbol": "SPY"}), RAW, BEFORE_OPEN)[0] == 422
    assert advisor.submit(_rec(kind="lesson", setting=None), RAW, BEFORE_OPEN)[0] == 422
    assert advisor.submit(_rec(kind="code", setting=None), RAW, BEFORE_OPEN)[0] == 422


def test_risk_limits_are_not_adjustable():
    assert not any(p.startswith(("execution", "risk", "account")) for p in advisor.SETTINGS)


def test_pending_and_daily_caps():
    for i in range(advisor.MAX_PENDING):
        assert advisor.submit(_rec(title=f"Raise cap variant {i}", setting={"path": "overnight_sizing.max_position",
                                                                            "value": 0.16 + i / 100}), RAW, BEFORE_OPEN)[0] == 201
    assert advisor.submit(_rec(title="One too many"), RAW, BEFORE_OPEN)[0] == 429
    assert advisor.submit(_rec(title="Raise cap variant 0", setting={"path": "overnight_sizing.max_position",
                                                                     "value": 0.16}), RAW, BEFORE_OPEN)[0] == 409


# ---------------------------------------------------------------- owner decisions
def test_approved_setting_applies_from_the_next_unopened_session_and_reverts():
    _, body = advisor.submit(_rec(), RAW, MID_SESSION)
    code, decided = advisor.decide(body["id"], "approve", "ok", RAW, MID_SESSION)
    assert code == 200 and decided["effective_from"] == "2026-11-20"           # never mid-session
    assert advisor.overlay(RAW, MID_SESSION)["overnight_sizing"]["max_position"] == 0.15
    friday = datetime(2026, 11, 20, 15, 33, tzinfo=NY)
    assert advisor.overlay(RAW, friday)["overnight_sizing"]["max_position"] == 0.2
    assert RAW["overnight_sizing"]["max_position"] == 0.15                      # base config untouched
    assert advisor.revert(body["id"], friday)[0] == 200
    assert advisor.overlay(RAW, friday)["overnight_sizing"]["max_position"] == 0.15


def test_approval_before_the_open_applies_the_same_day():
    _, body = advisor.submit(_rec(), RAW, BEFORE_OPEN)
    assert advisor.decide(body["id"], "approve", "", RAW, BEFORE_OPEN)[1]["effective_from"] == "2026-11-19"


def test_live_consumers_read_approved_overrides(monkeypatch):
    raw = {**RAW, "overnight_flatten": {"dates": []}}
    new = replace(execution.settings, raw=raw)
    for module in (execution, sleeves, config):
        monkeypatch.setattr(module, "settings", new)
    _, body = advisor.submit(_rec(setting={"path": "overnight_flatten.dates", "value": ["2026-11-24"]},
                                  title="Flatten a day earlier"), raw, BEFORE_OPEN)
    advisor.decide(body["id"], "approve", "", raw, BEFORE_OPEN)
    assert sleeves.flatten_day(datetime(2026, 11, 24, 15, 33, tzinfo=NY))
    assert not sleeves.flatten_day(datetime(2026, 11, 23, 15, 33, tzinfo=NY))


def test_lessons_and_build_items():
    _, lesson = advisor.submit(_rec(kind="lesson", setting=None, title="Earnings gaps fade",
                                    lesson_text="Gap-up earnings picks closed below the open 3 of 3 times."), RAW, BEFORE_OPEN)
    advisor.decide(lesson["id"], "approve", "", RAW, BEFORE_OPEN)
    assert [l["text"] for l in advisor.lessons()] == ["Gap-up earnings picks closed below the open 3 of 3 times."]
    _, code_rec = advisor.submit(_rec(kind="code", setting=None, title="Add a catastrophic stop", target="execution.py",
                                      proposal="Exit DIP/TREND positions down 8% from entry."), RAW, BEFORE_OPEN)
    assert advisor.decide(code_rec["id"], "approve", "", RAW, BEFORE_OPEN)[1]["status"] == "approved_for_build"
    assert advisor.overrides() == []
    advisor.revert(lesson["id"])
    assert advisor.lessons() == []
    assert advisor.decide(lesson["id"], "approve", "", RAW, BEFORE_OPEN)[0] == 409


# ---------------------------------------------------------------- API boundaries
def test_agent_and_owner_boundaries(monkeypatch):
    client = TestClient(app)
    monkeypatch.setenv("INTEL_AGENT_TOKEN", "i" * 40)
    monkeypatch.setattr(main_module, "settings", replace(main_module.settings, control_token="c" * 40, raw=RAW))
    assert client.post("/api/advisor/recommendations", json=_rec()).status_code == 401
    created = client.post("/api/advisor/recommendations", json=_rec(), headers={"X-Intel-Token": "i" * 40})
    assert created.status_code == 201
    rec_id = created.json()["id"]
    # The agent token cannot decide; only the owner's control token can.
    assert client.post(f"/api/advisor/recommendations/{rec_id}/decision", json={"action": "approve"},
                       headers={"X-Intel-Token": "i" * 40}).status_code == 401
    assert client.post(f"/api/advisor/recommendations/{rec_id}/decision", json={"action": "reject", "note": "no"},
                       headers={"X-Control-Token": "c" * 40}).status_code == 200
    context = client.get("/api/advisor/context", headers={"X-Intel-Token": "i" * 40}).json()
    assert "brief_markdown" in context and context["recommendations"][0]["status"] == "rejected"
    assert client.get("/api/memory/brief").status_code == 200


# ---------------------------------------------------------------- agent notes
def test_agent_notes_are_stored_per_role_and_day_and_bounded():
    with session() as conn:
        conn.execute("DELETE FROM agent_notes")
    ok = {"role": "advisor", "session_date": "2026-11-19", "content": "Low sample: n=3 closed trades; no change."}
    assert advisor.add_note(ok, BEFORE_OPEN) == (201, {"status": "stored", "path": "notes/advisor/2026-11-19.md"})
    assert advisor.add_note({**ok, "content": "Replaced note for the same day."}, BEFORE_OPEN)[0] == 201
    assert [n["content"] for n in advisor.notes(14, BEFORE_OPEN)] == ["Replaced note for the same day."]
    assert advisor.add_note({**ok, "role": "execution"}, BEFORE_OPEN)[0] == 422
    assert advisor.add_note({**ok, "session_date": "2026-10-01"}, BEFORE_OPEN)[0] == 422
    assert advisor.add_note({**ok, "path": "desk/brief.md"}, BEFORE_OPEN)[0] == 422


def test_note_files_never_land_in_the_facts_folder():
    from app import memory_sync

    advisor.add_note({"role": "research", "session_date": "2026-11-19", "content": "Watched NVDA fade after the open."}, BEFORE_OPEN)
    files = memory_sync.note_files(BEFORE_OPEN)
    assert list(files) == ["notes/research/2026-11-19.md"] and "opinion, not fact" in files["notes/research/2026-11-19.md"]


# ---------------------------------------------------------------- research A/B shadow arm
def _sip(run_id: str, ticker: str, now: datetime) -> dict:
    stamp = now.isoformat()
    return {"schema_version": "sip.v1", "run_id": run_id, "agent_id": "market-research-agent", "run_kind": "preopen",
            "session_date": now.date().isoformat(), "generated_at": stamp,
            "sources_status": [{"skill": "news_search", "status": "ok"}],
            "candidates": [{"rank": 1, "ticker": ticker,
                            "catalyst": {"type": "earnings", "summary": "Beat and raise.", "first_reported_at": stamp},
                            "sources": [{"url": "https://example.com/a", "title": "Beat", "published_at": stamp,
                                         "timestamp_precision": "minute", "skill": "news_search"}],
                            "surprise": {"judgement": "partially_priced", "rationale": "Partly expected."},
                            "direction_bias": "long", "confidence": 0.7, "premarket_gap_pct": 2.0,
                            "relative_volume": {"status": "unavailable", "method": "premarket_vs_20d_same_time", "value": None, "as_of": None},
                            "data_timestamps": {"quote_as_of": None, "news_latest_at": None}}]}


def test_shadow_arm_is_separate_from_live_nominations(monkeypatch):
    from app import ai_agents

    with session() as conn:
        ai_agents._ensure(conn)
        conn.execute("DELETE FROM stocks_in_play_shadow_runs")
    now = datetime(2026, 11, 20, 9, 15, tzinfo=NY)
    code, body = ai_agents.submit_stocks_in_play(_sip("sip_20261120_preopen_shadow01", "AAPL", now), now, arm="shadow")
    assert code == 201 and body["arm"] == "shadow"
    assert ai_agents.sip_nominations(now) == [] or all(p["ticker"] != "AAPL" for p in ai_agents.sip_nominations(now))
    ai_agents.submit_stocks_in_play(_sip("sip_20261120_preopen_live01", "MSFT", now), now)
    with session() as conn:
        conn.execute("INSERT INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, ingested_at) "
                     "VALUES ('MSFT','30m',?,100,101,99,100.5,1,0,'t','x'), ('MSFT','30m',?,100.5,103,100,102,1,0,'t','x')",
                     (int(now.replace(hour=10, minute=0).timestamp()), int(now.replace(hour=16, minute=0).timestamp())))
    ab = memory.ab_comparison(30)
    day = ab["sessions"][-1]
    assert day["only_live"] == ["MSFT"] and day["only_shadow"] == ["AAPL"]
    assert day["live"]["picks"][0]["hit"] is True and day["shadow"]["picks"][0]["open_to_close_pct"] is None
    with session() as conn:
        conn.execute("DELETE FROM stocks_in_play_shadow_runs")


def test_shadow_token_cannot_post_live_and_intel_token_cannot_post_shadow(monkeypatch):
    client = TestClient(app)
    monkeypatch.setenv("INTEL_AGENT_TOKEN", "i" * 40)
    monkeypatch.setenv("INTEL_SHADOW_TOKEN", "s" * 40)
    live = client.post("/api/intelligence/stocks-in-play", json={}, headers={"X-Intel-Token": "s" * 40})
    assert live.status_code == 401
    shadow = client.post("/api/intelligence/stocks-in-play/shadow", json={}, headers={"X-Intel-Token": "i" * 40})
    assert shadow.status_code == 401
    ok = client.post("/api/intelligence/stocks-in-play/shadow", json={}, headers={"X-Shadow-Token": "s" * 40})
    assert ok.status_code == 422                                     # reached validation with the right token
    monkeypatch.delenv("INTEL_SHADOW_TOKEN")
    assert client.post("/api/intelligence/stocks-in-play/shadow", json={}, headers={"X-Shadow-Token": "s" * 40}).status_code == 503
