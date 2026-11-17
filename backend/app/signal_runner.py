"""Signal-only scheduled run for Strategy A.

Reads the stored 30-minute bar cache, computes the current band state for the
configured universe and records the result as a signal plus a decision. It never
imports the execution engine, never evaluates an order and never calls moomoo.

Idempotency: the run id is derived from the newest bar timestamp, so a repeated or
overlapping trigger for the same bar records one run. `agent_runs.id` is the primary
key and the insert-or-ignore decides which trigger owns the run. A lock file keeps
two local processes from evaluating at the same moment.

CLI: `python -m app.signal_runner` prints the run summary as JSON.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import market_calendar, market_data, strategy_noise_band as strat
from .config import settings
from .db import session
from .watchdog import TIMEFRAME_LIMIT_SECONDS

RUNNER = "signal-runner"
AGENT = "strategy-a-signals"
LOCK_PATH = Path(__file__).resolve().parent.parent.parent / "data" / ".signal_runner.lock"
LOCK_STALE_SECONDS = 15 * 60
RUN_STALE_SECONDS = 20 * 60

ACTION = {"long": "signal_long", "short": "signal_short", "flat": "signal_flat"}


def _iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).isoformat()


def _acquire_lock() -> bool:
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    if LOCK_PATH.exists():
        try:
            age = time.time() - LOCK_PATH.stat().st_mtime
        except OSError:
            age = LOCK_STALE_SECONDS + 1
        if age < LOCK_STALE_SECONDS:
            return False
        try:
            LOCK_PATH.unlink()  # a crashed run left it behind; the age check above bounds the risk
        except OSError:
            return False
    try:
        fd = os.open(str(LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as handle:
        handle.write(f"{os.getpid()} {time.time():.0f}")
    return True


def _release_lock() -> None:
    try:
        LOCK_PATH.unlink()
    except OSError:
        pass


def _snapshot(symbol: str, now: datetime) -> dict:
    bars = market_data.load_bars(symbol, "30m")
    if bars.empty:
        return {"symbol": symbol, "status": "no_data", "detail": "no 30m bars imported"}
    snap = strat.latest_snapshot(bars, strat.Params(), symbol)
    if snap.get("status") != "ready":
        return snap
    age = int(now.timestamp()) - int(snap["ts"])
    limit = TIMEFRAME_LIMIT_SECONDS["30m"]
    snap["bar_age_seconds"] = age
    snap["fresh"] = age <= limit
    snap["stale_limit_seconds"] = limit
    snap["action"] = ACTION.get(snap["implied_signal"], "signal_flat")
    return snap


def _record_signal(run_id: str, snap: dict, now: datetime) -> bool:
    if snap.get("status") != "ready":
        return False
    with session() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO signals(strategy, symbol, bar_ts, action, reason, price, band_upper, band_lower, "
            "vwap, sigma, meta_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                strat.STRATEGY_KEY,
                snap["symbol"],
                int(snap["ts"]),
                snap["action"],
                "scheduled_signal",
                snap["close"],
                snap["band_upper"],
                snap["band_lower"],
                snap["vwap"],
                snap["sigma"],
                json.dumps({"source": RUNNER, "run_id": run_id, "session": snap["session"], "tod": snap["tod"]}),
                _iso(now),
            ),
        )
        return cursor.rowcount > 0


def run_once(now: datetime | None = None, symbols: list[str] | None = None) -> dict:
    """Evaluate the universe once. Returns a JSON-serialisable summary; never raises for expected states."""
    now = (now or datetime.now(market_calendar.NY))
    if now.tzinfo is None:
        now = now.replace(tzinfo=market_calendar.NY)
    now = now.astimezone(market_calendar.NY)
    calendar = market_calendar.session_for(now)
    symbols = symbols or list(settings.universe)

    if not _acquire_lock():
        return {"status": "locked", "detail": "another signal run holds the lock", "evaluated_at": _iso(now)}

    try:
        if not calendar.trading_day:
            run_id = f"signal_A_{now.strftime('%Y%m%d')}_closed"
            with session() as conn:
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO agent_runs(id, agent, role, status, started_at, finished_at, summary, "
                    "source, meta_json) VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        AGENT,
                        "strategy",
                        "skipped",
                        _iso(now),
                        _iso(now),
                        f"skipped: {calendar.phase} ({calendar.date})",
                        RUNNER,
                        json.dumps({"session": calendar.to_dict(), "reason": "market closed"}),
                    ),
                )
                inserted = cursor.rowcount > 0
            return {
                "status": "skipped" if inserted else "duplicate",
                "run_id": run_id,
                "reason": "market closed",
                "session": calendar.to_dict(),
                "evaluated_at": _iso(now),
            }

        snapshots = [_snapshot(symbol, now) for symbol in symbols]
        ready = [snap for snap in snapshots if snap.get("status") == "ready"]
        newest = max((int(snap["ts"]) for snap in ready), default=None)
        run_id = f"signal_A_{newest}" if newest is not None else f"signal_A_{now.strftime('%Y%m%dT%H%M')}"

        started = _iso(now)
        with session() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO agent_runs(id, agent, role, status, started_at, summary, source, meta_json) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (run_id, AGENT, "strategy", "running", started, "", RUNNER, "{}"),
            )
            if cursor.rowcount == 0:
                row = conn.execute("SELECT status, started_at FROM agent_runs WHERE id=?", (run_id,)).fetchone()
                age = 0.0
                if row and row["status"] == "running":
                    try:
                        age = (now - datetime.fromisoformat(row["started_at"])).total_seconds()
                    except ValueError:
                        age = RUN_STALE_SECONDS + 1
                if not row or row["status"] != "running" or age < RUN_STALE_SECONDS:
                    return {
                        "status": "duplicate",
                        "run_id": run_id,
                        "detail": f"already recorded ({row['status'] if row else 'unknown'})",
                        "evaluated_at": _iso(now),
                    }
                conn.execute(
                    "UPDATE agent_runs SET started_at=?, status='running' WHERE id=?", (started, run_id)
                )

        new_signals = sum(_record_signal(run_id, snap, now) for snap in ready)
        stale = [snap["symbol"] for snap in ready if not snap["fresh"]]
        status = "completed" if ready else "failed"
        if ready:
            summary = f"{len(ready)}/{len(symbols)} symbols evaluated; {new_signals} new signal(s)"
            if stale:
                summary += f"; stale: {', '.join(stale)}"
        else:
            summary = "no bars available for the configured universe"
        payload = {
            "status": status,
            "run_id": run_id,
            "symbols": snapshots,
            "new_signals": new_signals,
            "stale": stale,
            "session": calendar.to_dict(),
            "execution": "disabled; no order was evaluated or sent",
        }
        with session() as conn:
            conn.execute(
                "UPDATE agent_runs SET status=?, finished_at=?, summary=?, meta_json=? WHERE id=?",
                (status, _iso(now), summary, json.dumps(payload), run_id),
            )
            conn.execute(
                "INSERT INTO decisions(ts, actor, kind, summary, payload_json) VALUES (?,?,?,?,?)",
                (_iso(now), RUNNER, "signal_run", summary, json.dumps(payload)),
            )
        payload["evaluated_at"] = _iso(now)
        return payload
    finally:
        _release_lock()


def main() -> int:
    result = run_once()
    print(json.dumps(result, indent=1, default=str))
    return 0 if result["status"] in {"completed", "skipped", "duplicate"} else 1


if __name__ == "__main__":
    sys.exit(main())
