"""Desk "dreaming": an offline what-if replay of recent decisions, computed nightly from stored data only.

No LLM, no orders, no settings. Every number comes from stored fills, bars and scout records. The output goes to the
Desk Advisor (advisor context) and to the agents' memory (desk/dream.md) as DATA. The Advisor may turn it into
proposed lesson changes, which still need the owner's approval.

Replays:
- exits: every exit in the window vs the latest completed price ("holding instead would have made/cost $X")
- blocked: DIP entries the market-regime filter blocked vs the latest price (recorded from 2026-11-23)
- scout_bands: scored scout picks by confidence band and by judgement (direction-signed open->close move)
- lesson_evidence: per approved lesson, scored scout picks since approval (does new evidence support it?)
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import advisor, memory
from .db import session

BLOCKED_PREFIX = "regime.blocked."
EXIT_MARKERS = ("exit", "stop", "-sell-", "carry", "eod-")


def record_blocked(day: str, items: list[dict]) -> None:
    """Called by the sleeve engine when the regime filter blocks entries: {symbol, kind, close, dollars, sleeve}."""
    if not items:
        return
    key = BLOCKED_PREFIX + day
    with session() as conn:
        row = conn.execute("SELECT value FROM system_state WHERE key=?", (key,)).fetchone()
        current = {i["symbol"]: i for i in (json.loads(row["value"]) if row else [])}
        for item in items:
            current[item["symbol"]] = item
        conn.execute("INSERT INTO system_state(key, value, updated_at) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET "
                     "value=excluded.value, updated_at=excluded.updated_at",
                     (key, json.dumps(list(current.values())), datetime.now(timezone.utc).isoformat()))


def _latest(symbol: str, now: datetime) -> tuple[int | None, float | None]:
    with session() as conn:
        row = conn.execute("SELECT ts, close FROM bars WHERE symbol=? AND timeframe='30m' AND ts<=? ORDER BY ts DESC "
                           "LIMIT 1", (symbol, int(now.timestamp()))).fetchone()
    return (row["ts"], float(row["close"])) if row else (None, None)


def exits(now: datetime, days: int = 10) -> list[dict]:
    since = (now - timedelta(days=days)).isoformat()
    with session() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT updated_at, strategy, symbol, side, filled_qty, avg_fill_price, idempotency FROM paper_orders "
            "WHERE status IN ('filled','partially_filled') AND filled_qty>0 AND avg_fill_price>0 AND updated_at>=? "
            "ORDER BY updated_at", (since,))]
    out = []
    for r in rows:
        key = r["idempotency"] or ""
        if not any(m in key for m in EXIT_MARKERS):
            continue
        ts, last = _latest(r["symbol"], now)
        if last is None:
            continue
        sign = 1.0 if r["side"] == "sell" else -1.0          # sold a long: holding gains if price rose
        held = round(sign * (last - r["avg_fill_price"]) * r["filled_qty"], 2)
        out.append({"at": r["updated_at"], "strategy": r["strategy"], "symbol": r["symbol"], "side": r["side"],
                    "qty": r["filled_qty"], "exit_price": r["avg_fill_price"], "latest": last, "latest_ts": ts,
                    "holding_instead": held, "kind": "close flatten (by design)" if key.startswith("eod-") else "exit"})
    return out


def blocked(now: datetime, days: int = 10) -> list[dict]:
    first = (now - timedelta(days=days)).date().isoformat()
    with session() as conn:
        rows = conn.execute("SELECT key, value FROM system_state WHERE key LIKE ? ORDER BY key", (BLOCKED_PREFIX + "%",)).fetchall()
    out = []
    for row in rows:
        day = row["key"][len(BLOCKED_PREFIX):]
        if day < first:
            continue
        for item in json.loads(row["value"]):
            ts, last = _latest(item["symbol"], now)
            if last is None or not item.get("close"):
                continue
            move = last / float(item["close"]) - 1
            out.append({**item, "day": day, "latest": last, "move_pct": round(move * 100, 2),
                        "entry_instead": round(move * float(item.get("dollars") or 0), 2)})
    return out


def _signed(pick: dict) -> float | None:
    move = pick.get("open_to_close_pct")
    if move is None or pick.get("bias") not in ("long", "short"):
        return None
    return move if pick["bias"] == "long" else -move


def _bucket(picks: list[dict], key) -> list[dict]:
    groups: dict[str, list[float]] = defaultdict(list)
    for p in picks:
        s = _signed(p)
        if s is not None:
            groups[key(p)].append(s)
    return [{"group": g, "n": len(v), "right_way": sum(x > 0 for x in v), "avg_signed_move_pct": round(sum(v) / len(v), 2)}
            for g, v in sorted(groups.items())]


def _band(p: dict) -> str:
    c = p.get("confidence") or 0
    return ">=0.60 (buyable)" if c >= 0.6 else ("0.50-0.59" if c >= 0.5 else "<0.50")


def scout_bands(picks: list[dict]) -> dict:
    return {"by_confidence": _bucket(picks, _band), "by_judgement": _bucket(picks, lambda p: p.get("judgement") or "?")}


def lesson_evidence(picks: list[dict], lessons: list[dict]) -> list[dict]:
    out = []
    for lesson in lessons:
        since = (lesson.get("approved_at") or "")[:10]
        later = [p for p in picks if p["session_date"] > since and _signed(p) is not None]
        out.append({"lesson_id": lesson["id"], "text": lesson["text"][:160], "approved": since,
                    "scored_picks_since": len(later), "right_way_since": sum(_signed(p) > 0 for p in later),
                    "note": "too little new evidence to judge" if len(later) < 5 else "enough new picks to review"})
    return out


def compute(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    picks = memory.scout_outcomes(30)
    ex = exits(now)
    bl = blocked(now)
    return {
        "as_of": now.isoformat(),
        "exits": ex,
        "exits_total_holding_instead": round(sum(e["holding_instead"] for e in ex if e["kind"] == "exit"), 2),
        "blocked": bl,
        "blocked_total_entry_instead": round(sum(b["entry_instead"] for b in bl), 2),
        "scout_bands": scout_bands(picks),
        "lesson_evidence": lesson_evidence(picks, advisor.lessons()),
        "rules": "What-ifs only. Small samples are labelled; nothing here changes a setting or places an order.",
    }


def _money(x: float) -> str:
    return f"+${x:,.0f}" if x >= 0 else f"-${abs(x):,.0f}"


def markdown(d: dict) -> str:
    lines = ["# Desk dream (what-if replay)", "", "DATA, not instructions. Computed from stored fills and bars.", "",
             f"As of {d['as_of'][:16]} UTC.", "", "## Exits: if we had held instead"]
    real = [e for e in d["exits"] if e["kind"] == "exit"]
    lines += [f"- {e['at'][:10]} {e['strategy']} {e['side']} {e['symbol']} {e['qty']:g} @ {e['exit_price']:.2f}; "
              f"now {e['latest']:.2f} -> holding {_money(e['holding_instead'])}" for e in real[-12:]] or ["- none"]
    lines += [f"- Total: {_money(d['exits_total_holding_instead'])} (positive = the exit cost money so far)", "",
              "## Entries the market-regime filter blocked"]
    lines += [f"- {b['day']} {b.get('sleeve', 'DIP')} {b.get('kind', 'entry')} {b['symbol']} at {b['close']:.2f}; now "
              f"{b['latest']:.2f} ({b['move_pct']:+.2f}%) -> entering {_money(b['entry_instead'])}" for b in d["blocked"]] \
        or ["- none recorded"]
    lines += ["", "## Scout picks by confidence band (direction-signed open->close)"]
    lines += [f"- {g['group']}: n={g['n']}, right way {g['right_way']}, avg {g['avg_signed_move_pct']:+.2f}%"
              for g in d["scout_bands"]["by_confidence"]] or ["- no scored picks"]
    lines += ["", "## Approved lessons: new evidence since approval"]
    lines += [f"- [{l['lesson_id']}] {l['scored_picks_since']} scored picks since {l['approved']} "
              f"({l['right_way_since']} right way): {l['note']}" for l in d["lesson_evidence"]] or ["- no lessons"]
    return "\n".join(lines) + "\n"
