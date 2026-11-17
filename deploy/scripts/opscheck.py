#!/usr/bin/env python3
"""Read-only health check for the VPS desk.

Checks the backend health, the moomoo CLI session, the safety invariants, the freshness of
market data, whether the Strategy A timer actually ran for the latest bar, and the age of the
nightly backup. Writes one JSON line per run and optionally posts to ALERT_WEBHOOK_URL.

Exit code: 0 when nothing critical, 1 when any check is critical.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_URL = os.environ.get("DESK_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
BACKUP_DIR = Path(os.environ.get("DESK_BACKUP_DIR", "/var/backups/tradingdesk"))
LOG_PATH = Path(os.environ.get("DESK_OPS_LOG", "/var/log/tradingdesk/opscheck.jsonl"))
DB_DIR = Path(os.environ.get("DESK_DB_DIR", "/opt/tradingdesk/data"))
WEBHOOK = os.environ.get("ALERT_WEBHOOK_URL", "").strip()

BAR_MINUTES = 30
STALE_AFTER = timedelta(minutes=40)   # a completed bar older than this during RTH means the data link is stale
MISSED_AFTER = timedelta(minutes=45)  # one signal cycle + slack
BACKUP_MAX_AGE = timedelta(hours=30)

checks: list[dict] = []


def record(name: str, ok: bool, detail: str, severity: str = "critical") -> None:
    checks.append({"check": name, "ok": ok, "severity": severity, "detail": detail})


def get_json(path: str) -> dict:
    with urllib.request.urlopen(f"{BASE_URL}{path}", timeout=8) as response:
        return json.loads(response.read().decode("utf-8"))


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def check_market_data(health: dict, now: datetime) -> bool:
    """Record the data-freshness check and return whether the regular session is open.

    Judge freshness by the newest 30m bar that is not stamped in the future. The generic
    latest_bar can be a daily bar labelled at today's close, which would keep the check green
    for hours after the intraday feed stopped.
    """
    session = health.get("session", {})
    rth = bool(session.get("is_rth"))
    latest_closed = parse_ts(health.get("latest_closed_30m"))
    if rth and latest_closed is None:
        record("market_data", False, "no closed 30m bar reported (latest_closed_30m) during RTH")
    elif rth:
        bar_close = latest_closed + timedelta(minutes=BAR_MINUTES)
        stale = now > bar_close + STALE_AFTER
        record(
            "market_data",
            not stale,
            f"latest_closed_30m={latest_closed.isoformat()} closes={bar_close.isoformat()} now={now.isoformat()}",
        )
    else:
        record("market_data", True, f"skipped (is_rth={rth})", severity="info")
    return rth


def main() -> int:
    now = datetime.now(timezone.utc)

    try:
        health = get_json("/api/health")
    except Exception as exc:  # noqa: BLE001 - any failure means the service is down
        record("backend", False, f"/api/health unreachable: {exc}")
        return finish(now)

    record("backend", True, f"status={health.get('status')} db={health.get('db')}")

    execution = health.get("execution", {})
    safe = (
        execution.get("delivery_enabled") is False
        and execution.get("allow_order_submission") is False
        and execution.get("automation_enabled") is False
        and execution.get("mode") == "dry_run"
    )
    record(
        "safety_invariants",
        safe,
        f"mode={execution.get('mode')} delivery={execution.get('delivery_enabled')} "
        f"allow_orders={execution.get('allow_order_submission')} automation={execution.get('automation_enabled')}",
    )

    cli = health.get("moomoo_cli", {})
    record("moomoo_cli", bool(cli.get("logged_in")), f"logged_in={cli.get('logged_in')} error={cli.get('error')}")

    rth = check_market_data(health, now)

    if rth:
        try:
            agents = get_json("/api/agents")
            runs = [r for r in agents.get("runs", []) if r.get("agent") == "strategy-a-signals"]
            finished = parse_ts(runs[0].get("finished_at")) if runs else None
            if finished is None:
                record("signal_run", False, "no strategy-a-signals run recorded", severity="critical")
            else:
                age = now - finished
                record(
                    "signal_run",
                    age <= MISSED_AFTER,
                    f"last completed signal run {finished.isoformat()} ({int(age.total_seconds() // 60)} min ago)",
                )
        except Exception as exc:  # noqa: BLE001
            record("signal_run", False, f"/api/agents unreachable: {exc}")
    else:
        record("signal_run", True, f"skipped (is_rth={rth})", severity="info")

    backups = sorted(BACKUP_DIR.glob("trading-*.db.gz"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not backups:
        record("backup", False, f"no backup found in {BACKUP_DIR}", severity="warning")
    else:
        age = timedelta(seconds=time.time() - backups[0].stat().st_mtime)
        record("backup", age <= BACKUP_MAX_AGE, f"newest {backups[0].name} ({int(age.total_seconds() // 3600)} h ago)", severity="warning")

    usage = shutil.disk_usage(str(DB_DIR))
    free_pct = usage.free / usage.total * 100
    record("disk", free_pct >= 15, f"{free_pct:.1f}% free on {DB_DIR}", severity="warning" if free_pct >= 8 else "critical")

    return finish(now)


def finish(now: datetime) -> int:
    critical = [c for c in checks if not c["ok"] and c["severity"] == "critical"]
    warnings = [c for c in checks if not c["ok"] and c["severity"] == "warning"]
    status = "critical" if critical else ("warning" if warnings else "ok")
    entry = {"ts": now.isoformat(), "status": status, "checks": checks}

    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry) + "\n")
    except OSError as exc:
        print(f"opscheck: cannot write {LOG_PATH}: {exc}", file=sys.stderr)

    print(json.dumps(entry, indent=1))

    if status != "ok" and WEBHOOK:
        body = json.dumps({"text": f"tradingdesk opscheck {status}: " + "; ".join(
            f"{c['check']}: {c['detail']}" for c in checks if not c["ok"] and c["severity"] != "info"
        )}).encode("utf-8")
        try:
            request = urllib.request.Request(WEBHOOK, data=body, headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(request, timeout=10).read()
        except Exception as exc:  # noqa: BLE001 - alerting must never crash the check
            print(f"opscheck: webhook failed: {exc}", file=sys.stderr)

    return 1 if critical else 0


if __name__ == "__main__":
    sys.exit(main())
