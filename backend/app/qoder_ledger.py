"""Qoder run ledger: every Qoder cloud session recorded in `agent_runs` (python -m app.qoder_ledger).

Reads GET /cloud/sessions (read-only) and upserts one row per session: agent, role, status, start/end, credits from
the session's own `usage` record, title, deployment and agent version. Nothing else is stored: never environment
variables, resources, events or message content. The dashboard and the judges see Qoder's real run count and cost.

Token: same as memory_sync ($CREDENTIALS_DIRECTORY/qoder-pat via systemd LoadCredential, or QODER_PAT_FILE). Never
logged; errors are reported by type only.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from typing import Callable

from .db import init_db, session

SOURCE = "qoder_api"
MAX_PAGES = 30
ROLES = {
    "paper execution agent": "execution",
    "market research agent": "research",
    "market research (shadow, no memory)": "research_shadow",
    "desk advisor": "advisor",
    "catalyst skeptic": "skeptic",
    "market intelligence agent": "intelligence",
}


def _role(name: str) -> str:
    return ROLES.get(name.strip().lower(), "other")


def _slug(name: str) -> str:
    return "-".join("".join(ch if ch.isalnum() else " " for ch in name.lower()).split()) or "unknown"


def row_for(item: dict) -> dict | None:
    """Map one API session to an agent_runs row. Only whitelisted metadata survives."""
    sid = str(item.get("id") or "")
    if not sid.startswith("sess_"):
        return None
    agent = item.get("agent") if isinstance(item.get("agent"), dict) else {}
    name = str(agent.get("name") or "Qoder agent")
    usage = item.get("usage") if isinstance(item.get("usage"), dict) else {}

    def credit(key: str) -> float | None:
        try:
            return round(float(usage[key]), 4)
        except (KeyError, TypeError, ValueError):
            return None

    status = str(item.get("status") or "unknown")
    meta = {
        "agent_name": name,
        "agent_id": agent.get("id"),
        "agent_version": agent.get("version"),
        "deployment_id": item.get("deployment_id"),
        "model_credits": credit("model_credits"),
        "sandbox_credits": credit("sandbox_runtime_credits"),
        "trigger": "scheduled" if item.get("deployment_id") else "manual",
    }
    return {
        "id": sid, "agent": _slug(name), "role": _role(name), "status": status,
        "started_at": str(item.get("created_at") or ""),
        "finished_at": None if status == "running" else item.get("updated_at"),
        "credits": credit("total_credits"),
        "summary": str(item.get("title") or "")[:200],
        "session_id": sid, "source": SOURCE, "meta_json": json.dumps(meta),
    }


def fetch_sessions(call: Callable[[str], dict]) -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()
    after = None
    for _ in range(MAX_PAGES):
        page = call("/sessions?limit=100" + (f"&after_id={after}" if after else ""))
        data = [p for p in (page.get("data") or []) if isinstance(p, dict) and p.get("id") not in seen]
        if not data:
            break
        items += data
        seen.update(p["id"] for p in data)
        if not page.get("has_more"):
            break
        after = page.get("last_id") or data[-1]["id"]
    return items


def store(rows: list[dict]) -> dict:
    """Upsert rows. A session already recorded under another id (older ingest paths) is left alone, not doubled."""
    inserted = updated = skipped = 0
    with session() as conn:
        legacy = {r["session_id"] for r in conn.execute(
            "SELECT session_id FROM agent_runs WHERE session_id IS NOT NULL AND source != ?", (SOURCE,))}
        for row in rows:
            if row["session_id"] in legacy:
                skipped += 1
                continue
            exists = conn.execute("SELECT 1 FROM agent_runs WHERE id=?", (row["id"],)).fetchone()
            conn.execute(
                "INSERT INTO agent_runs(id, agent, role, status, started_at, finished_at, credits, summary, session_id, "
                "source, meta_json) VALUES (:id,:agent,:role,:status,:started_at,:finished_at,:credits,:summary,"
                ":session_id,:source,:meta_json) ON CONFLICT(id) DO UPDATE SET status=excluded.status, "
                "finished_at=excluded.finished_at, credits=excluded.credits, summary=excluded.summary, "
                "meta_json=excluded.meta_json", row)
            updated += 1 if exists else 0
            inserted += 0 if exists else 1
    return {"inserted": inserted, "updated": updated, "skipped_legacy": skipped}


def _set_state(value: dict) -> None:
    with session() as conn:
        conn.execute("INSERT INTO system_state(key, value, updated_at) VALUES ('qoder_ledger.last',?,?) ON CONFLICT(key) "
                     "DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                     (json.dumps(value), datetime.now(timezone.utc).isoformat()))


def sync(call: Callable[[str], dict] | None = None) -> dict:
    if call is None:
        from . import memory_sync

        token = memory_sync._token()

        def call(path: str) -> dict:
            return memory_sync._call("GET", path, token)
    try:
        rows = [r for r in (row_for(i) for i in fetch_sessions(call)) if r]
        result = {"status": "ok", "sessions": len(rows), **store(rows)}
    except Exception as exc:  # noqa: BLE001 - type only: a message could echo a request header
        result = {"status": "error", "error": type(exc).__name__}
    result["at"] = datetime.now(timezone.utc).isoformat()
    _set_state(result)
    return result


def summary(recent: int = 25) -> dict:
    """Ledger rollup for the dashboard: totals by agent and by NY day, plus the latest runs."""
    with session() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, agent, role, status, started_at, finished_at, credits, summary, meta_json FROM agent_runs "
            "WHERE source=? ORDER BY started_at DESC", (SOURCE,))]
        last = conn.execute("SELECT value FROM system_state WHERE key='qoder_ledger.last'").fetchone()
    by_agent: dict[str, dict] = defaultdict(lambda: {"runs": 0, "credits": 0.0, "scheduled": 0, "last_run": None})
    by_day: dict[str, dict] = defaultdict(lambda: {"runs": 0, "credits": 0.0})
    for r in rows:
        meta = json.loads(r.pop("meta_json") or "{}")
        r["agent_name"] = meta.get("agent_name")
        r["agent_version"] = meta.get("agent_version")
        r["trigger"] = meta.get("trigger")
        a = by_agent[r["agent_name"] or r["agent"]]
        a["runs"] += 1
        a["credits"] += r["credits"] or 0.0
        a["scheduled"] += 1 if r["trigger"] == "scheduled" else 0
        a["last_run"] = max(filter(None, [a["last_run"], r["started_at"]]), default=None)
        a["role"] = r["role"]
        d = by_day[(r["started_at"] or "")[:10]]
        d["runs"] += 1
        d["credits"] += r["credits"] or 0.0
    return {
        "source": "Qoder API GET /cloud/sessions (session usage records)",
        "last_sync": json.loads(last["value"]) if last else None,
        "totals": {"runs": len(rows), "credits": round(sum(r["credits"] or 0 for r in rows), 2),
                   "agents": len(by_agent)},
        "by_agent": sorted(({"agent": k, **{**v, "credits": round(v["credits"], 2)}} for k, v in by_agent.items()),
                           key=lambda x: -x["credits"]),
        "by_day": [{"day": k, "runs": v["runs"], "credits": round(v["credits"], 2)} for k, v in sorted(by_day.items())],
        "recent": rows[:recent],
    }


def main() -> int:
    init_db()
    result = sync()
    print(json.dumps(result))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
