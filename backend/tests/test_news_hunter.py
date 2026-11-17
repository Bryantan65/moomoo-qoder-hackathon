from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from app import costs, news_hunter
from app.db import init_db, session

NY = ZoneInfo("America/New_York")


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=NY).isoformat()


def test_classify_headline_tags_catalyst_and_sentiment() -> None:
    tags = news_hunter.classify_headline("Apple beats earnings, raises guidance, upgrade to buy")
    assert tags["catalyst"] == "earnings"
    assert {"earnings", "guidance", "analyst"} <= set(tags["catalysts"])
    assert tags["confidence"] >= 0.7
    assert tags["sentiment"] > 0

    negative = news_hunter.classify_headline("Regulator opens probe into accounting; shares plunge")
    assert negative["catalyst"] == "regulatory"
    assert negative["sentiment"] < 0

    none = news_hunter.classify_headline("Trading quiet ahead of the weekend")
    assert none["catalyst"] == "none"
    assert none["confidence"] == 0.0
    assert none["sentiment"] == 0.0


def test_news_timestamp_coercion_never_guesses_time_of_day() -> None:
    iso, precision = news_hunter._coerce_news_ts(1794805200000)
    assert precision == "minute"
    assert iso.endswith("-05:00")

    iso, precision = news_hunter._coerce_news_ts("2026-11-16")
    assert precision == "day"
    assert iso.startswith("2026-11-16T00:00")

    iso, precision = news_hunter._coerce_news_ts("20261116103000")
    assert precision == "minute"
    assert iso.startswith("2026-11-16T10:30")

    iso, precision = news_hunter._coerce_news_ts("not a date")
    assert iso is None and precision == "unknown"


def test_parse_news_payload_normalizes_nested_records() -> None:
    payload = {
        "code": 0,
        "data": {
            "news_list": [
                {
                    "title": "Microsoft beats estimates",
                    "time": 1794805200000,
                    "source": "wire",
                    "url": "https://example.invalid/a",
                },
                {"title": "Undated item", "source": "wire"},
                {"title": "Microsoft beats estimates", "time": 1794805200000, "source": "wire"},
            ]
        },
    }
    parsed = news_hunter.parse_news_payload(payload, "MSFT")
    assert len(parsed["items"]) == 1
    item = parsed["items"][0]
    assert item["symbol"] == "MSFT"
    assert item["source"] == "wire"
    assert item["url"] == "https://example.invalid/a"
    assert item["catalyst"] == "earnings"
    assert item["precision"] == "minute"
    assert parsed["skipped_undated"] == 1


def test_parse_rank_payload_strips_market_prefix() -> None:
    payload = {"data": {"list": [{"code": "US.AAPL", "volume": "12345"}, {"code": "US.MSFT", "turnover": 9.5}]}}
    rows = news_hunter.parse_rank_payload(payload)
    assert rows == [{"symbol": "AAPL", "value": 12345.0}, {"symbol": "MSFT", "value": 9.5}]


def test_time_of_day_volume_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = []
    days = pd.bdate_range("2026-09-01", periods=21)
    for day_index, day in enumerate(days):
        for bar in range(13):
            stamp = day + pd.Timedelta(hours=10, minutes=30 * bar)
            volume = 500.0 if day_index == 20 else 100.0
            rows.append(
                {
                    "ts": int(stamp.tz_localize(NY).timestamp()),
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.5,
                    "volume": volume,
                }
            )
    frame = pd.DataFrame(rows)
    monkeypatch.setattr(news_hunter.market_data, "load_bars", lambda symbol, timeframe: frame)
    alerts = news_hunter.unusual_volume_alerts(["SPY"])
    assert len(alerts) == 1
    assert alerts[0]["ratio"] == pytest.approx(5.0)
    assert alerts[0]["direction"] == "up"


def _controlled_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"ts": 1000, "session": 1, "open": 99.0, "close": 100.0, "band_upper": 101.0, "band_lower": 99.0, "vwap": 100.0, "sigma": 0.01},
            {"ts": 2800, "session": 1, "open": 100.0, "close": 102.0, "band_upper": 101.0, "band_lower": 99.0, "vwap": 100.5, "sigma": 0.01},
            {"ts": 4600, "session": 1, "open": 102.5, "close": 103.0, "band_upper": 101.0, "band_lower": 99.0, "vwap": 102.0, "sigma": 0.01},
            {"ts": 6400, "session": 1, "open": 103.0, "close": 102.8, "band_upper": 101.0, "band_lower": 99.0, "vwap": 102.0, "sigma": 0.01},
            {"ts": 10000, "session": 2, "open": 102.0, "close": 102.0, "band_upper": 103.0, "band_lower": 101.0, "vwap": 102.0, "sigma": 0.01},
            {"ts": 11800, "session": 2, "open": 102.0, "close": 102.0, "band_upper": 103.0, "band_lower": 101.0, "vwap": 102.0, "sigma": 0.01},
        ]
    )


def test_shadow_replay_fills_next_open_without_lookahead(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = _controlled_frame()
    monkeypatch.setattr(news_hunter.market_data, "load_bars", lambda symbol, timeframe: frame)
    monkeypatch.setattr(news_hunter.strat, "build_features", lambda bars, params: frame.copy())

    known = news_hunter.replay_shadow("SPY", [{"ts": _iso(2799), "catalyst": "earnings"}], capital=10_000)
    assert known["status"] == "active_shadow"
    assert len(known["trades"]) == 1
    trade = known["trades"][0]
    assert trade["entry_ts"] == 4600
    assert trade["entry_price"] == pytest.approx(102.501)
    assert trade["exit_ts"] == 6400
    assert trade["exit_price"] == pytest.approx(102.799)
    assert trade["exit_reason"] == "session_close"
    assert trade["qty"] == 19
    model = costs.get("moomoo_us_retail_2026_10")
    expected_fees = model.fees(19, 102.501, is_buy=True) + model.fees(19, 102.799, is_buy=False)
    assert trade["pnl"] == pytest.approx(19 * 0.298 - expected_fees)
    assert trade["fees"] == pytest.approx(expected_fees)

    future = news_hunter.replay_shadow("SPY", [{"ts": _iso(2801), "catalyst": "earnings"}], capital=10_000)
    assert future["status"] == "no_signals"
    assert future["trades"] == []


def test_shadow_replay_without_catalyst_news_stays_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = _controlled_frame()
    monkeypatch.setattr(news_hunter.market_data, "load_bars", lambda symbol, timeframe: frame)
    monkeypatch.setattr(news_hunter.strat, "build_features", lambda bars, params: frame.copy())
    result = news_hunter.replay_shadow("SPY", [], capital=10_000)
    assert result["status"] == "no_news"
    assert result["trades"] == []


def test_watchlist_promotes_catalysts_and_expires_stale() -> None:
    init_db()
    now = datetime.now(NY)
    stale = (now - timedelta(days=8)).isoformat()
    with session() as conn:
        conn.execute("DELETE FROM watchlist")
        conn.execute("DELETE FROM news_items")
        conn.execute(
            "INSERT INTO news_items(ts, symbol, headline, source, sentiment, catalyst, confidence, raw_json) VALUES (?,?,?,?,?,?,?,?)",
            (now.isoformat(), "QQQ", "QQQ announces buyback", "test-wire", 0.5, "capital", 0.6, json.dumps({"precision": "minute"})),
        )
        conn.execute(
            "INSERT INTO news_items(ts, symbol, headline, source, sentiment, catalyst, confidence, raw_json) VALUES (?,?,?,?,?,?,?,?)",
            (stale, "IWM", "IWM old upgrade", "test-wire", 0.5, "analyst", 0.6, json.dumps({"precision": "minute"})),
        )
        conn.execute(
            "INSERT INTO watchlist(strategy, symbol, reason, confidence, active, updated_at) VALUES ('B', 'IWM', 'stale', 0.6, 1, ?)",
            (stale,),
        )
    rows = news_hunter.build_watchlist()
    symbols = {row["symbol"]: row for row in rows}
    assert "QQQ" in symbols
    assert "IWM" not in symbols


def test_skill_news_endpoint_parses_and_cleans(monkeypatch) -> None:
    payload = {
        "code": 0,
        "data": [
            {
                "title": "Tudor Boosts <em>SPY</em> Stakes Among Q3 Trades",
                "publish_time": 1794872670,
                "url": "https://example.com/a",
            },
            {"title": "", "publish_time": 1794872671, "url": "https://example.com/b"},
            {"title": "Undated item", "publish_time": None, "url": "https://example.com/c"},
        ],
    }
    monkeypatch.setattr(news_hunter, "_http_json", lambda *args, **kwargs: payload)
    result = news_hunter.fetch_skill_news("SPY", size=5)
    assert result["ok"] is True
    assert len(result["items"]) == 1
    item = result["items"][0]
    assert item["headline"] == "Tudor Boosts SPY Stakes Among Q3 Trades"
    assert item["precision"] == "minute"
    assert item["url"] == "https://example.com/a"
    assert item["source"] == "moomoo-news-search"


def test_skill_news_endpoint_reports_errors(monkeypatch) -> None:
    monkeypatch.setattr(news_hunter, "_http_json", lambda *args, **kwargs: {"code": 1, "message": "boom"})
    result = news_hunter.fetch_skill_news("SPY")
    assert result["ok"] is False
    assert "boom" in (result["error"] or "")


def test_community_sentiment_scores_posts(monkeypatch) -> None:
    payload = {
        "code": 0,
        "data": [
            {"title": "SPY surges to record high, buyers rally", "desc": ""},
            {"title": "SPY plunges on downgrade and weak warning", "desc": ""},
            {"title": "Anyone holding SPY today", "desc": ""},
        ],
    }
    monkeypatch.setattr(news_hunter, "_http_json", lambda *args, **kwargs: payload)
    result = news_hunter.fetch_community_sentiment("SPY")
    assert result["status"] == "ok"
    assert result["posts"] == 3
    assert result["positive"] == 1
    assert result["negative"] == 1
    assert result["neutral"] == 1
    assert result["score"] == 0.0
    assert len(result["samples"]) == 3


def test_community_sentiment_falls_back_across_keyword_forms(monkeypatch) -> None:
    calls: list[str] = []

    def fake_http(path, params, user_agent):
        calls.append(params["keyword"])
        if params["keyword"].endswith(".US"):
            return {"code": 1004, "message": "unknown security"}
        return {"code": 0, "data": [{"title": "QQQ rallies strongly", "desc": ""}]}

    monkeypatch.setattr(news_hunter, "_http_json", fake_http)
    result = news_hunter.fetch_community_sentiment("QQQ")
    assert calls == ["QQQ.US", "QQQ"]
    assert result["status"] == "ok"
    assert result["positive"] == 1


def test_clean_html_unescapes_entities_and_repairs_mojibake() -> None:
    assert news_hunter._clean_html("$SPDR S&amp;P 500 ETF$") == "$SPDR S&P 500 ETF$"
    mojibake = "｜美股｜".encode("utf-8").decode("cp1252")
    assert news_hunter._clean_html(mojibake) == "｜美股｜"
