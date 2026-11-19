"""Desk Advisor intake: recommendations, owner decisions, setting overrides and approved lessons.

The Qoder Desk Advisor agent (read-only, intel token) proposes; the owner decides in the dashboard (control token);
this module applies. What an approval can change is deliberately small:

  * kind "setting":     one allowlisted config path, validated against hard bounds. Applied as a DB override from the
                        next session that has not opened yet (never mid-session). Revertible.
  * kind "lesson":      a short owner-approved lesson that becomes part of the agents' memory brief.
  * kind "instruction" / "code": stored for a human build; approval only marks it "approved_for_build".

Risk limits (risk.py, execution.EXECUTION_LIMITS) are not in the allowlist and cannot be reached from here.
Agent text is stored as data; it is never executed or promoted into configuration except through the allowlist.
"""
from __future__ import annotations

import copy
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import market_calendar
from .db import session

NY = market_calendar.NY
MAX_PENDING = 5
MAX_PER_DAY = 6
COMPETITION_LAST_DAY = date(2026, 12, 31)


# ------------------------------------------------------------------ allowlist
def _num(lo: float, hi: float, integer: bool = False) -> Callable[[Any], Any]:
    def check(value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("must be a number")
        if integer and float(value) != int(value):
            raise ValueError("must be a whole number")
        if not lo <= float(value) <= hi:
            raise ValueError(f"must be between {lo:g} and {hi:g}")
        return int(value) if integer else float(value)
    return check


def _dates(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > 10:
        raise ValueError("must be a list of at most 10 dates")
    out = []
    for item in value:
        day = date.fromisoformat(str(item))
        if day.weekday() >= 5 or day > COMPETITION_LAST_DAY:
            raise ValueError(f"{day} must be a weekday on or before {COMPETITION_LAST_DAY}")
        out.append(day.isoformat())
    return sorted(set(out))


SETTINGS: dict[str, dict] = {
    "overnight_sizing.max_position": {"check": _num(0.05, 0.25), "allowed": "0.05-0.25 of equity per name"},
    "overnight_sizing.size_down_equity": {"check": _num(90_000, 100_000), "allowed": "$90,000-$100,000"},
    "overnight_flatten.dates": {"check": _dates, "allowed": "up to 10 weekday dates (YYYY-MM-DD)"},
    "sleeves.SIP.min_confidence": {"check": _num(0.5, 0.9), "allowed": "0.5-0.9"},
    "sleeves.SIP.min_rvol": {"check": _num(1.0, 3.0), "allowed": "1.0-3.0"},
    "sleeves.SIP.max_names": {"check": _num(1, 3, integer=True), "allowed": "1-3"},
}


def _get(raw: dict, path: str) -> Any:
    node: Any = raw
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _put(raw: dict, path: str, value: Any) -> None:
    parts = path.split(".")
    node = raw
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


# ------------------------------------------------------------------ storage
def _ensure(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS advisor_recommendations (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, "
        "received_at TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, payload_json TEXT NOT NULL, "
        "status TEXT NOT NULL, decided_at TEXT, decision_note TEXT, effective_from TEXT, reverted_at TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS settings_overrides (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, "
        "value_json TEXT NOT NULL, previous_json TEXT, effective_from TEXT NOT NULL, recommendation_id INTEGER, "
        "created_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS agent_notes (id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT NOT NULL, "
        "session_date TEXT NOT NULL, content TEXT NOT NULL, received_at TEXT NOT NULL, UNIQUE(role, session_date))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS advisor_lessons (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, "
        "evidence_json TEXT, recommendation_id INTEGER, approved_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1)"
    )


def _now(now: datetime | None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(NY)


def next_unopened_session(now: datetime | None = None) -> date:
    """The first trading date whose regular open is still ahead (today if before 09:30 ET on a trading day)."""
    now = _now(now)
    day = now.date()
    for _ in range(15):
        cal = market_calendar.session_for(datetime(day.year, day.month, day.day, 12, 0, tzinfo=NY))
        if cal.trading_day and now < cal.rth_open:
            return day
        day += timedelta(days=1)
    return day


def overlay(raw: dict, now: datetime | None = None) -> dict:
    """Config with owner-approved overrides whose effective date has arrived. Returns `raw` itself when none apply."""
    today = _now(now).date().isoformat()
    with session() as conn:
        _ensure(conn)
        rows = conn.execute(
            "SELECT path, value_json FROM settings_overrides WHERE active=1 AND effective_from<=? ORDER BY id", (today,)
        ).fetchall()
    if not rows:
        return raw
    merged = copy.deepcopy(raw)
    for row in rows:
        if row["path"] in SETTINGS:
            _put(merged, row["path"], json.loads(row["value_json"]))
    return merged


def settings_view(raw: dict, now: datetime | None = None) -> list[dict]:
    current = overlay(raw, now)
    return [{"path": p, "value": _get(current, p), "allowed": spec["allowed"]} for p, spec in SETTINGS.items()]


# ------------------------------------------------------------------ intake
class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evidence(Strict):
    metric: str = Field(max_length=160)
    value: str = Field(max_length=300)
    n: int | None = Field(default=None, ge=0)
    source: str = Field(max_length=200)


class SettingChange(Strict):
    path: str = Field(max_length=80)
    value: Any


class Recommendation(Strict):
    schema_version: Literal["rec.v1"]
    run_id: str = Field(pattern=r"^adv_[0-9]{8}_[A-Za-z0-9]{4,32}$")
    kind: Literal["setting", "lesson", "instruction", "code"]
    title: str = Field(min_length=5, max_length=140)
    rationale: str = Field(min_length=20, max_length=2000)
    evidence: list[Evidence] = Field(min_length=1, max_length=8)
    risk: str = Field(min_length=5, max_length=600)
    expected_effect: str = Field(max_length=400)
    setting: SettingChange | None = None
    lesson_text: str | None = Field(default=None, max_length=400)
    target: str | None = Field(default=None, max_length=120)
    proposal: str | None = Field(default=None, max_length=4000)


def submit(payload: dict, raw: dict, now: datetime | None = None) -> tuple[int, dict]:
    """(http status, body). Rejections name field locations, never echo values."""
    now = _now(now)
    try:
        rec = Recommendation.model_validate(payload)
    except ValidationError as exc:
        return 422, {"status": "rejected", "errors": [".".join(str(p) for p in e["loc"]) + ": " + e["msg"] for e in exc.errors()]}
    errors: list[str] = []
    if rec.kind == "setting":
        if rec.setting is None or rec.setting.path not in SETTINGS:
            errors.append("setting.path: not an adjustable setting")
        else:
            try:
                value = SETTINGS[rec.setting.path]["check"](rec.setting.value)
            except (ValueError, TypeError) as exc:
                errors.append(f"setting.value: {exc}")
            else:
                if value == _get(overlay(raw, now), rec.setting.path):
                    errors.append("setting.value: equals the current value")
                payload = {**payload, "setting": {"path": rec.setting.path, "value": value}}
    elif rec.kind == "lesson" and not rec.lesson_text:
        errors.append("lesson_text: required for a lesson")
    elif rec.kind in {"instruction", "code"} and not (rec.target and rec.proposal):
        errors.append("target/proposal: required for instruction and code recommendations")
    if errors:
        return 422, {"status": "rejected", "errors": errors}
    day = now.date().isoformat()
    with session() as conn:
        _ensure(conn)
        if conn.execute("SELECT 1 FROM advisor_recommendations WHERE run_id=? AND title=?", (rec.run_id, rec.title)).fetchone():
            return 409, {"status": "duplicate"}
        pending = conn.execute("SELECT COUNT(*) FROM advisor_recommendations WHERE status='pending'").fetchone()[0]
        today = conn.execute("SELECT COUNT(*) FROM advisor_recommendations WHERE substr(received_at,1,10)=?", (day,)).fetchone()[0]
        if pending >= MAX_PENDING:
            return 429, {"status": "rejected", "errors": [f"{pending} recommendations already await a decision"]}
        if today >= MAX_PER_DAY:
            return 429, {"status": "rejected", "errors": [f"daily limit of {MAX_PER_DAY} recommendations reached"]}
        cur = conn.execute(
            "INSERT INTO advisor_recommendations(run_id, received_at, kind, title, payload_json, status) VALUES (?,?,?,?,?,?)",
            (rec.run_id, now.isoformat(), rec.kind, rec.title, json.dumps(payload, default=str), "pending"))
        return 201, {"status": "pending", "id": cur.lastrowid}


# ------------------------------------------------------------------ owner decisions
def decide(rec_id: int, action: str, note: str, raw: dict, now: datetime | None = None) -> tuple[int, dict]:
    now = _now(now)
    if action not in {"approve", "reject"}:
        return 422, {"error": "action must be approve or reject"}
    with session() as conn:
        _ensure(conn)
        row = conn.execute("SELECT * FROM advisor_recommendations WHERE id=?", (rec_id,)).fetchone()
        if row is None:
            return 404, {"error": "not found"}
        if row["status"] != "pending":
            return 409, {"error": f"already {row['status']}"}
        payload = json.loads(row["payload_json"])
        if action == "reject":
            conn.execute("UPDATE advisor_recommendations SET status='rejected', decided_at=?, decision_note=? WHERE id=?",
                         (now.isoformat(), note[:500], rec_id))
            return 200, {"status": "rejected"}
        status, effective = "approved", None
        if row["kind"] == "setting":
            path, value = payload["setting"]["path"], payload["setting"]["value"]
            value = SETTINGS[path]["check"](value)  # re-validate at decision time
            effective = next_unopened_session(now).isoformat()
            previous = _get(overlay(raw, now), path)
            conn.execute(
                "INSERT INTO settings_overrides(path, value_json, previous_json, effective_from, recommendation_id, created_at) "
                "VALUES (?,?,?,?,?,?)", (path, json.dumps(value), json.dumps(previous), effective, rec_id, now.isoformat()))
        elif row["kind"] == "lesson":
            conn.execute("INSERT INTO advisor_lessons(text, evidence_json, recommendation_id, approved_at) VALUES (?,?,?,?)",
                         (payload["lesson_text"], json.dumps(payload.get("evidence")), rec_id, now.isoformat()))
        else:
            status = "approved_for_build"
        conn.execute("UPDATE advisor_recommendations SET status=?, decided_at=?, decision_note=?, effective_from=? WHERE id=?",
                     (status, now.isoformat(), note[:500], effective, rec_id))
        return 200, {"status": status, "effective_from": effective}


def revert(rec_id: int, now: datetime | None = None) -> tuple[int, dict]:
    """Owner undo: deactivates the override (immediately) or retires the lesson."""
    now = _now(now)
    with session() as conn:
        _ensure(conn)
        row = conn.execute("SELECT kind, status FROM advisor_recommendations WHERE id=?", (rec_id,)).fetchone()
        if row is None:
            return 404, {"error": "not found"}
        if row["status"] != "approved":
            return 409, {"error": f"cannot revert a {row['status']} recommendation"}
        conn.execute("UPDATE settings_overrides SET active=0 WHERE recommendation_id=?", (rec_id,))
        conn.execute("UPDATE advisor_lessons SET active=0 WHERE recommendation_id=?", (rec_id,))
        conn.execute("UPDATE advisor_recommendations SET status='reverted', reverted_at=? WHERE id=?", (now.isoformat(), rec_id))
    return 200, {"status": "reverted"}


# ------------------------------------------------------------------ reads
def recommendations(limit: int = 50) -> list[dict]:
    with session() as conn:
        _ensure(conn)
        rows = [dict(r) for r in conn.execute("SELECT * FROM advisor_recommendations ORDER BY id DESC LIMIT ?", (limit,))]
    for row in rows:
        row["payload"] = json.loads(row.pop("payload_json"))
    return rows


def lessons(active_only: bool = True) -> list[dict]:
    with session() as conn:
        _ensure(conn)
        sql = "SELECT id, text, recommendation_id, approved_at, active FROM advisor_lessons"
        sql += " WHERE active=1" if active_only else ""
        return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC")]


def overrides() -> list[dict]:
    with session() as conn:
        _ensure(conn)
        return [dict(r) for r in conn.execute("SELECT * FROM settings_overrides ORDER BY id DESC")]


# ------------------------------------------------------------------ agent notes (episodic, agent-authored)
NOTE_ROLES = ("research", "skeptic", "advisor")


class AgentNote(Strict):
    role: Literal["research", "skeptic", "advisor"]
    session_date: date
    content: str = Field(min_length=10, max_length=6000)


def add_note(payload: dict, now: datetime | None = None) -> tuple[int, dict]:
    """One note per role per session date (a later post replaces it). Stored as opinion, never as a fact."""
    now = _now(now)
    try:
        note = AgentNote.model_validate(payload)
    except ValidationError as exc:
        return 422, {"status": "rejected", "errors": [".".join(str(p) for p in e["loc"]) + ": " + e["msg"] for e in exc.errors()]}
    if abs((note.session_date - now.date()).days) > 3:
        return 422, {"status": "rejected", "errors": ["session_date: must be within 3 days of today (NY)"]}
    with session() as conn:
        _ensure(conn)
        conn.execute(
            "INSERT INTO agent_notes(role, session_date, content, received_at) VALUES (?,?,?,?) "
            "ON CONFLICT(role, session_date) DO UPDATE SET content=excluded.content, received_at=excluded.received_at",
            (note.role, note.session_date.isoformat(), note.content, now.isoformat()))
    return 201, {"status": "stored", "path": f"notes/{note.role}/{note.session_date.isoformat()}.md"}


def notes(days: int = 14, now: datetime | None = None) -> list[dict]:
    since = (_now(now).date() - timedelta(days=days)).isoformat()
    with session() as conn:
        _ensure(conn)
        return [dict(r) for r in conn.execute(
            "SELECT role, session_date, content, received_at FROM agent_notes WHERE session_date>=? ORDER BY session_date, role",
            (since,))]
