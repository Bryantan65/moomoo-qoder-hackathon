"""Server side of the two Qoder AI agents in docs/ai-agents.md: Stocks-in-Play Scout and bounded Allocator.

Both are append-only intake points. Nothing here imports the execution engine, writes a ticket or a paper order,
or changes a risk limit (enforced by a test). Payloads are strict (`extra="forbid"` everywhere), so routing fields
such as qty / side / price / account can never arrive. Rejected payloads are stored too, for the audit trail.

Scout: stored and shown only (shadow). Allocator: stored and clamped; its weights reach the sleeves only while
`allocator.enabled` is true in config (default false = shadow), only for the session they were decided for, and only
through the deterministic clamp: each weight in [0.5x, 1.5x] of its configured default, sum <= 1.0, else defaults.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import market_calendar
from .config import settings
from .db import session

NY = market_calendar.NY
MAX_BYTES = 64 * 1024
SKILLS = Literal["news_search", "stock_digest", "sentiment_gauge", "capital_flow", "derivatives", "quote"]
SLEEVE_KEYS = ("A", "DIP", "TREND")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------------ sip.v1
class SourceStatus(Strict):
    skill: SKILLS
    status: Literal["ok", "unavailable", "error", "not_used"]
    detail: str | None = Field(default=None, max_length=300)


class Catalyst(Strict):
    type: Literal["earnings", "guidance", "mna", "analyst", "regulatory", "legal", "product", "capital_markets", "macro", "other"]
    summary: str = Field(max_length=400)
    first_reported_at: datetime


class Source(Strict):
    url: str = Field(pattern=r"^https://", max_length=1000)
    title: str = Field(max_length=300)
    publisher: str | None = Field(default=None, max_length=100)
    published_at: datetime
    timestamp_precision: Literal["second", "minute", "date"]
    skill: SKILLS


class Surprise(Strict):
    judgement: Literal["genuine_surprise", "partially_priced", "already_priced", "unclear"]
    rationale: str = Field(max_length=600)
    expected_vs_actual: str | None = Field(default=None, max_length=300)


class RelativeVolume(Strict):
    status: Literal["ok", "unavailable"]
    method: Literal["premarket_vs_20d_same_time", "rth_cum_vs_20d_same_time"]
    value: float | None = Field(default=None, ge=0)
    as_of: datetime | None = None


class DataTimestamps(Strict):
    quote_as_of: datetime | None
    news_latest_at: datetime | None
    volume_as_of: datetime | None = None
    sentiment_as_of: datetime | None = None
    flow_as_of: datetime | None = None


class Candidate(Strict):
    rank: int = Field(ge=1, le=5)
    ticker: str = Field(pattern=r"^[A-Z][A-Z.]{0,9}$")
    catalyst: Catalyst
    sources: list[Source] = Field(min_length=1, max_length=8)
    surprise: Surprise
    direction_bias: Literal["long", "short", "none"]
    confidence: float = Field(ge=0, le=1)
    premarket_gap_pct: float | None = None
    relative_volume: RelativeVolume
    data_timestamps: DataTimestamps


class SipRun(Strict):
    schema_version: Literal["sip.v1"]
    run_id: str = Field(pattern=r"^sip_[0-9]{8}_(preopen|midmorning)_[A-Za-z0-9]{4,32}$")
    agent_id: str = Field(max_length=64)
    run_kind: Literal["preopen", "midmorning"]
    session_date: date
    generated_at: datetime
    sources_status: list[SourceStatus]
    no_candidates_reason: str | None = Field(default=None, max_length=300)
    candidates: list[Candidate] = Field(max_length=5)


# ------------------------------------------------------------------ alloc.v1
class Vix(Strict):
    status: Literal["ok", "unavailable"]
    value: float | None = None
    change_pct: float | None = None
    as_of: datetime | None = None


class CalendarEvent(Strict):
    event: str = Field(max_length=100)
    time_et: str | None = Field(default=None, max_length=10)
    source_url: str = Field(pattern=r"^https://", max_length=1000)


class SleevePnl(Strict):
    status: Literal["ok", "unavailable"]
    as_of: datetime | None = None
    A: float | None = None
    DIP: float | None = None
    TREND: float | None = None


class AllocInputs(Strict):
    vix: Vix
    calendar_events: list[CalendarEvent] = Field(default_factory=list, max_length=20)
    sleeve_pnl: SleevePnl


class Weights(Strict):
    A: float
    DIP: float
    TREND: float


class AllocRun(Strict):
    schema_version: Literal["alloc.v1"]
    run_id: str = Field(pattern=r"^alloc_[0-9]{8}_[A-Za-z0-9]{4,32}$")
    session_date: date
    generated_at: datetime
    inputs: AllocInputs
    proposed_weights: Weights
    explanation: str = Field(max_length=1500)
    confidence: float = Field(ge=0, le=1)


# ------------------------------------------------------------------ storage
def _ensure(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS stocks_in_play_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT UNIQUE, "
        "received_at TEXT, session_date TEXT, run_kind TEXT, payload_json TEXT, payload_sha256 TEXT, status TEXT, "
        "flags TEXT, rejection_reasons TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS stocks_in_play_shadow_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT UNIQUE, "
        "received_at TEXT, session_date TEXT, run_kind TEXT, payload_json TEXT, payload_sha256 TEXT, status TEXT, "
        "flags TEXT, rejection_reasons TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS allocator_decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT UNIQUE, "
        "received_at TEXT, session_date TEXT, proposed_json TEXT, clamped_json TEXT, applied INTEGER, reason TEXT, "
        "clamped_fields TEXT, explanation TEXT, inputs_json TEXT, payload_sha256 TEXT, status TEXT)"
    )


def _sha(raw: dict) -> str:
    return hashlib.sha256(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()


def _errors(exc: ValidationError) -> list[str]:
    # Locations and messages only, never the submitted values.
    return [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()][:20]


class Outcome(Exception):
    def __init__(self, status_code: int, body: dict):
        super().__init__(body.get("status", ""))
        self.status_code = status_code
        self.body = body


def _now(now: datetime | None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(NY)


def _trading_today(session_date: date, now: datetime) -> bool:
    return session_date == now.date() and market_calendar.session_for(now).trading_day


def _prior_close(now: datetime) -> datetime:
    day = now - timedelta(days=1)
    for _ in range(10):
        info = market_calendar.session_for(day.replace(hour=12, minute=0))
        if info.trading_day:
            return info.rth_close
        day -= timedelta(days=1)
    return now - timedelta(days=1)


def _after(published: str, start: datetime, end: datetime) -> bool:
    moment = datetime.fromisoformat(published)
    if moment.tzinfo is None:  # a naive timestamp cannot support a timing claim
        return False
    return start < moment <= end


SIP_TABLES = {"live": "stocks_in_play_runs", "shadow": "stocks_in_play_shadow_runs"}


def _store_rejected_sip(conn, raw: dict, reasons: list[str], received: datetime, table: str = "stocks_in_play_runs") -> None:
    run_id = raw.get("run_id") if isinstance(raw.get("run_id"), str) else None
    key = f"rejected:{_sha(raw)[:16]}:{received.isoformat()}" if not run_id else f"rejected:{run_id}:{received.isoformat()}"
    conn.execute(
        f"INSERT OR IGNORE INTO {table}(run_id, received_at, session_date, run_kind, payload_json, "
        "payload_sha256, status, flags, rejection_reasons) VALUES (?,?,?,?,?,?,?,?,?)",
        (key, received.isoformat(), str(raw.get("session_date"))[:10], str(raw.get("run_kind"))[:20],
         json.dumps(raw, default=str)[:MAX_BYTES], _sha(raw), "rejected", "[]", json.dumps(reasons)),
    )


def submit_stocks_in_play(raw: dict, now: datetime | None = None, arm: str = "live") -> tuple[int, dict]:
    """arm "live" feeds SIP nominations; arm "shadow" (A/B control run without memory) is validated identically but
    stored in its own table that nothing trades from."""
    table = SIP_TABLES[arm]
    received = _now(now)
    with session() as conn:
        _ensure(conn)
        if len(json.dumps(raw, default=str)) > MAX_BYTES:
            _store_rejected_sip(conn, {"run_id": raw.get("run_id")}, ["payload too large"], received, table)
            return 413, {"status": "rejected", "reasons": ["payload too large"]}
        try:
            run = SipRun.model_validate(raw)
        except ValidationError as exc:
            reasons = _errors(exc)
            _store_rejected_sip(conn, raw, reasons, received, table)
            return 422, {"status": "rejected", "reasons": reasons}
        reasons: list[str] = []
        if not _trading_today(run.session_date, received):
            _store_rejected_sip(conn, raw, ["session_date is not today's NYSE trading date"], received, table)
            return 403, {"status": "rejected", "reasons": ["session_date is not today's NYSE trading date"]}
        generated = run.generated_at
        if generated.tzinfo is None:
            reasons.append("generated_at must be timezone-aware")
        elif generated > received + timedelta(seconds=60) or generated < received - timedelta(minutes=30):
            reasons.append("generated_at outside [-30 min, +60 s] of receipt")
        ranks = sorted(c.rank for c in run.candidates)
        if ranks != list(range(1, len(ranks) + 1)):
            reasons.append("ranks must be unique and contiguous from 1")
        if not run.candidates and not run.no_candidates_reason:
            reasons.append("empty candidates needs no_candidates_reason")
        if reasons:
            _store_rejected_sip(conn, raw, reasons, received, table)
            return 422, {"status": "rejected", "reasons": reasons}
        digest = _sha(raw)
        existing = conn.execute(f"SELECT payload_sha256 FROM {table} WHERE run_id=?", (run.run_id,)).fetchone()
        if existing:
            if existing["payload_sha256"] == digest:
                return 200, {"status": "duplicate", "run_id": run.run_id}
            return 409, {"status": "conflict", "run_id": run.run_id, "reasons": ["same run_id, different payload"]}
        prior_close = _prior_close(received)
        flags: list[dict] = []
        stored = run.model_dump(mode="json")
        for cand in stored["candidates"]:
            if cand["surprise"]["judgement"] != "genuine_surprise":
                continue
            supported = any(_after(src["published_at"], prior_close, generated) for src in cand["sources"])
            if not supported:
                cand["surprise"]["judgement"] = "unclear"
                flags.append({"ticker": cand["ticker"], "flag": "surprise_timestamp_unsupported"})
        conn.execute(
            f"INSERT INTO {table}(run_id, received_at, session_date, run_kind, payload_json, payload_sha256, "
            "status, flags, rejection_reasons) VALUES (?,?,?,?,?,?,?,?,?)",
            (run.run_id, received.isoformat(), run.session_date.isoformat(), run.run_kind, json.dumps(stored),
             digest, "accepted", json.dumps(flags), "[]"),
        )
    return 201, {"status": "accepted", "arm": arm, "run_id": run.run_id, "candidates": len(stored["candidates"]), "flags": flags}


def latest_stocks_in_play(now: datetime | None = None, limit: int = 5) -> dict:
    with session() as conn:
        _ensure(conn)
        rows = [dict(r) for r in conn.execute(
            "SELECT run_id, received_at, session_date, run_kind, payload_json, status, flags, rejection_reasons "
            "FROM stocks_in_play_runs ORDER BY id DESC LIMIT ?", (limit,))]
    for row in rows:
        row["payload"] = json.loads(row.pop("payload_json") or "{}") if row["status"] == "accepted" else None
        row["flags"] = json.loads(row["flags"] or "[]")
        row["rejection_reasons"] = json.loads(row["rejection_reasons"] or "[]")
    return {"mode": "shadow: stored and shown only; no strategy reads nominations yet", "runs": rows}


# ------------------------------------------------------------------ allocator
def allocator_config() -> dict:
    cfg = settings.raw.get("allocator") or {}
    return {"enabled": bool(cfg.get("enabled", False)), "cutoff_et": str(cfg.get("cutoff_et", "09:25")),
            "band": (0.5, 1.5)}


def _fixed_weight() -> float:
    """Weight of sleeves the allocator does not move (e.g. SIP); the allocated three must leave room for it."""
    raw = settings.raw.get("sleeves") or {}
    total = 0.0
    for key, spec in raw.items():
        if key in SLEEVE_KEYS or not isinstance(spec, dict) or spec.get("enabled", True) is False:
            continue
        try:
            total += float(spec.get("weight") or 0.0)
        except (TypeError, ValueError):
            return 1.0  # unparseable -> no room -> every proposal falls back to defaults
    return total


def allocatable() -> float:
    return max(0.0, 1.0 - _fixed_weight())


def default_weights() -> dict[str, float] | None:
    raw = settings.raw.get("sleeves") or {}
    try:
        weights = {key: float(raw[key]["weight"]) for key in SLEEVE_KEYS}
    except (KeyError, TypeError, ValueError):
        return None
    return weights if sum(weights.values()) <= allocatable() + 1e-9 else None


def clamp(proposed: dict[str, float], defaults: dict[str, float]) -> tuple[dict[str, float], list[str], str | None]:
    """Spec §4: each weight into [0.5 d, 1.5 d]; sum above the allocatable budget (1.0 minus fixed sleeves such as
    SIP) -> defaults (no rescaling). Returns weights, clamped fields, reason."""
    low, high = allocator_config()["band"]
    out, clamped = {}, []
    for key in SLEEVE_KEYS:
        value = float(proposed[key])
        if value != value or value < 0:  # NaN or negative
            return dict(defaults), [], "invalid_weight"
        bounded = min(max(value, low * defaults[key]), high * defaults[key])
        if abs(bounded - value) > 1e-12:
            clamped.append(key)
        out[key] = bounded
    if sum(out.values()) > allocatable() + 1e-9:
        return dict(defaults), clamped, "sum_exceeds_one"
    return out, clamped, None


def submit_allocation(raw: dict, now: datetime | None = None) -> tuple[int, dict]:
    received = _now(now)
    defaults = default_weights()
    with session() as conn:
        _ensure(conn)
        try:
            run = AllocRun.model_validate(raw)
        except ValidationError as exc:
            reasons = _errors(exc)
            conn.execute(
                "INSERT OR IGNORE INTO allocator_decisions(run_id, received_at, session_date, proposed_json, clamped_json, "
                "applied, reason, clamped_fields, explanation, inputs_json, payload_sha256, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"rejected:{_sha(raw)[:16]}:{received.isoformat()}", received.isoformat(), str(raw.get("session_date"))[:10],
                 json.dumps(raw.get("proposed_weights"), default=str)[:2000], json.dumps(defaults), 0,
                 "; ".join(reasons)[:1000], "[]", None, None, _sha(raw), "rejected"),
            )
            return 422, {"status": "rejected", "applied": False, "weights": defaults, "reasons": reasons}
        digest = _sha(raw)
        existing = conn.execute("SELECT payload_sha256 FROM allocator_decisions WHERE run_id=?", (run.run_id,)).fetchone()
        if existing:
            if existing["payload_sha256"] == digest:
                return 200, {"status": "duplicate", "run_id": run.run_id}
            return 409, {"status": "conflict", "run_id": run.run_id}
        proposed = run.proposed_weights.model_dump()
        weights, clamped, reason = (dict(defaults), [], "no_valid_defaults") if defaults is None else clamp(proposed, defaults)
        applied = reason is None
        cutoff_h, cutoff_m = (int(x) for x in allocator_config()["cutoff_et"].split(":"))
        if not _trading_today(run.session_date, received):
            applied, reason, weights = False, "not_today_trading_date", defaults
        elif received.time() >= received.replace(hour=cutoff_h, minute=cutoff_m).time():
            applied, reason, weights = False, "after_cutoff", defaults
        elif applied and conn.execute(
            "SELECT 1 FROM allocator_decisions WHERE session_date=? AND applied=1", (run.session_date.isoformat(),)
        ).fetchone():
            applied, reason, weights = False, "already_decided", defaults
        conn.execute(
            "INSERT INTO allocator_decisions(run_id, received_at, session_date, proposed_json, clamped_json, applied, reason, "
            "clamped_fields, explanation, inputs_json, payload_sha256, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (run.run_id, received.isoformat(), run.session_date.isoformat(), json.dumps(proposed), json.dumps(weights),
             1 if applied else 0, reason or "applied", json.dumps(clamped), run.explanation,
             json.dumps(run.inputs.model_dump(mode="json")), digest, "accepted"),
        )
    return 201, {"status": "accepted", "applied": applied, "weights": weights, "reason": reason or "applied",
                 "clamped_fields": clamped, "influence": "live" if allocator_config()["enabled"] else "shadow (allocator.enabled=false)"}


def applied_weights(now: datetime | None = None) -> dict[str, float] | None:
    """Today's applied allocator weights, only when the allocator is enabled. Anything else -> None (defaults)."""
    if not allocator_config()["enabled"]:
        return None
    today = _now(now).date().isoformat()
    with session() as conn:
        _ensure(conn)
        row = conn.execute(
            "SELECT clamped_json FROM allocator_decisions WHERE session_date=? AND applied=1 ORDER BY id LIMIT 1", (today,)
        ).fetchone()
    if not row:
        return None
    weights = json.loads(row["clamped_json"])
    defaults = default_weights()
    if defaults is None:
        return None
    checked, _, reason = clamp(weights, defaults)  # re-clamp on read: config may have changed since
    return None if reason else checked


def allocator_context(now: datetime | None = None) -> dict:
    """Inputs for the allocator. Per-sleeve figures are net filled cash flow over the window, NOT P&L: open positions
    are not marked, so the agent must treat them as activity, not performance."""
    current = _now(now)
    with session() as conn:
        _ensure(conn)
        decision = conn.execute(
            "SELECT run_id, received_at, applied, reason, clamped_json FROM allocator_decisions WHERE session_date=? "
            "ORDER BY id DESC LIMIT 1", (current.date().isoformat(),)).fetchone()
        since = (current - timedelta(days=7)).astimezone(timezone.utc).isoformat()
        rows = conn.execute(
            "SELECT strategy, side, filled_qty, avg_fill_price FROM paper_orders WHERE status IN ('filled','partially_filled') "
            "AND updated_at >= ?", (since,)).fetchall()
    flows: dict[str, dict] = {}
    for row in rows:
        entry = flows.setdefault(row["strategy"], {"fills": 0, "net_cash_flow": 0.0})
        entry["fills"] += 1
        sign = 1.0 if row["side"] == "sell" else -1.0
        entry["net_cash_flow"] = round(entry["net_cash_flow"] + sign * float(row["filled_qty"] or 0) * float(row["avg_fill_price"] or 0), 2)
    return {
        "as_of": current.isoformat(),
        "defaults": default_weights(),
        "allocator": allocator_config(),
        "today_decision": dict(decision) if decision else None,
        "activity_last_7_days": {"note": "net filled cash flow per strategy; open positions are not marked to market", "by_strategy": flows},
    }


def sip_nominations(now: datetime | None = None, *, max_names: int = 2, min_confidence: float = 0.6,
                    judgements: tuple[str, ...] = ("genuine_surprise", "partially_priced"),
                    exclude: set[str] | None = None) -> list[dict]:
    """Today's eligible long nominations from the latest accepted scout run (after the server-side downgrade).
    Eligibility only: the SIP sleeve still needs its own price and volume confirmation, and risk.py approves."""
    today = _now(now).date().isoformat()
    with session() as conn:
        _ensure(conn)
        row = conn.execute(
            "SELECT run_id, payload_json FROM stocks_in_play_runs WHERE session_date=? AND status='accepted' "
            "ORDER BY id DESC LIMIT 1", (today,)).fetchone()
    if not row:
        return []
    payload = json.loads(row["payload_json"] or "{}")
    picks = []
    for cand in sorted(payload.get("candidates", []), key=lambda c: c.get("rank", 99)):
        ticker = cand.get("ticker")
        if exclude and ticker in exclude:
            continue
        if cand.get("direction_bias") != "long" or cand.get("confidence", 0) < min_confidence:
            continue
        if cand.get("surprise", {}).get("judgement") not in judgements:
            continue
        picks.append({"ticker": ticker, "rank": cand.get("rank"), "confidence": cand.get("confidence"),
                      "judgement": cand["surprise"]["judgement"], "catalyst": cand.get("catalyst", {}).get("summary"),
                      "run_id": row["run_id"]})
        if len(picks) >= max_names:
            break
    return picks
