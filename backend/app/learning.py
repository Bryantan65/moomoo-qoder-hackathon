"""The learning loop as evidence: outcome scored -> Advisor recommendation -> owner decision -> lesson in memory ->
a later agent note that cites memory. Read-only view over stored records; nothing is inferred or generated."""
from __future__ import annotations

import re

from . import advisor
from .db import session

MEMORY_LINE = re.compile(r"memory", re.IGNORECASE)


def chain() -> dict:
    recs = advisor.recommendations(200)
    by_id = {r["id"]: r for r in recs}
    lessons = []
    for lesson in advisor.lessons(active_only=False):
        rec = by_id.get(lesson.get("recommendation_id"))
        lessons.append({**lesson, "recommendation": None if rec is None else {
            "id": rec["id"], "title": rec["title"], "kind": rec["kind"], "received_at": rec["received_at"],
            "status": rec["status"], "decided_at": rec["decided_at"], "decision_note": rec["decision_note"],
            "evidence": rec["payload"].get("evidence", [])}})
    with session() as conn:
        notes = [dict(r) for r in conn.execute(
            "SELECT role, session_date, received_at, content FROM agent_notes ORDER BY session_date, id")]
    citations = []
    for note in notes:
        lines = [ln.strip(" -*#") for ln in note["content"].splitlines() if MEMORY_LINE.search(ln)]
        lines = [ln for ln in lines if len(ln) > 12 and "desk memory" not in ln.lower()][:4]
        if lines:
            citations.append({"role": note["role"], "session_date": note["session_date"], "lines": lines})
    return {
        "lessons": lessons,
        "memory_citations": citations,
        "decisions": [{"id": r["id"], "kind": r["kind"], "title": r["title"], "status": r["status"],
                       "received_at": r["received_at"], "decided_at": r["decided_at"],
                       "decision_note": r["decision_note"]} for r in recs],
        "notes": [{"role": n["role"], "session_date": n["session_date"], "received_at": n["received_at"]} for n in notes],
    }
