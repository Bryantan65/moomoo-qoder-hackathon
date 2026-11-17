from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import pandas as pd

from . import moomoo
from .config import settings
from .db import session

NY = ZoneInfo("America/New_York")
UTC = timezone.utc

KTYPE = {"1m": 1, "1d": 2, "5m": 6, "15m": 7, "30m": 8, "60m": 9}

_FIELD_ALIASES = {
    "time": ("time_key", "time_key_ms", "time", "timestamp", "ts", "date", "datetime", "kline_time"),
    "open": ("open", "open_price", "o"),
    "high": ("high", "high_price", "h"),
    "low": ("low", "low_price", "l"),
    "close": ("close", "close_price", "c", "cur_price"),
    "volume": ("volume", "vol", "v"),
    "turnover": ("turnover", "amount", "turn_over"),
}

_BAR_LIST_KEYS = ("klines", "candles", "bars", "candle_list", "kline_list", "items")


def _pick(row: dict, field: str) -> Any:
    for key in _FIELD_ALIASES[field]:
        if key in row and row[key] is not None:
            return row[key]
    return None


def _to_epoch(value: Any, timeframe: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if v > 1e12:
            return int(v // 1000)
        if v > 1e9:
            return int(v)
        if 19000101 <= v <= 21001231:
            try:
                day = date(int(v) // 10000, int(v) // 100 % 100, int(v) % 100)
            except ValueError:
                return None
            return int(datetime(day.year, day.month, day.day, 16, 0, tzinfo=NY).timestamp())
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return _to_epoch(int(text), timeframe)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            naive = datetime.strptime(text[: len(fmt) + 2], fmt)
            return int(naive.replace(tzinfo=NY).timestamp())
        except ValueError:
            continue
    try:
        parsed = date.fromisoformat(text[:10])
    except ValueError:
        return None
    moment = datetime(parsed.year, parsed.month, parsed.day, 16, 0, tzinfo=NY)
    return int(moment.timestamp())


def _bar_list(payload: Any) -> list[dict]:
    data = moomoo.envelope_data(payload)
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict):
        for key in _BAR_LIST_KEYS:
            candidate = data.get(key)
            if isinstance(candidate, list):
                return [r for r in candidate if isinstance(r, dict)]
        if all(k in data for k in ("open", "close")):
            return [data]
    if isinstance(payload, dict):
        for key in _BAR_LIST_KEYS:
            candidate = payload.get(key)
            if isinstance(candidate, list):
                return [r for r in candidate if isinstance(r, dict)]
    return []


def parse_bars(payload: Any, timeframe: str) -> list[dict]:
    rows: list[dict] = []
    for raw in _bar_list(payload):
        ts = _to_epoch(_pick(raw, "time"), timeframe)
        if ts is None:
            continue
        if timeframe == "1d":
            # moomoo stamps daily bars at 00:00 New York; label them at the session close.
            local = datetime.fromtimestamp(ts, NY)
            ts = int(datetime(local.year, local.month, local.day, 16, 0, tzinfo=NY).timestamp())
        close = _pick(raw, "close")
        if close is None:
            continue
        rows.append(
            {
                "ts": ts,
                "open": float(_pick(raw, "open") or close),
                "high": float(_pick(raw, "high") or close),
                "low": float(_pick(raw, "low") or close),
                "close": float(close),
                "volume": float(_pick(raw, "volume") or 0),
                "turnover": float(_pick(raw, "turnover") or 0),
            }
        )
    rows.sort(key=lambda r: r["ts"])
    return rows


def next_cursor(payload: Any) -> int | None:
    data = moomoo.envelope_data(payload)
    if isinstance(data, dict):
        for key in ("next_time", "nextTime", "next_key"):
            value = data.get(key)
            if value:
                try:
                    return int(value)
                except (TypeError, ValueError):
                    return None
    return None


def upsert_bars(symbol: str, timeframe: str, rows: Iterable[dict], source: str) -> int:
    now = datetime.now(UTC).isoformat()
    payload = [
        (
            symbol,
            timeframe,
            r["ts"],
            r["open"],
            r["high"],
            r["low"],
            r["close"],
            r["volume"],
            r["turnover"],
            source,
            now,
        )
        for r in rows
    ]
    if not payload:
        return 0
    with session() as conn:
        before = conn.total_changes
        conn.executemany(
            """
            INSERT INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, ingested_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(symbol, timeframe, ts) DO UPDATE SET
                open=excluded.open, high=excluded.high, low=excluded.low,
                close=excluded.close, volume=excluded.volume,
                turnover=excluded.turnover, source=excluded.source,
                ingested_at=excluded.ingested_at
            """,
            payload,
        )
        return conn.total_changes - before


def record_import(symbol: str, timeframe: str, requested: str, written: int, status: str, detail: str) -> None:
    now = datetime.now(UTC).isoformat()
    with session() as conn:
        conn.execute(
            """
            INSERT INTO data_imports(symbol, timeframe, requested, rows_written, status, detail, started_at, finished_at)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (symbol, timeframe, requested, written, status, detail[:2000], now, now),
        )


def import_daily(symbol: str) -> int:
    result = moomoo.history_kline(symbol, KTYPE["1d"], end=date.today().isoformat(), num=370)
    if not result.ok:
        record_import(symbol, "1d", "single request", 0, "error", result.stderr or json.dumps(result.payload))
        raise moomoo.MoomooError(result.stderr or f"daily import failed for {symbol}")
    rows = parse_bars(result.payload, "1d")
    written = upsert_bars(symbol, "1d", rows, source="moomoo-cli")
    record_import(symbol, "1d", "single request", written, "ok", f"{len(rows)} parsed")
    return written


def import_intraday(symbol: str, timeframe: str = "30m", max_pages: int = 8) -> int:
    ktype = KTYPE[timeframe]
    end = (date.today() + timedelta(days=1)).isoformat()
    total = 0
    parsed_total = 0
    seen_days: set[date] = set()
    for page in range(max_pages):
        result = moomoo.history_kline(symbol, ktype, end=end, num=370)
        if not result.ok:
            record_import(symbol, timeframe, f"page {page} end={end}", total, "error", result.stderr)
            if page == 0:
                raise moomoo.MoomooError(result.stderr or f"{timeframe} import failed for {symbol}")
            break
        rows = parse_bars(result.payload, timeframe)
        if not rows:
            break
        total += upsert_bars(symbol, timeframe, rows, source="moomoo-cli")
        parsed_total += len(rows)
        days = {datetime.fromtimestamp(r["ts"], NY).date() for r in rows}
        new_days = days - seen_days
        if not new_days:
            break
        seen_days |= days
        oldest = min(days)
        end = (oldest - timedelta(days=1)).isoformat()
    record_import(symbol, timeframe, f"{parsed_total} bars / {len(seen_days)} sessions", total, "ok", "")
    return total


def load_bars(symbol: str, timeframe: str) -> pd.DataFrame:
    with session() as conn:
        frame = pd.read_sql_query(
            "SELECT ts, open, high, low, close, volume, turnover FROM bars "
            "WHERE symbol=? AND timeframe=? ORDER BY ts",
            conn,
            params=(symbol, timeframe),
        )
    if frame.empty:
        return frame
    frame["ts"] = frame["ts"].astype("int64")
    for col in ("open", "high", "low", "close", "volume", "turnover"):
        frame[col] = frame[col].astype(float)
    return frame


def coverage(symbol: str, timeframe: str) -> dict:
    with session() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n, MIN(ts) AS lo, MAX(ts) AS hi FROM bars WHERE symbol=? AND timeframe=?",
            (symbol, timeframe),
        ).fetchone()
    lo = datetime.fromtimestamp(row["lo"], UTC).isoformat() if row["lo"] else None
    hi = datetime.fromtimestamp(row["hi"], UTC).isoformat() if row["hi"] else None
    return {"symbol": symbol, "timeframe": timeframe, "bars": row["n"], "from": lo, "to": hi}
