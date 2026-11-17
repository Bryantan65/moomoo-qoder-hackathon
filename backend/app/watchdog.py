from __future__ import annotations

from datetime import datetime, time as dtime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .db import session

NY = ZoneInfo("America/New_York")
RTH_OPEN = dtime(9, 30)
RTH_CLOSE = dtime(16, 10)
TIMEFRAME_LIMIT_SECONDS = {"30m": 2700, "1d": 4 * 86400}


def _market_phase(now: datetime) -> str:
    if now.weekday() >= 5:
        return "weekend"
    current = now.time()
    if current < RTH_OPEN:
        return "premarket"
    if current < RTH_CLOSE:
        return "open"
    return "closed"


def data_health(now: datetime | None = None) -> dict[str, Any]:
    """Read-only freshness watchdog for the local bar cache. No orders, no broker calls."""
    now = now or datetime.now(NY)
    if now.tzinfo is None:
        now = now.replace(tzinfo=NY)
    now = now.astimezone(NY)
    phase = _market_phase(now)
    with session() as conn:
        rows = conn.execute(
            "SELECT symbol, timeframe, MAX(ts) AS ts FROM bars GROUP BY symbol, timeframe ORDER BY symbol, timeframe"
        ).fetchall()

    streams: list[dict[str, Any]] = []
    stale = 0
    missing = 0
    for row in rows:
        timeframe = row["timeframe"]
        latest = row["ts"]
        if latest is None:
            missing += 1
            streams.append({"symbol": row["symbol"], "timeframe": timeframe, "status": "no_data"})
            continue
        ts = datetime.fromtimestamp(int(latest), tz=timezone.utc)
        age = int((now - ts.astimezone(NY)).total_seconds())
        limit = TIMEFRAME_LIMIT_SECONDS.get(timeframe, 4 * 86400)
        is_stale = phase == "open" and timeframe == "30m" and age > limit
        if is_stale:
            stale += 1
        streams.append(
            {
                "symbol": row["symbol"],
                "timeframe": timeframe,
                "latest": ts.astimezone(NY).isoformat(),
                "age_seconds": age,
                "limit_seconds": limit,
                "status": "stale" if is_stale else "ok",
            }
        )

    if not streams:
        status = "no_data"
        note = "The bar cache is empty; import bars before relying on freshness."
    elif stale:
        status = "stale"
        note = f"{stale} intraday stream(s) older than the watchdog limit while the market is open."
    else:
        status = "ok"
        note = (
            "Regular hours have not started; the prior session close is not stale."
            if phase != "open"
            else "All intraday streams are inside the watchdog limit."
        )
    return {
        "checked_at": now.isoformat(),
        "phase": phase,
        "status": status,
        "stale_streams": stale,
        "missing_streams": missing,
        "streams": streams,
        "note": note,
    }
