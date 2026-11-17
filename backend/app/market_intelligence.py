"""Market Intelligence Agent run (local engine role).

Composes the existing strategy modules into one timestamped pass:

1. Strategy A: ``signal_runner.run_once`` refreshes 30m bars, rejects stale bars,
   records one signal per new bar and is idempotent per bar timestamp.
2. Strategy B: news and community sentiment are collected as context only.
3. Strategy C: regime-gate state is computed in shadow; no trades are recorded.
4. Proposals: fresh Strategy A decisions become timestamped proposals with
   strategy attribution, band evidence and data age. They are proposals, not
   orders, and never become tickets here.

The run itself is idempotent per newest bar (``agent_runs.id`` primary key) and
persists its full payload in ``decisions``. This module never imports the
execution engine, never evaluates an order and never calls moomoo for trading.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import numpy as np

from . import enhanced_momentum as strategy_c
from . import market_calendar, market_data, news_hunter, signal_runner
from . import strategy_noise_band as strat
from .config import settings
from .db import session

AGENT = "market-intelligence"
ROLE = "intelligence"
SOURCE = "local"
DECISION_KIND = "market_intelligence_run"


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _et(ts: int | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(market_calendar.NY).isoformat()


def build_proposals(snapshots: list[dict], generated_at: str) -> tuple[list[dict], list[dict]]:
    """Pure mapping from Strategy A snapshots to proposals; stale bars are rejected, never relabelled."""
    proposals: list[dict] = []
    rejected: list[dict] = []
    for snap in snapshots:
        if snap.get("status") != "ready":
            rejected.append({"symbol": snap.get("symbol"), "reason": snap.get("status", "not_ready"), "detail": snap.get("detail")})
            continue
        if not snap.get("fresh"):
            rejected.append(
                {
                    "symbol": snap["symbol"],
                    "reason": "stale",
                    "bar_ts": snap.get("ts"),
                    "bar_time_et": _et(snap.get("ts")),
                    "age_seconds": snap.get("bar_age_seconds"),
                    "limit_seconds": snap.get("stale_limit_seconds"),
                }
            )
            continue
        side = snap.get("implied_signal")
        if side not in {"long", "short"}:
            rejected.append(
                {
                    "symbol": snap["symbol"],
                    "reason": "inside_band_or_session_close",
                    "bar_ts": snap.get("ts"),
                    "bar_time_et": _et(snap.get("ts")),
                    "location": snap.get("location"),
                    "is_last_bar": snap.get("is_last_bar"),
                }
            )
            continue
        close, upper, lower = float(snap["close"]), float(snap["band_upper"]), float(snap["band_lower"])
        edge = (close / upper - 1.0) if side == "long" else (close / lower - 1.0)
        proposals.append(
            {
                "ts": generated_at,
                "bar_ts": snap["ts"],
                "bar_time_et": _et(snap["ts"]),
                "session": snap.get("session"),
                "tod": snap.get("tod"),
                "symbol": snap["symbol"],
                "side": side,
                "strategy": "A",
                "price": close,
                "band_upper": upper,
                "band_lower": lower,
                "vwap": snap.get("vwap"),
                "sigma": snap.get("sigma"),
                "location": snap.get("location"),
                "edge_vs_band_pct": round(edge * 100.0, 4),
                "data_age_seconds": snap.get("bar_age_seconds"),
                "rationale": (
                    f"close {close:.2f} is {snap.get('location')} (upper {upper:.2f}, lower {lower:.2f}, "
                    f"vwap {snap.get('vwap')}); sigma {snap.get('sigma')}; bar {snap.get('tod')} ET"
                ),
                "status": "proposed_not_routed",
                "sizing": "owned by the execution engine; no quantity is proposed here",
            }
        )
    return proposals, rejected


def _news_context(symbols: list[str]) -> dict:
    try:
        collection = news_hunter.collect_news(symbols, page_size=8)
    except Exception as exc:  # public feeds can be unreachable; report, do not fail the run
        return {"status": "unavailable", "error": str(exc)[:300]}
    community = []
    for symbol in symbols:
        try:
            community.append(news_hunter.fetch_community_sentiment(symbol, size=10))
        except Exception as exc:
            community.append({"symbol": symbol, "status": "unavailable", "error": str(exc)[:200]})
    return {
        "status": collection.get("status"),
        "fetched": collection.get("fetched"),
        "inserted": collection.get("inserted"),
        "errors": collection.get("errors", {}),
        "community": community,
        "note": "Context only; sentiment never triggers or vetoes a trade.",
    }


def _strategy_c_shadow(symbols: list[str]) -> dict:
    params = strat.Params()
    gates = strategy_c.Gates()
    frames: dict[str, object] = {}
    missing: list[str] = []
    for symbol in symbols:
        bars = market_data.load_bars(symbol, "30m")
        if bars.empty:
            missing.append(symbol)
            continue
        try:
            frame = strategy_c.add_regime_features(bars, params, gates)
        except Exception:
            missing.append(symbol)
            continue
        if frame.empty:
            missing.append(symbol)
            continue
        frames[symbol] = frame
    if not frames:
        return {"status": "unavailable", "missing": missing}
    breadth = strategy_c.breadth_series(frames)
    out: dict[str, dict] = {}
    for symbol, frame in frames.items():
        prepared = frame.copy()
        prepared["breadth"] = prepared["ts"].map(breadth)
        row = prepared.iloc[-1]
        if bool(row.get("is_last_bar", False)):
            side, reason = "flat", "session close"
        elif float(row["close"]) > float(row["band_upper"]):
            side = "long"
        elif float(row["close"]) < float(row["band_lower"]):
            side = "short"
        else:
            side, reason = "flat", "inside band"
        if side != "flat":
            passed, reason = strategy_c._gate_reason(row, gates, side)
        else:
            passed = False
        out[symbol] = {
            "bar_ts": int(row["ts"]),
            "bar_time_et": _et(int(row["ts"])),
            "side": side,
            "gates_passed": bool(passed),
            "gate_reason": reason,
            "rel_volume": None if np.isnan(row["rel_volume"]) else round(float(row["rel_volume"]), 3),
            "vol_rank": None if np.isnan(row["vol_rank"]) else round(float(row["vol_rank"]), 3),
            "breadth": None if np.isnan(row["breadth"]) else round(float(row["breadth"]), 3),
        }
    return {
        "status": "shadow_state",
        "symbols": out,
        "missing": missing,
        "note": "Shadow research only. Strategy C has no execution path and records no trades.",
    }


def run_once(
    now: datetime | None = None,
    symbols: list[str] | None = None,
    refresh: bool = True,
    include_news: bool = True,
    include_strategy_c: bool = True,
) -> dict:
    """One Market Intelligence pass. Expected states are returned, not raised."""
    now = now or datetime.now(market_calendar.NY)
    if now.tzinfo is None:
        now = now.replace(tzinfo=market_calendar.NY)
    now = now.astimezone(market_calendar.NY)
    symbols = symbols or list(settings.universe)

    signal = signal_runner.run_once(now=now, symbols=symbols, refresh=refresh)
    snapshots = signal.get("symbols") or []
    ready_ts = [int(snap["ts"]) for snap in snapshots if snap.get("status") == "ready" and snap.get("ts")]
    newest = max(ready_ts, default=None)

    if signal.get("status") in {"locked", "duplicate"}:
        return {
            "status": signal["status"],
            "run_id": signal.get("run_id"),
            "detail": signal.get("detail"),
            "signal_run": signal.get("run_id"),
            "evaluated_at": _iso(now),
        }

    generated_at = _iso(now)
    proposals, rejected = build_proposals(snapshots, generated_at)
    news = _news_context(symbols) if include_news else {"status": "skipped"}
    strategy_c_state = _strategy_c_shadow(symbols) if include_strategy_c else {"status": "skipped"}

    if signal.get("status") == "completed" and proposals:
        status = "completed"
        summary = f"{len(proposals)} proposal(s) from fresh bars; {len(rejected)} symbol(s) without a proposal"
    elif signal.get("status") == "completed":
        status = "completed"
        summary = "fresh bars evaluated; no band signal this bar"
    elif signal.get("status") == "stale":
        status = "stale"
        summary = "no fresh 30m bar; nothing proposed"
    else:
        status = signal.get("status", "failed")
        summary = f"signal pass {status}; nothing proposed"

    payload = {
        "status": status,
        "run_id": None,
        "agent": AGENT,
        "role": ROLE,
        "generated_at": generated_at,
        "bar_ts": newest,
        "bar_time_et": _et(newest),
        "signal_run": signal.get("run_id"),
        "signals_recorded": signal.get("signals_recorded", 0),
        "proposals": proposals,
        "rejected": rejected,
        "strategy_b": news,
        "strategy_c": strategy_c_state,
        "session": signal.get("session"),
        "refresh": signal.get("refresh"),
        "handoff": {
            "next": "deterministic risk engine (backend/app/risk.py)",
            "execution": "disabled; proposals are not tickets and no order was evaluated or sent",
            "ticket_path": "POST /api/execution/submit requires the control token and delivery stays disabled",
        },
    }
    run_id = f"mi_{newest}" if newest is not None else f"mi_{now.strftime('%Y%m%dT%H%M')}"
    payload["run_id"] = run_id
    with session() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO agent_runs(id, agent, role, status, started_at, finished_at, summary, source, meta_json) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (run_id, AGENT, ROLE, status, generated_at, generated_at, summary, SOURCE, json.dumps(payload)),
        )
        if cursor.rowcount == 0:
            row = conn.execute("SELECT status, summary FROM agent_runs WHERE id=?", (run_id,)).fetchone()
            return {
                "status": "duplicate",
                "run_id": run_id,
                "detail": f"already recorded ({row['status'] if row else 'unknown'})",
                "evaluated_at": generated_at,
            }
        conn.execute(
            "INSERT INTO decisions(ts, actor, kind, summary, payload_json) VALUES (?,?,?,?,?)",
            (generated_at, AGENT, DECISION_KIND, summary, json.dumps(payload)),
        )
    payload["evaluated_at"] = generated_at
    return payload


def latest() -> dict | None:
    with session() as conn:
        row = conn.execute(
            "SELECT id, status, started_at, finished_at, summary, meta_json, source FROM agent_runs "
            "WHERE agent=? AND source=? ORDER BY started_at DESC LIMIT 1",
            (AGENT, SOURCE),
        ).fetchone()
    if not row:
        return None
    payload = json.loads(row["meta_json"] or "{}")
    return {
        "id": row["id"],
        "status": row["status"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "summary": row["summary"],
        "source": row["source"],
        "proposals": payload.get("proposals", []),
        "rejected": payload.get("rejected", []),
        "bar_time_et": payload.get("bar_time_et"),
        "strategy_b": payload.get("strategy_b"),
        "strategy_c": payload.get("strategy_c"),
        "handoff": payload.get("handoff"),
    }
