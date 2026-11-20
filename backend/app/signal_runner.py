"""Signal-only scheduled run for Strategy A.

The run pulls the newest 30-minute bars (best effort, rate limited), computes the
current band state for the configured universe and records the result as a signal
plus a decision. A bar older than the 30-minute freshness limit is never turned
into a signal: the run is recorded as `stale` instead. The runner never imports
the execution engine, never evaluates an order and never calls moomoo for trading.

Idempotency: the run id is derived from the newest bar timestamp, so a repeated or
overlapping trigger for the same bar records one run. `agent_runs.id` is the primary
key and the insert-or-ignore decides which trigger owns the run. A lock file keeps
two local processes from evaluating at the same moment.

CLI: `python -m app.signal_runner` prints the run summary as JSON; `--no-refresh`
evaluates the cached bars only.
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
LOCK_PATH = settings.db_path.parent / ".signal_runner.lock"
LOCK_STALE_SECONDS = 15 * 60
RUN_STALE_SECONDS = 20 * 60
REFRESH_COOLDOWN_SECONDS = 60
REFRESH_PAGES = 2
REFRESH_STATE_KEY = "signal_runner.last_refresh"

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
    snap = strat.latest_snapshot(bars, strat.live_params(), symbol, as_of=now)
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


def _refresh_bars(symbols: list[str], now: datetime) -> dict:
    """Pull the newest 30m bars before evaluating. Failures are reported, never hidden.

    The attempt is stamped in system_state so a retry loop or a manual button cannot
    hammer the moomoo CLI; failed attempts also back off for the same cooldown.
    """
    with session() as conn:
        row = conn.execute("SELECT value FROM system_state WHERE key=?", (REFRESH_STATE_KEY,)).fetchone()
    if row:
        try:
            last = datetime.fromisoformat(row["value"])
        except ValueError:
            last = None
        if last is not None:
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            age = (now - last).total_seconds()
            if 0 <= age < REFRESH_COOLDOWN_SECONDS:
                return {
                    "status": "cooldown",
                    "attempted_at": _iso(now),
                    "rows": {},
                    "errors": {},
                    "detail": f"last refresh {int(age)}s ago",
                }
    rows: dict[str, int] = {}
    errors: dict[str, str] = {}
    for symbol in symbols:
        try:
            rows[symbol] = market_data.import_intraday(symbol, "30m", max_pages=REFRESH_PAGES)
        except Exception as exc:  # CLI or auth failures must be reported per symbol
            errors[symbol] = str(exc)[:500]
    if errors and len(errors) == len(symbols):
        status = "unavailable"
    elif errors:
        status = "partial"
    else:
        status = "ok"
    with session() as conn:
        conn.execute(
            "INSERT INTO system_state(key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (REFRESH_STATE_KEY, _iso(now), _iso(now)),
        )
    return {"status": status, "attempted_at": _iso(now), "rows": rows, "errors": errors}


DAILY_REFRESH_KEY = "signal_runner.daily_refresh"
SLEEVE_REFRESH_WINDOW_SECONDS = 10 * 60


def _refresh_sleeve_bars(now: datetime) -> dict:
    """Bars for the overnight sleeves (DIP/TREND). Daily bars once per day; the 30m decision bar only on the run
    right after it closes. Failures are reported per symbol; a missing bar simply means no decision that day."""
    from . import sleeves

    from . import regime

    symbols = sorted(sleeves.overnight_symbols())
    if not symbols:
        return {"status": "none"}
    daily_symbols = sorted(set(symbols) | set(regime.config()["indexes"]))   # the regime needs QQQ's daily closes too
    result: dict = {"daily": {}, "intraday": {}, "errors": {}}
    today = now.date().isoformat()
    with session() as conn:
        row = conn.execute("SELECT value FROM system_state WHERE key=?", (DAILY_REFRESH_KEY,)).fetchone()
    if not row or row["value"] != today:
        for symbol in daily_symbols:
            try:
                result["daily"][symbol] = market_data.import_daily(symbol)
            except Exception as exc:  # noqa: BLE001 - reported, never hidden
                result["errors"][f"{symbol}:1d"] = str(exc)[:200]
        if not any(key.endswith(":1d") for key in result["errors"]):
            with session() as conn:
                conn.execute(
                    "INSERT INTO system_state(key, value, updated_at) VALUES (?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (DAILY_REFRESH_KEY, today, _iso(now)),
                )
    label = sleeves.decision_bar_ts(now)
    if label is not None and 0 <= int(now.timestamp()) - label < SLEEVE_REFRESH_WINDOW_SECONDS:
        for symbol in symbols:
            try:
                result["intraday"][symbol] = market_data.import_intraday(symbol, "30m", max_pages=1)
            except Exception as exc:  # noqa: BLE001
                result["errors"][f"{symbol}:30m"] = str(exc)[:200]
    result["status"] = "partial" if result["errors"] else "ok"
    return result


def _refresh_sip_bars(now: datetime) -> dict:
    """Bars for today's scout nominations and today's SIP holdings, every run (relative volume needs ~20 sessions
    of history on the first fetch; stops need fresh bars all day)."""
    from . import ai_agents, sleeves

    cfg = sleeves.sip_config()
    if cfg is None:
        return {"status": "disabled"}
    picks = {p["ticker"] for p in ai_agents.sip_nominations(
        now, max_names=cfg["max_names"], min_confidence=cfg["min_confidence"], judgements=cfg["judgements"],
        exclude=sleeves.static_symbols())}
    start = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    with session() as conn:
        held = {row["symbol"] for row in conn.execute(
            "SELECT DISTINCT symbol FROM paper_orders WHERE strategy=? AND created_at >= ?", (cfg["key"], start))}
    result: dict = {"symbols": sorted(picks | held), "rows": {}, "errors": {}}
    for symbol in result["symbols"]:
        try:
            result["rows"][symbol] = market_data.import_intraday(symbol, "30m", max_pages=2)
        except Exception as exc:  # noqa: BLE001 - reported, never hidden
            result["errors"][symbol] = str(exc)[:200]
    result["status"] = "partial" if result["errors"] else "ok"
    return result


SCOUT_OUTCOME_MAX_SYMBOLS = 12   # bounded: each new symbol uses moomoo historical-quote quota


def _refresh_scout_outcome_bars(now: datetime) -> dict:
    """After the regular close: 30m bars for every recent scout pick (both arms) that has none for its session, so
    every pick can be scored, not only the ones the SIP gate let through. One page (~28 sessions) per symbol. A pick
    still unscored after the fetch raises a warning event instead of staying a silent null."""
    from . import memory, risk

    calendar = market_calendar.session_for(now)
    if not calendar.trading_day or now < calendar.rth_close:
        return {"status": "skipped", "detail": "runs after the regular close"}
    day = calendar.date.isoformat()
    symbols = memory.unscored_picks(14, through=day)[:SCOUT_OUTCOME_MAX_SYMBOLS]
    result: dict = {"symbols": symbols, "rows": {}, "errors": {}}
    for symbol in symbols:
        try:
            result["rows"][symbol] = market_data.import_intraday(symbol, "30m", max_pages=1)
        except Exception as exc:  # noqa: BLE001 - reported, never hidden
            result["errors"][symbol] = str(exc)[:200]
    still = sorted(set(symbols) & set(memory.unscored_picks(14, through=day)))
    result["still_unscored"] = still
    if still:
        risk.record_event("scout", "scout_bars_missing", "warning",
                          f"no 30m bars after the post-close fetch for: {', '.join(still)}")
    result["status"] = "none" if not symbols else ("partial" if result["errors"] or still else "ok")
    return result


def _refresh_owner_bars(now: datetime) -> dict:
    """30m bars for active owner picks every run (entry cap and stop need fresh completed bars)."""
    from . import sleeves

    symbols = sorted(sleeves.owner_picks(now))
    result: dict = {"symbols": symbols, "rows": {}, "errors": {}}
    for symbol in symbols:
        try:
            result["rows"][symbol] = market_data.import_intraday(symbol, "30m", max_pages=1)
        except Exception as exc:  # noqa: BLE001 - reported, never hidden (e.g. not listed yet)
            result["errors"][symbol] = str(exc)[:200]
    result["status"] = "none" if not symbols else ("partial" if result["errors"] else "ok")
    return result


def _default_symbols() -> list[str]:
    """Strategy A snapshots: its live symbols plus the original three ETFs (dashboard continuity)."""
    from . import strategy_noise_band as strat

    wanted = [*strat.live_symbols(), "SPY", "QQQ", "IWM"]
    return [s for s in dict.fromkeys(wanted) if s in settings.universe]


def run_once(now: datetime | None = None, symbols: list[str] | None = None, refresh: bool = True) -> dict:
    """Evaluate the universe once. Returns a JSON-serialisable summary; never raises for expected states."""
    now = (now or datetime.now(market_calendar.NY))
    if now.tzinfo is None:
        now = now.replace(tzinfo=market_calendar.NY)
    now = now.astimezone(market_calendar.NY)
    calendar = market_calendar.session_for(now)
    symbols = symbols or _default_symbols()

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

        refresh_result: dict = (
            _refresh_bars(symbols, now)
            if refresh
            else {"status": "skipped", "detail": "refresh not requested; cached bars only"}
        )
        sleeve_refresh = _refresh_sleeve_bars(now) if refresh else {"status": "skipped"}
        sip_refresh = _refresh_sip_bars(now) if refresh else {"status": "skipped"}
        owner_refresh = _refresh_owner_bars(now) if refresh else {"status": "skipped"}
        scout_refresh = _refresh_scout_outcome_bars(now) if refresh else {"status": "skipped"}
        snapshots = [_snapshot(symbol, now) for symbol in symbols]
        ready = [snap for snap in snapshots if snap.get("status") == "ready"]
        fresh = [snap for snap in ready if snap.get("fresh")]
        stale = [snap["symbol"] for snap in ready if not snap.get("fresh")]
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

        new_signals = sum(_record_signal(run_id, snap, now) for snap in fresh)
        if fresh:
            status = "completed"
            summary = f"{len(fresh)}/{len(symbols)} fresh symbols evaluated; {new_signals} new signal(s)"
            if stale:
                summary += f"; stale, not recorded: {', '.join(stale)}"
        elif ready:
            status = "stale"
            limit = TIMEFRAME_LIMIT_SECONDS["30m"]
            summary = (
                f"no fresh 30m bar within {limit}s; {len(stale)} cached symbol(s) skipped, "
                "no signal recorded, no action taken"
            )
        else:
            status = "failed"
            summary = "no bars available for the configured universe"
        if refresh_result["status"] in {"unavailable", "partial"}:
            summary += f"; refresh {refresh_result['status']} ({len(refresh_result['errors'])} error(s))"
        payload = {
            "status": status,
            "run_id": run_id,
            "actionable": new_signals > 0,
            "signals_recorded": new_signals,
            "stale": stale,
            "refresh": refresh_result,
            "sleeve_refresh": sleeve_refresh,
            "sip_refresh": sip_refresh,
            "owner_refresh": owner_refresh,
            "scout_outcome_refresh": scout_refresh,
            "symbols": snapshots,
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


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--help" in args or "-h" in args:
        print("usage: python -m app.signal_runner [--no-refresh]")
        return 0
    result = run_once(refresh="--no-refresh" not in args)
    print(json.dumps(result, indent=1, default=str))
    return 0 if result["status"] in {"completed", "stale", "skipped", "duplicate"} else 1


if __name__ == "__main__":
    sys.exit(main())
