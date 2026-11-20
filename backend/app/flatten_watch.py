"""Independent pre-close flatten watchdog (VPS timer, every 5 minutes on weekdays).

It does not depend on the Strategy A signal timer or on the agent's cycle having run:
  * inside the calendar flatten window it creates exit tickets (`ExecutionEngine.flatten_eod`) from the latest
    fresh agent-reported positions, so an agent run only has to claim them;
  * from 10 minutes before the close (and after it) it fails loudly while broker positions are still open,
    or while broker state is too stale to know, so systemd's OnFailure alert fires.

The backend cannot send orders: an exit still needs the MCP agent (or the owner) to place it. This module's job
is to make sure the exit is queued and that a missing exit is never silent.

CLI: `python -m app.flatten_watch` prints one JSON line; exit 0 = fine/nothing to do, 1 = critical.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta

from . import execution, market_calendar, sleeves
from .config import settings

ESCALATE_BEFORE_CLOSE = timedelta(minutes=10)
WATCH_AFTER_CLOSE = timedelta(minutes=30)


def check(now: datetime | None = None, engine: execution.ExecutionEngine | None = None) -> dict:
    now = execution._ny_today(now)
    session = market_calendar.session_for(now)
    window = execution.flatten_window(now)
    start = datetime.fromisoformat(window["start"])
    close = session.rth_close
    if not (session.trading_day and session.calendar_known) or not (start <= now < close + WATCH_AFTER_CLOSE):
        return {"status": "idle", "reason": f"outside the flatten watch ({session.phase})", "critical": False}
    if not settings.delivery_enabled:
        return {"status": "idle", "reason": "paper delivery disabled; no automated exposure to flatten", "critical": False}

    engine = engine or execution.get_engine()
    age = engine.broker.state_age_seconds(now) if hasattr(engine.broker, "state_age_seconds") else 0.0
    fresh = age is not None and age <= execution.dispatch_setting("agent_state_max_age_seconds")
    created = None
    quotes = None
    if window["active"] and fresh:
        quotes = refresh_live_quotes(engine, now)
        created = engine.flatten_eod(now=now)
    every = {s: row for s, row in engine.broker.positions().items() if abs(float(row.get("qty") or 0.0)) > 1e-9}
    overnight = sleeves.overnight_symbols(now)
    # Long positions of an overnight sleeve are meant to stay open; everything else must be flat by the close.
    held = {s: row for s, row in every.items() if s in overnight and float(row.get("qty") or 0.0) > 0}
    positions = {s: row for s, row in every.items() if s not in held}
    late = now >= close - ESCALATE_BEFORE_CLOSE
    known_flat = not fresh and _flat_since_last_snapshot(positions)
    critical = late and (bool(positions) or (not fresh and not known_flat))
    if known_flat and not positions:
        reason = "flat: the last broker snapshot showed no positions and no ticket or fill has happened since"
    elif critical and not fresh:
        reason = f"broker state {'missing' if age is None else f'{age:.0f}s old'} near the close; cannot confirm flat"
    elif critical:
        reason = f"positions still open at {now.strftime('%H:%M')} ET (close {close.strftime('%H:%M')}): {sorted(positions)}"
    elif not (known_flat and not positions):
        reason = "flat" if not positions else f"exit tickets queued for {sorted(positions)}"
    if critical:
        execution._event("execution", "flatten_watch", "critical", reason)
    return {
        "status": "critical" if critical else "ok",
        "reason": reason,
        "critical": critical,
        "positions": positions,
        "held_overnight": sorted(held),
        "state_age_seconds": age,
        "window": window,
        "flatten": created,
        "live_quotes": quotes,
    }


def refresh_live_quotes(engine: execution.ExecutionEngine, now: datetime) -> dict:
    """Last-trade prices (quote-only CLI) for every position the flatten will close, so its retries are checked
    against fresh data instead of the 15:30 ET bar. Best effort: a failure leaves the bars as the reference."""
    from . import moomoo

    overnight = sleeves.overnight_symbols(now)
    symbols = sorted(s for s, row in engine.broker.positions().items()
                     if abs(float(row.get("qty") or 0.0)) > 1e-9 and not (float(row["qty"]) > 0 and s in overnight))
    if not symbols:
        return {"status": "none", "symbols": []}
    try:
        result = moomoo.quote(symbols)
    except Exception as exc:  # noqa: BLE001 - reported, never hidden
        return {"status": "error", "symbols": symbols, "error": str(exc)[:200]}
    if not result.ok:
        return {"status": "error", "symbols": symbols, "error": (result.stderr or "")[-200:]}
    stored = {}
    rows = moomoo.envelope_data(result.payload)
    for row in rows if isinstance(rows, list) else []:
        symbol = str(row.get("code", "")).removeprefix("US.")
        try:
            ts, price = int(float(row["data_time"]) / 1000), float(row["last_price"])
        except (KeyError, TypeError, ValueError):
            continue
        if symbol in symbols and row.get("sec_status", "NORMAL") == "NORMAL" and not row.get("suspension"):
            execution.store_live_quote(symbol, ts, price)
            stored[symbol] = {"ts": ts, "price": price}
    return {"status": "ok" if len(stored) == len(symbols) else "partial", "symbols": symbols, "stored": stored}


def _flat_since_last_snapshot(positions: dict) -> bool:
    """An old snapshot still proves flat when it showed no positions and nothing could have changed since:
    no open ticket and no fill reported after it. Positions only change through tickets (manual broker actions
    by the owner are outside the desk and show up in the next snapshot)."""
    if positions:
        return False
    snapshot = execution._state_updated("execution.broker_positions")
    if snapshot is None:
        return False
    if execution._open_tickets():
        return False
    last_fill = execution._state(execution.LAST_FILL_REPORT_KEY)
    if last_fill and datetime.fromisoformat(last_fill).astimezone(snapshot.tzinfo) > snapshot:
        return False
    return True


def main() -> int:
    result = check()
    print(json.dumps(result, default=str))
    return 1 if result["critical"] else 0


if __name__ == "__main__":
    sys.exit(main())
