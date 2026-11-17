from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import market_calendar
from .db import session

NY = market_calendar.NY
TIMEFRAME_LIMIT_SECONDS = {"30m": 2700, "1d": 4 * 86400}


def _market_phase(now: datetime) -> str:
    """Exchange-aware phase: premarket, open, after_hours, closed, weekend or holiday."""
    return market_calendar.phase_for(now)


def data_health(now: datetime | None = None) -> dict[str, Any]:
    """Read-only freshness watchdog for the local bar cache. No orders, no broker calls."""
    now = now or datetime.now(NY)
    if now.tzinfo is None:
        now = now.replace(tzinfo=NY)
    now = now.astimezone(NY)
    calendar = market_calendar.session_for(now)
    phase = calendar.phase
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
        is_stale = phase in market_calendar.TRADING_PHASES and timeframe == "30m" and age > limit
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
        note = f"{stale} intraday stream(s) older than the watchdog limit during the {phase.replace('_', '-')} session."
    else:
        status = "ok"
        note = (
            f"No freshness check while the session is {phase}."
            if phase not in market_calendar.TRADING_PHASES
            else "All intraday streams are inside the watchdog limit."
        )
    return {
        "checked_at": now.isoformat(),
        "phase": phase,
        "session": calendar.to_dict(),
        "status": status,
        "stale_streams": stale,
        "missing_streams": missing,
        "streams": streams,
        "note": note,
    }
