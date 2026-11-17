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
import pandas as pd

from . import enhanced_momentum as strategy_c
from . import market_calendar, market_data, news_hunter, signal_runner
from . import strategy_noise_band as strat
from .config import settings
from .db import session

AGENT = "market-intelligence"
ROLE = "intelligence"
SOURCE = "local"
CLOUD_SOURCE = "qca-pull"
CLOUD_ROLE = "intelligence-cloud"
DECISION_KIND = "market_intelligence_run"
CLOUD_DECISION_KIND = "cloud_intelligence_run"
MAX_CLOUD_PROPOSAL_AGE_SECONDS = 2700
ROUTING_FIELDS = ("qty", "quantity", "order_type", "limit_price", "ticket", "order_id", "acc_id")
BAND_REL_TOLERANCE = 0.005
SIGMA_REL_TOLERANCE = 0.30
PRICE_REL_TOLERANCE = 0.005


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


def _bar_epoch(raw: dict, bars: dict) -> tuple[int | None, str | None]:
    """Resolve the bar timestamp from the payload itself; never from a model-written age."""
    symbol = str(raw.get("symbol") or "").upper()
    bar = bars.get(symbol) or {}
    had_input = False
    for value in (raw.get("bar_ts"), bar.get("bar_ts"), raw.get("time_key"), bar.get("time_key")):
        if value is None or isinstance(value, bool):
            continue
        had_input = True
        if isinstance(value, (int, float)) and value > 0:
            return (int(value / 1000) if value > 1_000_000_000_000 else int(value)), None
        if isinstance(value, str) and value.strip():
            text = value.strip()
            if text.isdigit():
                number = int(text)
                return (number // 1000 if number > 1_000_000_000_000 else number), None
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
                try:
                    parsed = datetime.strptime(text, fmt).replace(tzinfo=market_calendar.NY)
                except ValueError:
                    continue
                return int(parsed.timestamp()), None
            return None, "malformed_bar_time"
    return (None, "malformed_bar_time") if had_input else (None, "missing_bar_time")


def _local_band(symbol: str, bar_ts: int) -> dict | None:
    """Recompute a bar's bands from local 30m data; None when that bar is not local."""
    bars = market_data.load_bars(symbol, "30m")
    if bars is None or bars.empty:
        return None
    frame = strat.build_features(bars[bars["ts"] <= bar_ts + 60], strat.Params())
    row = frame[frame["ts"] == bar_ts]
    if row.empty:
        return None
    last = row.iloc[-1]
    if pd.isna(last["sigma"]) or pd.isna(last["band_upper"]):
        return None
    vwap = None if pd.isna(last["vwap"]) else float(last["vwap"])
    return {
        "close": float(last["close"]),
        "band_upper": float(last["band_upper"]),
        "band_lower": float(last["band_lower"]),
        "vwap": vwap,
        "sigma": float(last["sigma"]),
    }


def _verify_against_strategy(
    symbol: str, side: str, price: float, bar_ts: int, raw: dict
) -> tuple[dict | None, dict | None]:
    """Cloud numeric claims are checked against the local Strategy A calculation.

    A cloud proposal is accepted only when the locally recomputed bands agree with
    the bar and the local rule produces the same side. Missing local data fails closed.
    """
    local = _local_band(symbol, bar_ts)
    if local is None:
        return None, {
            "symbol": symbol,
            "reason": "local_bar_unavailable",
            "detail": "local 30m data has no bar at this timestamp; Strategy A cannot be verified",
        }
    if side == "long" and not price > local["band_upper"]:
        return None, {
            "symbol": symbol,
            "reason": "strategy_disagrees",
            "detail": f"close {price} is not above local upper band {local['band_upper']:.4f}",
        }
    if side == "short" and not price < local["band_lower"]:
        return None, {
            "symbol": symbol,
            "reason": "strategy_disagrees",
            "detail": f"close {price} is not below local lower band {local['band_lower']:.4f}",
        }
    if local["close"] > 0 and abs(price - local["close"]) / local["close"] > PRICE_REL_TOLERANCE:
        return None, {
            "symbol": symbol,
            "reason": "price_mismatch",
            "detail": f"cloud price {price} vs local close {local['close']:.4f}",
        }
    for field in ("band_upper", "band_lower"):
        claim = raw.get(field)
        if isinstance(claim, (int, float)) and not isinstance(claim, bool):
            base = local[field]
            if base > 0 and abs(float(claim) - base) / base > BAND_REL_TOLERANCE:
                return None, {
                    "symbol": symbol,
                    "reason": "band_mismatch",
                    "detail": f"cloud {field} {claim} vs local {base:.4f}",
                }
    sigma_claim = raw.get("sigma")
    if isinstance(sigma_claim, (int, float)) and not isinstance(sigma_claim, bool) and local["sigma"] > 0:
        if abs(float(sigma_claim) - local["sigma"]) / local["sigma"] > SIGMA_REL_TOLERANCE:
            return None, {
                "symbol": symbol,
                "reason": "band_mismatch",
                "detail": f"cloud sigma {sigma_claim} vs local {local['sigma']:.6f}",
            }
    return {
        "band_check": "verified_against_local",
        "local_close": round(local["close"], 4),
        "local_band_upper": round(local["band_upper"], 4),
        "local_band_lower": round(local["band_lower"], 4),
        "local_vwap": None if local["vwap"] is None else round(local["vwap"], 4),
        "local_sigma": round(local["sigma"], 6),
    }, None


def _normalize_cloud_proposal(
    raw: dict, run_ts: str, anchor_epoch: int, bars: dict
) -> tuple[dict | None, dict | None]:
    """Cloud output is untrusted input: recompute freshness and drop routing fields."""
    symbol = str(raw.get("symbol") or "").upper()
    if symbol not in settings.universe:
        return None, {"symbol": raw.get("symbol"), "reason": "outside_universe"}
    side = raw.get("side")
    if side not in {"long", "short"}:
        return None, {"symbol": symbol, "reason": "invalid_side", "detail": side}
    strategy = raw.get("strategy") or "A"
    if str(strategy).upper() != "A":
        return None, {"symbol": symbol, "reason": "strategy_not_actionable", "detail": strategy}

    bar_ts, problem = _bar_epoch(raw, bars)
    if problem:
        return None, {"symbol": symbol, "reason": problem}
    bar_et = datetime.fromtimestamp(bar_ts, tz=market_calendar.NY)
    if bar_et.minute % 30 != 0 or bar_et.second != 0:
        return None, {
            "symbol": symbol,
            "reason": "misaligned_bar",
            "bar_time_et": bar_et.isoformat(),
        }
    if bar_ts > anchor_epoch + 60:
        return None, {"symbol": symbol, "reason": "future_dated", "bar_ts": bar_ts, "anchor_ts": anchor_epoch}
    age = anchor_epoch - bar_ts
    if age > MAX_CLOUD_PROPOSAL_AGE_SECONDS:
        return None, {
            "symbol": symbol,
            "reason": "stale",
            "age_seconds": age,
            "limit_seconds": MAX_CLOUD_PROPOSAL_AGE_SECONDS,
            "bar_time_et": bar_et.isoformat(),
        }

    bar = bars.get(symbol) or {}
    price = raw.get("price", raw.get("close", bar.get("close")))
    if not isinstance(price, (int, float)) or isinstance(price, bool) or price <= 0:
        return None, {"symbol": symbol, "reason": "missing_price"}
    price = float(price)
    upper, lower = raw.get("band_upper"), raw.get("band_lower")
    if isinstance(upper, (int, float)) and isinstance(lower, (int, float)) and not isinstance(upper, bool):
        if side == "long" and price <= float(upper):
            return None, {"symbol": symbol, "reason": "band_inconsistent", "detail": "long but price not above upper band"}
        if side == "short" and price >= float(lower):
            return None, {"symbol": symbol, "reason": "band_inconsistent", "detail": "short but price not below lower band"}

    verification, problem = _verify_against_strategy(symbol, side, price, bar_ts, raw)
    if problem:
        return None, problem

    reported_age = raw.get("data_age_seconds", bar.get("age_seconds"))
    reported_age = int(reported_age) if isinstance(reported_age, (int, float)) and not isinstance(reported_age, bool) else None
    age_note = None
    if reported_age is not None and abs(reported_age - age) > 60:
        age_note = f"agent reported {reported_age}s; recomputed {age}s from bar {bar_et.isoformat()}"
    clean = {k: v for k, v in raw.items() if k not in ROUTING_FIELDS}
    return (
        {
            "ts": run_ts,
            "bar_ts": bar_ts,
            "bar_time_et": bar_et.isoformat(),
            "symbol": symbol,
            "side": side,
            "strategy": "A",
            "price": price,
            "data_age_seconds": age,
            "reported_age_seconds": reported_age,
            "age_note": age_note,
            "rationale": str(raw.get("rationale") or "")[:500],
            "confidence": raw.get("confidence"),
            "status": "proposed_not_routed",
            "source": CLOUD_SOURCE,
            "sizing": "owned by the execution engine; no quantity is proposed here",
            "verification": verification,
            "cloud_raw": clean,
        },
        None,
    )


def ingest_cloud(payload: dict) -> dict:
    """Persist one Market Intelligence cloud run pulled from its QCA session.

    The cloud environment has no network path to this backend, so nothing is pushed.
    A local puller posts the session's final JSON here; this function is the only
    write path for cloud output and it never creates tickets or orders.
    """
    def _epoch(value) -> int:
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
        if isinstance(value, str) and value.strip():
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return int(parsed.timestamp())
        raise ValueError(f"not a timestamp: {value!r}")

    run_ts_raw = payload.get("run_ts")
    if not run_ts_raw:
        raise ValueError("run_ts is required (epoch seconds or ISO-8601)")
    try:
        claimed_epoch = _epoch(run_ts_raw)
    except ValueError as exc:
        raise ValueError(f"run_ts is not ISO-8601: {run_ts_raw!r}") from exc
    # The cloud text is untrusted: the platform's event time is the only freshness anchor.
    anchor_raw = payload.get("session_finished_at") or payload.get("observed_at")
    if not anchor_raw:
        raise ValueError("session_finished_at is required: freshness is computed from the platform event time")
    try:
        epoch = _epoch(anchor_raw)
    except ValueError as exc:
        raise ValueError(f"session_finished_at is not ISO-8601: {anchor_raw!r}") from exc
    run_ts = _iso(datetime.fromtimestamp(epoch, tz=timezone.utc))
    drift = claimed_epoch - epoch
    timestamp_note = None
    if abs(drift) > 120:
        timestamp_note = (
            f"cloud run_ts {_iso(datetime.fromtimestamp(claimed_epoch, tz=timezone.utc))} differs from platform "
            f"event time {run_ts} by {drift}s; the platform time is authoritative"
        )

    bars = payload.get("bars") if isinstance(payload.get("bars"), dict) else {}
    raw_proposals = payload.get("proposals") if isinstance(payload.get("proposals"), list) else []
    proposals: list[dict] = []
    rejected: list[dict] = []
    for raw in raw_proposals:
        if not isinstance(raw, dict):
            rejected.append({"symbol": None, "reason": "not_an_object"})
            continue
        proposal, problem = _normalize_cloud_proposal(raw, run_ts, epoch, bars)
        if problem:
            rejected.append(problem)
        else:
            proposals.append(proposal)
    for item in payload.get("stale") or []:
        if isinstance(item, dict):
            rejected.append({"symbol": item.get("symbol"), "reason": "stale", "age_seconds": item.get("age_seconds")})

    cloud_status = payload.get("status")
    if cloud_status in {"completed", "stale", "failed"}:
        status = cloud_status
    elif proposals:
        status = "completed"
    elif rejected:
        status = "stale"
    else:
        status = "completed"
    summary = str(payload.get("summary") or "").strip() or (
        f"{len(proposals)} cloud proposal(s); {len(rejected)} symbol(s) without a proposal"
    )
    if timestamp_note:
        summary = f"{summary} [{timestamp_note}]"
    session_id = payload.get("session_id")
    credits = payload.get("credits")
    payload_out = {
        "status": status,
        "run_id": None,
        "agent": AGENT,
        "role": CLOUD_ROLE,
        "generated_at": run_ts,
        "cloud_run_ts": _iso(datetime.fromtimestamp(claimed_epoch, tz=timezone.utc)),
        "run_ts_drift_seconds": drift,
        "timestamp_note": timestamp_note,
        "session_id": session_id,
        "credits": credits if isinstance(credits, (int, float)) else None,
        "bars": bars,
        "proposals": proposals,
        "rejected": rejected,
        "errors": payload.get("errors") or [],
        "summary": summary,
        "collection": "pulled from QCA session events by the local puller",
        "handoff": {
            "next": "deterministic risk engine (backend/app/risk.py)",
            "execution": "disabled; proposals are not tickets and no order was evaluated or sent",
            "ticket_path": "POST /api/execution/submit requires the control token and delivery stays disabled",
        },
    }
    run_id = f"cloud_mi_{epoch}"
    payload_out["run_id"] = run_id
    with session() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO agent_runs(id, agent, role, status, started_at, finished_at, credits, summary, session_id, source, meta_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                AGENT,
                CLOUD_ROLE,
                status,
                run_ts,
                run_ts,
                payload_out["credits"],
                summary,
                session_id,
                CLOUD_SOURCE,
                json.dumps(payload_out),
            ),
        )
        if cursor.rowcount == 0:
            return {"status": "duplicate", "run_id": run_id, "detail": "cloud run already ingested", "source": CLOUD_SOURCE}
        conn.execute(
            "INSERT INTO decisions(ts, actor, kind, summary, payload_json) VALUES (?,?,?,?,?)",
            (run_ts, AGENT, CLOUD_DECISION_KIND, summary, json.dumps(payload_out)),
        )
    return {
        "status": "ingested",
        "run_id": run_id,
        "run_status": status,
        "source": CLOUD_SOURCE,
        "session_id": session_id,
        "proposals": len(proposals),
        "rejected": len(rejected),
        "summary": summary,
    }


def latest() -> dict | None:
    with session() as conn:
        row = conn.execute(
            "SELECT id, status, started_at, finished_at, summary, meta_json, source, session_id, credits "
            "FROM agent_runs WHERE agent=? AND source IN (?,?) ORDER BY started_at DESC LIMIT 1",
            (AGENT, SOURCE, CLOUD_SOURCE),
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
        "session_id": row["session_id"],
        "credits": row["credits"],
        "proposals": payload.get("proposals", []),
        "rejected": payload.get("rejected", []),
        "bar_time_et": payload.get("bar_time_et"),
        "strategy_b": payload.get("strategy_b"),
        "strategy_c": payload.get("strategy_c"),
        "handoff": payload.get("handoff"),
    }
