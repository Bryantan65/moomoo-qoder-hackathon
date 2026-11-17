from __future__ import annotations

import html
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import market_data, metrics, moomoo
from . import strategy_noise_band as strat
from .config import settings
from .db import session

STRATEGY_KEY = "B"
STRATEGY_NAME = "AI News Hunter"
NY = ZoneInfo("America/New_York")

SHADOW_CAPITAL = 100_000.0
SHADOW_NOTIONAL_PCT = 0.20
CATALYST_WINDOW_HOURS = 72
WATCHLIST_TTL_DAYS = 5
VOLUME_ALERT_RATIO = 2.0
MAX_DISCOVERY_SYMBOLS = 8
MIN_CATALYST_CONFIDENCE = 0.50
NEWS_API_BASE = "https://ai-news-search.moomoo.com"
NEWS_API_UA = "moomoo-news-search/0.0.2 (Skill)"
FEED_API_UA = "moomoo-comment-sentiment/0.0.4 (Skill)"

CATALYST_PATTERNS: dict[str, tuple[str, ...]] = {
    "earnings": (
        r"\bearnings\b",
        r"\bquarterly (results|profit)\b",
        r"\bq[1-4] (results|earnings)\b",
        r"\b(beats|misses) (estimates|expectations)\b",
        r"\beps\b",
        r"\brevenue\b",
    ),
    "guidance": (
        r"\bguidance\b",
        r"\boutlook\b",
        r"\bforecast\b",
        r"\braises? (its )?(forecast|guidance|outlook)\b",
        r"\bcuts? (its )?(forecast|guidance|outlook)\b",
    ),
    "analyst": (
        r"\bupgrade[sd]?\b",
        r"\bdowngrade[sd]?\b",
        r"\bprice target\b",
        r"\binitiat(e|es|ed) coverage\b",
        r"\b(overweight|underweight|outperform|underperform)\b",
    ),
    "mna": (
        r"\bacqui(re|res|red|sition)\b",
        r"\bmerger\b",
        r"\btakeover\b",
        r"\bbuyout\b",
        r"\bstake\b",
    ),
    "regulatory": (
        r"\bsec\b",
        r"\bprobe\b",
        r"\binvestigation\b",
        r"\blawsuit\b",
        r"\bantitrust\b",
        r"\bfda\b",
        r"\bapproval\b",
        r"\brecall\b",
        r"\bsettlement\b",
        r"\bfines?\b",
    ),
    "product": (
        r"\blaunch(es|ed)?\b",
        r"\bunveil(s|ed)?\b",
        r"\bpartnership\b",
        r"\bcontract\b",
        r"\bsupply (deal|agreement)\b",
        r"\border win\b",
    ),
    "capital": (
        r"\bbuyback\b",
        r"\bdividend\b",
        r"\boffering\b",
        r"\bsecondary offering\b",
        r"\bconvertible\b",
        r"\bbankruptcy\b",
        r"\brestructur(e|ing)\b",
    ),
    "macro": (
        r"\bfed(eral reserve)?\b",
        r"\bcpi\b",
        r"\binflation\b",
        r"\bjobs report\b",
        r"\btreasury yields?\b",
        r"\btariff\b",
        r"\brate (cut|hike)\b",
    ),
}
_COMPILED = {name: tuple(re.compile(p, re.IGNORECASE) for p in pats) for name, pats in CATALYST_PATTERNS.items()}

POSITIVE_TERMS = (
    "beat", "beats", "surge", "surges", "soar", "soars", "rally", "rallies", "upgrade", "upgraded",
    "raises", "raised", "record", "strong", "growth", "approval", "approved", "win", "wins", "won",
    "expands", "exceeds", "bullish", "buyback", "dividend", "partnership", "outperform", "profit",
)
NEGATIVE_TERMS = (
    "miss", "misses", "plunge", "plunges", "slump", "slumps", "downgrade", "downgraded", "cuts",
    "cut", "lawsuit", "probe", "investigation", "recall", "bankruptcy", "halt", "halted", "warning",
    "weak", "decline", "declines", "layoffs", "fine", "fined", "fraud", "default", "underperform",
    "loss", "losses", "shortfall",
)


def classify_headline(headline: str) -> dict:
    text = (headline or "").strip()
    lowered = text.lower()
    matches = [name for name, patterns in _COMPILED.items() if any(p.search(lowered) for p in patterns)]
    catalyst = matches[0] if matches else "none"
    confidence = min(0.9, 0.55 + 0.10 * (len(matches) - 1)) if matches else 0.0

    pos = sorted({w for w in POSITIVE_TERMS if re.search(rf"\b{re.escape(w)}\b", lowered)})
    neg = sorted({w for w in NEGATIVE_TERMS if re.search(rf"\b{re.escape(w)}\b", lowered)})
    total = len(pos) + len(neg)
    sentiment = (len(pos) - len(neg)) / total if total else 0.0
    return {
        "catalyst": catalyst,
        "catalysts": matches,
        "confidence": round(confidence, 2),
        "sentiment": round(sentiment, 3),
        "sentiment_terms": pos + neg,
    }


def _coerce_news_ts(value: Any) -> tuple[str | None, str]:
    """Returns (ISO timestamp with offset, precision). Never guesses a time of day."""
    if value is None or value == "":
        return None, "unknown"
    if isinstance(value, bool):
        return None, "unknown"
    if isinstance(value, (int, float)):
        number = float(value)
        digits = str(int(number))
        if len(digits) == 14 and 10**13 <= number < 10**14:
            dt = datetime.strptime(digits, "%Y%m%d%H%M%S").replace(tzinfo=NY)
            return dt.isoformat(), "minute"
        if len(digits) == 8 and 19000101 <= number <= 21001231:
            dt = datetime.strptime(digits, "%Y%m%d").replace(tzinfo=NY)
            return dt.isoformat(), "day"
        if number > 1e12:
            return datetime.fromtimestamp(number / 1000, tz=timezone.utc).astimezone(NY).isoformat(), "minute"
        if number > 1e9:
            return datetime.fromtimestamp(number, tz=timezone.utc).astimezone(NY).isoformat(), "minute"
        return None, "unknown"

    text = str(value).strip()
    if not text:
        return None, "unknown"
    if re.fullmatch(r"\d{10,14}", text):
        return _coerce_news_ts(int(text))
    cleaned = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=NY)
        precision = "minute" if (dt.hour or dt.minute) else "day"
        return dt.astimezone(NY).isoformat(), precision
    except ValueError:
        pass
    for fmt, precision in (
        ("%Y-%m-%d %H:%M:%S", "minute"),
        ("%Y/%m/%d %H:%M:%S", "minute"),
        ("%Y-%m-%d %H:%M", "minute"),
        ("%Y-%m-%d", "day"),
        ("%Y/%m/%d", "day"),
    ):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=NY)
            return dt.isoformat(), precision
        except ValueError:
            continue
    return None, "unknown"


def _iter_dicts(payload: Any):
    if isinstance(payload, dict):
        yield payload
        for value in payload.values():
            yield from _iter_dicts(value)
    elif isinstance(payload, list):
        for item in payload:
            yield from _iter_dicts(item)


def _first_key(record: dict, keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in record and record[key] not in (None, ""):
            return record[key]
    return None


_TITLE_KEYS = ("title", "headline", "name", "summary", "content")
_TIME_KEYS = ("time", "publish_time", "publishTime", "news_time", "time_key", "ts", "timestamp", "datetime", "created_at", "date")
_SOURCE_KEYS = ("source", "news_source", "provider", "site", "media", "author")
_URL_KEYS = ("url", "link", "news_url", "detail_url")


def parse_news_payload(payload: Any, symbol: str) -> dict:
    items: list[dict] = []
    skipped_undated = 0
    skipped_no_title = 0
    seen: set[str] = set()
    for record in _iter_dicts(payload):
        title = _first_key(record, _TITLE_KEYS)
        if not isinstance(title, str) or not title.strip():
            if any(k in record for k in _TITLE_KEYS):
                skipped_no_title += 1
            continue
        headline = " ".join(title.split())
        if headline in seen:
            continue
        ts, precision = _coerce_news_ts(_first_key(record, _TIME_KEYS))
        if ts is None:
            skipped_undated += 1
            continue
        source = _first_key(record, _SOURCE_KEYS)
        url = _first_key(record, _URL_KEYS)
        tags = classify_headline(headline)
        items.append(
            {
                "ts": ts,
                "symbol": symbol,
                "headline": headline[:500],
                "source": str(source).strip()[:80] if source else "moomoo",
                "url": str(url).strip() if url else None,
                "sentiment": tags["sentiment"],
                "catalyst": tags["catalyst"],
                "catalyst_confidence": tags["confidence"],
                "catalysts": tags["catalysts"],
                "sentiment_terms": tags["sentiment_terms"],
                "precision": precision,
            }
        )
        seen.add(headline)
    items.sort(key=lambda row: row["ts"], reverse=True)
    return {"symbol": symbol, "items": items, "skipped_undated": skipped_undated, "skipped_no_title": skipped_no_title}


def parse_rank_payload(payload: Any) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for record in _iter_dicts(payload):
        raw_symbol = _first_key(record, ("symbol", "code", "stock_code", "security", "ticker"))
        if not isinstance(raw_symbol, str) or not raw_symbol.strip():
            continue
        symbol = raw_symbol.split(".")[-1].upper()
        if symbol in seen or not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", symbol):
            continue
        value = _first_key(
            record,
            ("volume", "turnover", "change_rate", "change_pct", "amplitude", "last_price", "price", "amount"),
        )
        number = None
        try:
            number = float(value) if value is not None else None
        except (TypeError, ValueError):
            number = None
        out.append({"symbol": symbol, "value": number})
        seen.add(symbol)
    return out


def _upsert_news(conn, items: list[dict]) -> int:
    inserted = 0
    for item in items:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO news_items(ts, symbol, headline, source, url, sentiment, catalyst, confidence, raw_json)
            VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (
                item["ts"],
                item["symbol"],
                item["headline"],
                item["source"],
                item["url"],
                item["sentiment"],
                item["catalyst"],
                item["catalyst_confidence"],
                json.dumps(
                    {
                        "catalysts": item["catalysts"],
                        "sentiment_terms": item["sentiment_terms"],
                        "precision": item["precision"],
                    }
                ),
            ),
        )
        inserted += cursor.rowcount
    return inserted


def _http_json(path: str, params: dict[str, Any], user_agent: str) -> Any:
    url = f"{NEWS_API_BASE}{path}?{urlencode(params)}"
    request = Request(url, headers={"User-Agent": user_agent, "Accept": "application/json"})
    with urlopen(request, timeout=12) as response:
        return json.loads(response.read().decode("utf-8"))


_MOJIBAKE_RE = re.compile(
    r"[\u00c0-\u00ff][\u0080-\u00ff\u0152\u0153\u0178\u017d\u017e\u0192\u02c6\u02dc"
    r"\u2013\u2014\u2018-\u201e\u2020-\u2022\u2026\u2030\u2039\u203a\u20ac\u2122]"
)


def _repair_text(text: str) -> str:
    """Strip lone surrogates and undo UTF-8 text that the feed re-encoded as cp1252/Latin-1."""
    text = text.encode("utf-8", "ignore").decode("utf-8", "ignore")
    if text and _MOJIBAKE_RE.search(text):
        for codec in ("cp1252", "latin-1"):
            try:
                repaired = text.encode(codec, "strict").decode("utf-8", "strict")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
            if repaired and repaired != text:
                return repaired
    return text


def _clean_html(text: Any) -> str:
    stripped = re.sub(r"<[^>]+>", " ", str(text or ""))
    return " ".join(html.unescape(_repair_text(stripped)).split())


def fetch_skill_news(symbol: str, size: int = 10) -> dict:
    """Official moomoo news-search skill endpoint. Public HTTP: no OAuth scope required."""
    try:
        payload = _http_json(
            "/news_search",
            {"keyword": symbol, "size": max(1, min(size, 50)), "news_type": 1, "lang": "en", "sort_type": 2},
            NEWS_API_UA,
        )
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        return {"ok": False, "error": f"news-search HTTP failed: {exc}"[:300], "items": []}
    if not isinstance(payload, dict) or payload.get("code") != 0:
        message = payload.get("message") if isinstance(payload, dict) else None
        return {"ok": False, "error": str(message or "news-search returned an error")[:300], "items": []}
    items: list[dict] = []
    seen: set[str] = set()
    for record in payload.get("data") or []:
        if not isinstance(record, dict):
            continue
        headline = _clean_html(record.get("title"))[:500]
        if not headline or headline in seen:
            continue
        ts, precision = _coerce_news_ts(record.get("publish_time"))
        if ts is None:
            continue
        tags = classify_headline(headline)
        url = record.get("url")
        items.append(
            {
                "ts": ts,
                "symbol": symbol,
                "headline": headline,
                "source": "moomoo-news-search",
                "url": str(url).strip() if url else None,
                "sentiment": tags["sentiment"],
                "catalyst": tags["catalyst"],
                "catalyst_confidence": tags["confidence"],
                "catalysts": tags["catalysts"],
                "sentiment_terms": tags["sentiment_terms"],
                "precision": precision,
            }
        )
        seen.add(headline)
    items.sort(key=lambda row: row["ts"], reverse=True)
    return {"ok": True, "items": items, "error": None}


def _fetch_community_payload(symbol: str, size: int) -> tuple[Any, str | None]:
    """The feed recognises keyword forms inconsistently; try each before giving up."""
    last_error: str | None = None
    for form in ("{symbol}.US", "{symbol}", "US.{symbol}"):
        try:
            payload = _http_json(
                "/stock_feed",
                {"keyword": form.format(symbol=symbol), "size": max(1, min(size, 50))},
                FEED_API_UA,
            )
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            last_error = f"stock_feed HTTP failed: {exc}"[:200]
            continue
        if isinstance(payload, dict) and payload.get("code") == 0:
            return payload, None
        message = payload.get("message") if isinstance(payload, dict) else None
        last_error = str(message or "stock_feed error")[:200]
    return None, last_error


def fetch_community_sentiment(symbol: str, size: int = 20) -> dict:
    """Official moomoo comment-sentiment skill feed. Public HTTP; scored with the local lexicon."""
    payload, error = _fetch_community_payload(symbol, size)
    if payload is None:
        return {"symbol": symbol, "status": "unavailable", "error": error}
    scores: list[float] = []
    samples: list[dict] = []
    for record in payload.get("data") or []:
        if not isinstance(record, dict):
            continue
        text = _clean_html(f"{record.get('title') or ''} {record.get('desc') or ''}").strip()
        if not text:
            continue
        tags = classify_headline(text[:1200])
        scores.append(tags["sentiment"])
        if len(samples) < 3:
            samples.append({"headline": text[:160], "sentiment": tags["sentiment"]})
    if not scores:
        return {"symbol": symbol, "status": "no_posts", "posts": 0, "samples": []}
    positive = sum(1 for score in scores if score > 0.05)
    negative = sum(1 for score in scores if score < -0.05)
    return {
        "symbol": symbol,
        "status": "ok",
        "posts": len(scores),
        "positive": positive,
        "negative": negative,
        "neutral": len(scores) - positive - negative,
        "score": round(sum(scores) / len(scores), 3),
        "samples": samples,
        "note": "Lexicon-scored community posts from the moomoo feed; sentiment never triggers a trade.",
    }


def collect_news(symbols: list[str], page_size: int = 20) -> dict:
    cli_ready = str(((moomoo.auth_status().get("token") or {}).get("status") or "")).lower() == "logged in"
    results = []
    errors: dict[str, str] = {}
    inserted_total = 0
    fetched_total = 0
    sources: set[str] = set()
    with session() as conn:
        for symbol in symbols:
            http_result = fetch_skill_news(symbol, size=page_size)
            items = http_result["items"]
            if http_result["ok"]:
                sources.add("news-search HTTP")
            else:
                errors[symbol] = http_result["error"] or "news-search failed"
                if not cli_ready:
                    continue
                try:
                    res = moomoo.news_by_security(symbol, page_size=page_size)
                except moomoo.MoomooError as exc:
                    errors[symbol] = str(exc)
                    continue
                if not res.ok:
                    errors[symbol] = (res.stderr or "news-by-security failed")[:300]
                    continue
                parsed = parse_news_payload(moomoo.envelope_data(res.payload), symbol)
                items = parsed["items"]
                sources.add("moomoo CLI")
            inserted = _upsert_news(conn, items)
            inserted_total += inserted
            fetched_total += len(items)
            results.append({"symbol": symbol, "items": len(items), "inserted": inserted})
            errors.pop(symbol, None)

    if not results:
        return {
            "status": "unavailable",
            "reason": "news-search HTTP and CLI news both failed.",
            "symbols": [],
            "inserted": 0,
            "fetched": 0,
            "errors": errors,
        }
    return {
        "status": "ok" if not errors else "partial",
        "sources": sorted(sources),
        "symbols": results,
        "inserted": inserted_total,
        "fetched": fetched_total,
        "errors": errors,
    }


def discover_movers(count: int = 15) -> dict:
    status = moomoo.auth_status()
    token = status.get("token") or {}
    if str(token.get("status") or "").lower() != "logged in":
        return {"status": "unavailable", "reason": "moomoo CLI is not authenticated.", "movers": {}, "errors": {}}
    movers: dict[str, list[dict]] = {}
    errors: dict[str, str] = {}
    for kind in ("volume", "gainers", "losers"):
        try:
            res = moomoo.rank(kind, market="US", count=count)
        except moomoo.MoomooError as exc:
            errors[kind] = str(exc)
            continue
        if not res.ok:
            errors[kind] = (res.stderr or f"rank {kind} failed")[:300]
            continue
        movers[kind] = parse_rank_payload(moomoo.envelope_data(res.payload))[:count]
    return {"status": "ok" if not errors else "partial", "movers": movers, "errors": errors}


def recent_catalyst_news(hours: int = CATALYST_WINDOW_HOURS) -> list[dict]:
    cutoff = (datetime.now(NY) - timedelta(hours=hours)).isoformat()
    with session() as conn:
        rows = conn.execute(
            "SELECT * FROM news_items WHERE ts >= ? AND catalyst != 'none' AND confidence >= ? ORDER BY ts DESC",
            (cutoff, MIN_CATALYST_CONFIDENCE),
        ).fetchall()
    return [dict(r) for r in rows]


def build_watchlist() -> list[dict]:
    """Promotes catalyst news into the Strategy B watchlist; expires stale names."""
    cutoff = (datetime.now(NY) - timedelta(days=WATCHLIST_TTL_DAYS)).isoformat()
    with session() as conn:
        rows = conn.execute(
            """
            SELECT symbol, MAX(ts) AS last_ts, catalyst, confidence, headline
            FROM news_items
            WHERE ts >= ? AND symbol IS NOT NULL AND catalyst != 'none' AND confidence >= ?
            GROUP BY symbol
            ORDER BY last_ts DESC
            """,
            (cutoff, MIN_CATALYST_CONFIDENCE),
        ).fetchall()
        now = datetime.now(NY).isoformat()
        for row in rows:
            conn.execute(
                """
                INSERT INTO watchlist(strategy, symbol, reason, confidence, active, updated_at)
                VALUES ('B', ?, ?, ?, 1, ?)
                ON CONFLICT(strategy, symbol) DO UPDATE SET
                    reason=excluded.reason,
                    confidence=excluded.confidence,
                    active=1,
                    updated_at=excluded.updated_at
                """,
                (row["symbol"], f"{row['catalyst']} catalyst: {row['headline'][:120]}", row["confidence"], now),
            )
        conn.execute(
            "UPDATE watchlist SET active=0 WHERE strategy='B' AND updated_at < ?",
            (cutoff,),
        )
        out = conn.execute("SELECT * FROM watchlist WHERE strategy='B' AND active=1 ORDER BY updated_at DESC").fetchall()
    return [dict(r) for r in out]


def unusual_volume_alerts(symbols: list[str], ratio_threshold: float = VOLUME_ALERT_RATIO) -> list[dict]:
    alerts = []
    for symbol in symbols:
        bars = market_data.load_bars(symbol, "30m")
        if bars.empty or len(bars) < 40:
            continue
        frame = bars.copy()
        stamps = pd.to_datetime(frame["ts"], unit="s", utc=True).dt.tz_convert("America/New_York")
        frame["session"] = stamps.dt.date
        frame["bar_index"] = frame.groupby("session").cumcount()
        cumulative = frame.groupby(["session", "bar_index"])["volume"].sum().groupby(level=0).cumsum()
        pivot = cumulative.reset_index(name="cum_volume").pivot(index="session", columns="bar_index", values="cum_volume")
        latest = pivot.index.max()
        history = pivot.loc[pivot.index < latest].tail(20)
        if history.empty:
            continue
        index = pivot.loc[latest].last_valid_index()
        if index is None or index not in history.columns:
            continue
        latest_volume = float(pivot.loc[latest, index])
        median = float(history[index].median())
        if median <= 0:
            continue
        ratio = latest_volume / median
        if ratio < ratio_threshold:
            continue
        session_frame = frame[frame["session"] == latest]
        first_open = float(session_frame["open"].iloc[0])
        last_close = float(session_frame["close"].iloc[-1])
        alerts.append(
            {
                "symbol": symbol,
                "ts": int(session_frame["ts"].iloc[-1]),
                "time_of_day": f"{index + 1} bar(s) into session",
                "volume": latest_volume,
                "median_volume": median,
                "ratio": round(ratio, 2),
                "price_change_pct": (last_close / first_open - 1) if first_open else None,
                "direction": "up" if last_close >= first_open else "down",
            }
        )
    alerts.sort(key=lambda row: row["ratio"], reverse=True)
    return alerts


def price_confirmation(symbol: str, params: strat.Params | None = None) -> dict:
    params = params or strat.Params()
    bars = market_data.load_bars(symbol, "30m")
    if bars.empty:
        return {"symbol": symbol, "state": "no_data", "detail": "no 30m bars imported"}
    frame = strat.build_features(bars, params)
    frame = frame[frame["sigma"].notna()]
    if frame.empty:
        return {"symbol": symbol, "state": "insufficient_history", "detail": "not enough sessions to compute bands"}
    last = frame.iloc[-1]
    state = "none"
    if last["close"] > last["band_upper"]:
        state = "long"
    elif last["close"] < last["band_lower"]:
        state = "short"
    return {
        "symbol": symbol,
        "state": state,
        "ts": int(last["ts"]),
        "session": str(last["session"]),
        "close": float(last["close"]),
        "band_upper": float(last["band_upper"]),
        "band_lower": float(last["band_lower"]),
        "vwap": float(last["vwap"]) if pd.notna(last["vwap"]) else None,
        "is_session_close": bool(last["is_last_bar"]),
    }


def _news_epochs(news_rows: list[dict]) -> np.ndarray:
    values = []
    for row in news_rows:
        try:
            dt = datetime.fromisoformat(str(row["ts"]))
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=NY)
        values.append(int(dt.timestamp()))
    return np.sort(np.array(values, dtype=np.int64))


def _latest_catalyst(news_epochs: np.ndarray, ts: int, window_s: int) -> int | None:
    if news_epochs.size == 0:
        return None
    idx = int(np.searchsorted(news_epochs, ts, side="right")) - 1
    if idx < 0:
        return None
    candidate = int(news_epochs[idx])
    return candidate if ts - candidate <= window_s else None


def replay_shadow(
    symbol: str,
    news_rows: list[dict],
    params: strat.Params | None = None,
    capital: float = SHADOW_CAPITAL,
) -> dict:
    """Catalyst-gated replay of Strategy A rules. No orders, no paper fills, no lookahead."""
    params = params or strat.Params()
    bars = market_data.load_bars(symbol, "30m")
    if bars.empty:
        return {"symbol": symbol, "trades": [], "equity": [], "status": "no_data", "note": "no 30m bars imported"}
    frame = strat.build_features(bars, params)
    frame = frame[frame["sigma"].notna()].reset_index(drop=True)
    if len(frame) < 3:
        return {"symbol": symbol, "trades": [], "equity": [], "status": "insufficient_history", "note": "bands need more sessions"}

    epochs = _news_epochs(news_rows)
    window = CATALYST_WINDOW_HOURS * 3600
    notional = capital * SHADOW_NOTIONAL_PCT
    commission = params.commission_per_share
    slippage = params.slippage_per_share

    cash = capital
    position: dict | None = None
    trades: list[dict] = []
    equity: list[tuple[int, float]] = []
    sessions = frame["session"].tolist()

    for i, row in frame.iterrows():
        ts = int(row["ts"])
        close = float(row["close"])
        if position is not None:
            stop = max(float(row["band_upper"]), float(row["vwap"])) if position["side"] == "long" else min(
                float(row["band_lower"]), float(row["vwap"])
            )
            hit = close < stop if position["side"] == "long" else close > stop
            forced = i + 1 >= len(frame) or sessions[i + 1] != row["session"]
            if hit or forced:
                exit_price = close - slippage if position["side"] == "long" else close + slippage
                fees = position["qty"] * commission
                gross = (exit_price - position["entry_price"]) * position["qty"]
                if position["side"] == "short":
                    gross = (position["entry_price"] - exit_price) * position["qty"]
                pnl = gross - fees - position["entry_fees"]
                cash += pnl
                trades.append(
                    {
                        "symbol": symbol,
                        "side": position["side"],
                        "qty": position["qty"],
                        "entry_ts": position["entry_ts"],
                        "entry_price": position["entry_price"],
                        "exit_ts": ts,
                        "exit_price": exit_price,
                        "pnl": pnl,
                        "return_pct": pnl / (position["qty"] * position["entry_price"]),
                        "fees": position["entry_fees"] + fees,
                        "exit_reason": "stop" if hit else "session_close",
                        "catalyst_ts": position["catalyst_ts"],
                        "catalyst": position["catalyst"],
                    }
                )
                position = None
        if position is None:
            equity.append((ts, cash))
        else:
            direction = 1.0 if position["side"] == "long" else -1.0
            mark = direction * position["qty"] * (close - position["entry_price"])
            equity.append((ts, cash + mark))

        if position is not None or i + 1 >= len(frame):
            continue
        if sessions[i + 1] != row["session"]:
            continue
        if i + 2 >= len(frame) or sessions[i + 2] != row["session"]:
            # entering on the session's final bar would be closed within one bar
            continue
        state = "long" if close > row["band_upper"] else "short" if close < row["band_lower"] else None
        if state is None or params.mode == "long_only" and state == "short":
            continue
        catalyst_ts = _latest_catalyst(epochs, ts, window)
        if catalyst_ts is None:
            continue
        next_open = float(frame.iloc[i + 1]["open"])
        fill = next_open + slippage if state == "long" else next_open - slippage
        qty = float(np.floor(notional / fill)) if fill > 0 else 0.0
        if qty <= 0:
            continue
        entry_fees = qty * commission
        cash -= entry_fees
        position = {
            "side": state,
            "qty": qty,
            "entry_ts": int(frame.iloc[i + 1]["ts"]),
            "entry_price": fill,
            "entry_fees": entry_fees,
            "catalyst_ts": catalyst_ts,
            "catalyst": "news",
        }

    catalyst_news = len(news_rows)
    status = "no_news" if catalyst_news == 0 else "no_signals" if not trades else "active_shadow"
    note = {
        "no_news": "No catalyst-classified news in the replay window; the ledger stays empty.",
        "no_signals": "Catalyst news exists but no price/volume confirmation occurred inside the replay window.",
        "active_shadow": "Shadow replay only. Fills are simulated at the next bar open with paper costs; no orders were sent.",
    }[status]
    return {
        "symbol": symbol,
        "trades": trades,
        "equity": equity,
        "status": status,
        "note": note,
        "news_items": catalyst_news,
        "window": {"from": int(frame["ts"].min()), "to": int(frame["ts"].max())},
    }


def run_shadow(symbols: list[str], params: strat.Params | None = None) -> dict:
    params = params or strat.Params()
    news_rows = recent_catalyst_news()
    by_symbol: dict[str, list[dict]] = {symbol: [] for symbol in symbols}
    for row in news_rows:
        if row.get("symbol") in by_symbol:
            by_symbol[row["symbol"]].append(row)

    capital = SHADOW_CAPITAL / max(len(symbols), 1)
    results = {}
    all_trades: list[dict] = []
    curves = []
    for symbol in symbols:
        result = replay_shadow(symbol, by_symbol.get(symbol, []), params=params, capital=capital)
        results[symbol] = {
            "status": result["status"],
            "news_items": result["news_items"],
            "trades": len(result["trades"]),
            "window": result.get("window"),
        }
        all_trades.extend(result["trades"])
        if result["equity"]:
            curves.append(pd.Series(dict(result["equity"]), name=symbol))

    if curves:
        combined = pd.concat(curves, axis=1).sort_index().ffill().fillna(capital)
        equity_points = [(int(ts), float(row.sum())) for ts, row in combined.iterrows()]
    else:
        equity_points = []
    perf = metrics.performance(equity_points, all_trades)

    run_id = f"shadow_b_{uuid.uuid4().hex[:8]}"
    status = "no_news" if not news_rows else ("no_signals" if not all_trades else "active_shadow")
    note = (
        "Strategy B shadow replay: catalyst news from the moomoo feed gates Strategy A price/volume entries. "
        "Simulated fills, paper costs, separate ledger. No competition paper orders."
    )
    metrics_payload = {
        **perf,
        "capital": SHADOW_CAPITAL,
        "capital_per_symbol": capital,
        "notional_pct": SHADOW_NOTIONAL_PCT,
        "catalyst_window_hours": CATALYST_WINDOW_HOURS,
    }
    with session() as conn:
        conn.execute(
            "INSERT INTO shadow_runs(id, strategy, symbols, status, metrics_json, note, created_at) VALUES (?,?,?,?,?,?,?)",
            (run_id, STRATEGY_KEY, json.dumps(symbols), status, json.dumps(metrics_payload), note, datetime.now(NY).isoformat()),
        )
        conn.executemany(
            """
            INSERT INTO shadow_trades(run_id, strategy, symbol, side, qty, entry_ts, entry_price,
                                      exit_ts, exit_price, pnl, fees, status, reason, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            [
                (
                    run_id,
                    STRATEGY_KEY,
                    trade["symbol"],
                    trade["side"],
                    trade["qty"],
                    trade["entry_ts"],
                    trade["entry_price"],
                    trade["exit_ts"],
                    trade["exit_price"],
                    trade["pnl"],
                    trade["fees"],
                    "closed",
                    f"{trade['exit_reason']} · catalyst {trade['catalyst_ts']}",
                    datetime.now(NY).isoformat(),
                )
                for trade in all_trades
            ],
        )
    return {
        "run_id": run_id,
        "status": status,
        "note": note,
        "metrics": metrics_payload,
        "per_symbol": results,
        "trades": all_trades,
        "equity": equity_points,
        "news_items_considered": len(news_rows),
    }


def latest_shadow() -> dict | None:
    with session() as conn:
        run = conn.execute("SELECT * FROM shadow_runs WHERE strategy=? ORDER BY created_at DESC LIMIT 1", (STRATEGY_KEY,)).fetchone()
        if run is None:
            return None
        trades = conn.execute(
            "SELECT * FROM shadow_trades WHERE run_id=? ORDER BY entry_ts DESC", (run["id"],)
        ).fetchall()
    return {
        "run_id": run["id"],
        "status": run["status"],
        "created_at": run["created_at"],
        "note": run["note"],
        "metrics": json.loads(run["metrics_json"]),
        "trades": [dict(t) for t in trades],
    }


def intelligence_view() -> dict:
    with session() as conn:
        news = conn.execute("SELECT * FROM news_items ORDER BY ts DESC LIMIT 50").fetchall()
        watch = conn.execute("SELECT * FROM watchlist WHERE strategy='B' AND active=1 ORDER BY updated_at DESC").fetchall()
        state_row = conn.execute("SELECT value FROM system_state WHERE key='intelligence.last_run'").fetchone()
        sentiment_row = conn.execute("SELECT value FROM system_state WHERE key='intelligence.sentiment'").fetchone()
    state = json.loads(state_row["value"]) if state_row else None
    sentiment = json.loads(sentiment_row["value"]) if sentiment_row else None
    shadow = latest_shadow()
    universe = list(settings.universe)
    symbols = list(dict.fromkeys(universe + [w["symbol"] for w in watch]))[:10]
    confirmations = [price_confirmation(symbol) for symbol in symbols]
    alerts = unusual_volume_alerts(list(dict.fromkeys(universe + [w["symbol"] for w in watch])))
    news_payload = []
    for row in news:
        item = dict(row)
        raw = {}
        try:
            raw = json.loads(item.get("raw_json") or "{}")
        except json.JSONDecodeError:
            raw = {}
        item["precision"] = raw.get("precision", "unknown")
        item["catalysts"] = raw.get("catalysts", [])
        item["sentiment_terms"] = raw.get("sentiment_terms", [])
        news_payload.append(item)
    if shadow and shadow["trades"]:
        status = "active_shadow"
    elif news:
        status = "news_only"
    else:
        status = "unavailable"
    return {
        "news": news_payload,
        "watchlist": [dict(w) for w in watch],
        "community": sentiment,
        "unusual_activity": alerts,
        "confirmations": confirmations,
        "shadow": shadow,
        "source": state,
        "status": status,
        "note": (
            "Catalyst news gates price/volume entries; sentiment never triggers a trade. "
            "The shadow ledger is simulated, separate from competition paper performance."
        ),
    }
