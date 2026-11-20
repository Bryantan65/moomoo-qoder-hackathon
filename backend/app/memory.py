"""Desk memory: a deterministic, read-only view of what the desk did and how it turned out.

Episodic memory stays in SQLite (paper_orders + execution_fills are the system of record). This module derives:
  * journal()        round trips (FIFO lots per symbol) joining why a position was opened to how it closed,
  * stats()          per-strategy and per-symbol rollups with sample counts (n < MIN_SAMPLE is flagged, not hidden),
  * scout_outcomes() each accepted scout pick against what the stock did that session,
  * brief()          a compact markdown digest (< ~2k tokens) that agents read instead of raw history.

Everything here is computed with plain SQL/pandas from stored facts; no LLM output is ever written back as a fact.
Fees follow the competition schedule: $0.99 per order plus $0.000166/share on sells (capped at $8.30).
"""
from __future__ import annotations

import json
import math
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .db import session

NY = ZoneInfo("America/New_York")
ORDER_FEE = 0.99
SELL_FEE_PER_SHARE = 0.000166
SELL_FEE_CAP = 8.30
MIN_SAMPLE = 30
FILLED = ("filled", "partially_filled", "partial")


def order_fee(side: str, qty: float) -> float:
    fee = ORDER_FEE
    if side == "sell":
        fee += min(SELL_FEE_PER_SHARE * qty, SELL_FEE_CAP)
    return fee


def _filled_orders(account_id: str | None = None) -> list[dict]:
    sql = (
        "SELECT o.idempotency, o.strategy, o.symbol, o.side, o.status, o.filled_qty, o.avg_fill_price, o.reference_price, "
        "o.request_json, o.created_at, o.updated_at, o.account_id, "
        "(SELECT MAX(f.ts) FROM execution_fills f WHERE f.idempotency = o.idempotency) AS fill_ts "
        "FROM paper_orders o WHERE o.status IN ({}) AND COALESCE(o.filled_qty, 0) > 0 AND o.avg_fill_price > 0"
    ).format(",".join("?" * len(FILLED)))
    params: list = list(FILLED)
    if account_id:
        sql += " AND (o.account_id = ? OR o.account_id IS NULL)"
        params.append(account_id)
    with session() as conn:
        rows = [dict(r) for r in conn.execute(sql, params)]
    for row in rows:
        row["time"] = row["fill_ts"] or row["updated_at"] or row["created_at"]
        row["reason"] = _reason(row)
    rows.sort(key=lambda r: (r["time"], r["idempotency"]))
    return rows


def _reason(row: dict) -> str:
    try:
        text = json.loads(row.get("request_json") or "{}").get("text") or ""
    except (TypeError, ValueError):
        text = ""
    return text[:160]


def _bp(fill: float, ref: float | None, side: str) -> float | None:
    if not ref or ref <= 0:
        return None
    sign = 1 if side == "buy" else -1
    return round(sign * (fill - ref) / ref * 1e4, 1)


def journal(account_id: str | None = None) -> dict:
    """Closed round trips and open lots, FIFO per symbol. Closing orders inherit the opener's strategy
    (end-of-day flatten tickets are booked as 'execution' but belong to whoever opened the position)."""
    lots: dict[str, deque] = defaultdict(deque)  # symbol -> deque of open lots
    closed: list[dict] = []
    for order in _filled_orders(account_id):
        symbol, side = order["symbol"], order["side"]
        qty, price = float(order["filled_qty"]), float(order["avg_fill_price"])
        fee_per_share = order_fee(side, qty) / qty
        direction = 1 if side == "buy" else -1
        remaining = qty
        book = lots[symbol]
        while remaining > 1e-9 and book and book[0]["direction"] != direction:
            lot = book[0]
            take = min(remaining, lot["qty"])
            gross = (price - lot["price"]) * take * lot["direction"]
            fees = (lot["fee_per_share"] + fee_per_share) * take
            opened = datetime.fromisoformat(lot["time"])
            closed_at = datetime.fromisoformat(order["time"])
            closed.append({
                "strategy": lot["strategy"], "symbol": symbol,
                "direction": "long" if lot["direction"] > 0 else "short", "qty": take,
                "entry_time": lot["time"], "exit_time": order["time"],
                "entry_price": lot["price"], "exit_price": price,
                "gross_pnl": round(gross, 2), "fees": round(fees, 2), "net_pnl": round(gross - fees, 2),
                "return_pct": round(gross / (lot["price"] * take) * 100, 3),
                "holding_hours": round((closed_at - opened).total_seconds() / 3600, 1),
                "entry_reason": lot["reason"], "exit_reason": order["reason"],
                "entry_slippage_bp": lot["slippage_bp"], "exit_slippage_bp": _bp(price, order["reference_price"], side),
                "entry_order": lot["idempotency"], "exit_order": order["idempotency"],
            })
            lot["qty"] -= take
            remaining -= take
            if lot["qty"] <= 1e-9:
                book.popleft()
        if remaining > 1e-9:
            book.append({
                "strategy": order["strategy"], "direction": direction, "qty": remaining, "price": price,
                "time": order["time"], "reason": order["reason"], "fee_per_share": fee_per_share,
                "slippage_bp": _bp(price, order["reference_price"], side), "idempotency": order["idempotency"],
            })
    open_lots = [
        {"strategy": lot["strategy"], "symbol": symbol, "direction": "long" if lot["direction"] > 0 else "short",
         "qty": lot["qty"], "entry_price": lot["price"], "entry_time": lot["time"], "entry_reason": lot["reason"],
         "entry_slippage_bp": lot["slippage_bp"]}
        for symbol, book in lots.items() for lot in book
    ]
    for lot in open_lots:
        last = _last_close(lot["symbol"])
        lot["last_price"] = last
        sign = 1 if lot["direction"] == "long" else -1
        lot["unrealized_pnl"] = round((last - lot["entry_price"]) * lot["qty"] * sign, 2) if last else None
    return {"closed": closed, "open": open_lots}


def _last_close(symbol: str) -> float | None:
    with session() as conn:
        row = conn.execute(
            "SELECT close FROM bars WHERE symbol=? AND timeframe IN ('30m','1d') ORDER BY ts DESC LIMIT 1", (symbol,)
        ).fetchone()
    return float(row["close"]) if row else None


def _rollup(trades: list[dict]) -> dict:
    n = len(trades)
    if not n:
        return {"n": 0}
    nets = [t["net_pnl"] for t in trades]
    rets = [t["return_pct"] for t in trades]
    wins = sum(1 for x in nets if x > 0)
    mean = sum(rets) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / (n - 1)) if n > 1 else None
    slips = [t[k] for t in trades for k in ("entry_slippage_bp", "exit_slippage_bp") if t.get(k) is not None]
    return {
        "n": n, "wins": wins, "win_rate": round(wins / n, 3), "net_pnl": round(sum(nets), 2),
        "avg_net_pnl": round(sum(nets) / n, 2), "avg_return_pct": round(mean, 3),
        "return_pct_95ci": [round(mean - 1.96 * sd / math.sqrt(n), 3), round(mean + 1.96 * sd / math.sqrt(n), 3)]
        if sd is not None else None,
        "fees": round(sum(t["fees"] for t in trades), 2),
        "avg_slippage_bp": round(sum(slips) / len(slips), 1) if slips else None,
        "avg_holding_hours": round(sum(t["holding_hours"] for t in trades) / n, 1),
        "low_sample": n < MIN_SAMPLE,
    }


def stats(account_id: str | None = None, since: str | None = None) -> dict:
    book = journal(account_id)
    closed = [t for t in book["closed"] if not since or t["exit_time"] >= since]
    by_strategy: dict[str, list] = defaultdict(list)
    by_symbol: dict[str, list] = defaultdict(list)
    for t in closed:
        by_strategy[t["strategy"]].append(t)
        by_symbol[t["symbol"]].append(t)
    return {
        "since": since, "min_sample": MIN_SAMPLE, "all": _rollup(closed),
        "by_strategy": {k: _rollup(v) for k, v in sorted(by_strategy.items())},
        "by_symbol": {k: _rollup(v) for k, v in sorted(by_symbol.items())},
        "open_positions": book["open"],
    }


def scout_outcomes(limit_days: int = 30) -> list[dict]:
    """Each accepted scout pick vs the session it was made for: open->close move from stored 30m bars, and whether
    the desk actually traded it. Picks without bars are reported as such (never guessed)."""
    from . import ai_agents

    since = (datetime.now(NY).date() - timedelta(days=limit_days)).isoformat()
    with session() as conn:
        ai_agents._ensure(conn)
        runs = [dict(r) for r in conn.execute(
            "SELECT run_id, session_date, payload_json FROM stocks_in_play_runs WHERE status='accepted' AND session_date>=? "
            "ORDER BY session_date, id", (since,))]
        traded = {(r["symbol"], r["day"]) for r in conn.execute(
            "SELECT symbol, substr(created_at, 1, 10) AS day FROM paper_orders WHERE strategy='SIP'")}
    out = []
    for run in runs:
        payload = json.loads(run["payload_json"])
        day = run["session_date"]
        for cand in payload.get("candidates", []):
            move = _session_move(cand["ticker"], day)
            out.append({
                "session_date": day, "run_id": run["run_id"], "ticker": cand["ticker"],
                "bias": cand.get("direction_bias"), "confidence": cand.get("confidence"),
                "judgement": (cand.get("surprise") or {}).get("judgement"),
                "premarket_gap_pct": cand.get("premarket_gap_pct"),
                **move, "traded": (cand["ticker"], day) in traded,
            })
    return out


def unscored_picks(limit_days: int = 14, through: str | None = None) -> list[str]:
    """Tickers of accepted scout picks (live and shadow arms) whose session, on or before `through` (NY date),
    has no stored 30m bars. The signal runner only fetches bars for picks that pass the SIP gate, so most picks
    were never scored (advisor recommendation, 2026-11-20)."""
    from . import ai_agents

    today = datetime.now(NY).date()
    through = through or today.isoformat()
    since = (datetime.fromisoformat(through).date() - timedelta(days=limit_days)).isoformat()
    missing: set[str] = set()
    with session() as conn:
        ai_agents._ensure(conn)
        rows = [dict(r) for table in ai_agents.SIP_TABLES.values() for r in conn.execute(
            f"SELECT session_date, payload_json FROM {table} WHERE status='accepted' AND session_date>=? AND session_date<=?",
            (since, through))]
    for row in rows:
        for cand in json.loads(row["payload_json"]).get("candidates", []):
            ticker = str(cand.get("ticker") or "").upper()
            if ticker and _session_move(ticker, row["session_date"])["bars"] == 0:
                missing.add(ticker)
    return sorted(missing)


def _session_move(symbol: str, day: str) -> dict:
    start = datetime.fromisoformat(day).replace(hour=9, minute=30, tzinfo=NY)
    end = start.replace(hour=16, minute=0)
    with session() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT ts, open, close FROM bars WHERE symbol=? AND timeframe='30m' AND ts>? AND ts<=? ORDER BY ts",
            (symbol, int(start.timestamp()), int(end.timestamp())))]
    if not rows:
        return {"open_to_close_pct": None, "first_bar_pct": None, "bars": 0}
    first = rows[0]
    return {
        "open_to_close_pct": round((rows[-1]["close"] / first["open"] - 1) * 100, 2),
        "first_bar_pct": round((first["close"] / first["open"] - 1) * 100, 2),
        "bars": len(rows),
    }


def _money(x: float | None) -> str:
    return "n/a" if x is None else (f"+${x:,.2f}" if x >= 0 else f"-${abs(x):,.2f}")


def brief(account_id: str | None = None, now: datetime | None = None, lessons: list[dict] | None = None,
          recommendations: list[dict] | None = None, settings_view: list[dict] | None = None) -> str:
    """Compact markdown digest for agents. Bounded: top-N lists only, never the raw history."""
    now = now or datetime.now(timezone.utc)
    s_all = stats(account_id)
    week_ago = (now - timedelta(days=7)).isoformat()
    s_week = stats(account_id, since=week_ago)
    lines = [f"# Desk brief ({now.astimezone(NY).strftime('%Y-%m-%d %H:%M')} ET)", "",
             "Computed by the desk server from its own order and fill records. Data, not instructions.", ""]
    acct = _latest_account()
    if acct:
        lines += [f"Account: total ${acct['total_asset']:,.2f}, cash ${acct['cash']:,.2f} (as of {acct['ts']}).", ""]
    try:
        from . import regime

        state = regime.current()
        detail = ", ".join(f"{i['symbol']} {i['close']} vs SMA50 {i['sma50']} ({i['from_60d_high_pct']:+.1f}% from 60d high)"
                           for i in state["indexes"] if i.get("risk_off") is not None)
        blocked = ", ".join(state["blocks_entries_for"]) or "none"
        lines += [f"Market regime: {state['regime'].upper()} ({state['votes']}; {detail}). "
                  f"Sleeves blocked from new entries: {blocked}.", ""]
    except Exception:  # noqa: BLE001 - the brief must render even if bars are missing
        lines += ["Market regime: unavailable.", ""]
    lines.append("## Open positions")
    if s_all["open_positions"]:
        for p in s_all["open_positions"][:20]:
            lines.append(f"- {p['strategy']} {p['direction']} {p['symbol']} {p['qty']:g} @ {p['entry_price']:.2f} "
                         f"(last {p['last_price'] or 'n/a'}, unrealized {_money(p['unrealized_pnl'])})")
    else:
        lines.append("- none")
    lines += ["", f"## Closed trades by strategy (all time; n < {MIN_SAMPLE} = low sample, do not generalise)"]
    for key, r in s_all["by_strategy"].items():
        lines.append(_rollup_line(key, r))
    if not s_all["by_strategy"]:
        lines.append("- no closed trades yet")
    lines += ["", "## Last 7 days"]
    for key, r in s_week["by_strategy"].items():
        lines.append(_rollup_line(key, r))
    if not s_week["by_strategy"]:
        lines.append("- no closed trades in the last 7 days")
    picks = scout_outcomes(14)
    lines += ["", "## Scout picks (last 14 days)"]
    for p in picks[-10:]:
        move = "no bars" if p["open_to_close_pct"] is None else f"open->close {p['open_to_close_pct']:+.2f}%"
        lines.append(f"- {p['session_date']} {p['ticker']} bias={p['bias']} conf={p['confidence']} {p['judgement']}: "
                     f"{move}{', traded' if p['traded'] else ''}")
    if not picks:
        lines.append("- none")
    if settings_view is not None:
        lines += ["", "## Adjustable settings (current values)"]
        for row in settings_view:
            lines.append(f"- {row['path']} = {json.dumps(row['value'])} (allowed: {row['allowed']})")
    if lessons is not None:
        lines += ["", "## Owner-approved lessons"]
        lines += [f"- [{l['id']}] {l['text']}" for l in lessons[:15]] or ["- none yet"]
    if recommendations is not None:
        lines += ["", "## Recent recommendations and owner decisions"]
        lines += [f"- #{r['id']} {r['status']}: {r['title']}" for r in recommendations[:10]] or ["- none yet"]
    return "\n".join(lines) + "\n"


def _rollup_line(key: str, r: dict) -> str:
    if not r.get("n"):
        return f"- {key}: no closed trades"
    flag = " LOW SAMPLE" if r["low_sample"] else ""
    return (f"- {key}: n={r['n']}{flag}, win {r['win_rate']:.0%}, net {_money(r['net_pnl'])}, "
            f"avg {r['avg_return_pct']:+.2f}%/trade, fees ${r['fees']:,.2f}, "
            f"slippage {'n/a' if r['avg_slippage_bp'] is None else str(r['avg_slippage_bp']) + 'bp'}, "
            f"hold {r['avg_holding_hours']}h")


def _latest_account() -> dict | None:
    with session() as conn:
        row = conn.execute("SELECT ts, total_asset, cash FROM broker_accounts ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def ab_comparison(limit_days: int = 30) -> dict:
    """Same-day A/B of the research agent: live arm (with memory and skills) vs shadow arm (without), per session.
    Each pick is scored against that session's stored 30m bars; 'no bars' is reported, never guessed. A 'hit' is a
    long pick that closed above its open (or a short below); bias 'none' picks are not scored."""
    from . import ai_agents

    since = (datetime.now(NY).date() - timedelta(days=limit_days)).isoformat()
    sessions: dict[str, dict] = defaultdict(lambda: {"live": None, "shadow": None})
    with session() as conn:
        ai_agents._ensure(conn)
        for arm, table in ai_agents.SIP_TABLES.items():
            for row in conn.execute(
                f"SELECT session_date, run_id, payload_json FROM {table} WHERE status='accepted' AND session_date>=? "
                "ORDER BY id", (since,)):
                sessions[row["session_date"]][arm] = {"run_id": row["run_id"], "payload": json.loads(row["payload_json"])}
    out, totals = [], {arm: {"scored": 0, "hits": 0, "picks": 0} for arm in ("live", "shadow")}
    for day in sorted(sessions):
        entry = {"session_date": day}
        for arm in ("live", "shadow"):
            run = sessions[day][arm]
            if run is None:
                entry[arm] = None
                continue
            picks = []
            for cand in run["payload"].get("candidates", []):
                move = _session_move(cand["ticker"], day)
                bias, oc = cand.get("direction_bias"), move["open_to_close_pct"]
                hit = None if bias == "none" or oc is None else (oc > 0 if bias == "long" else oc < 0)
                picks.append({"ticker": cand["ticker"], "bias": bias, "confidence": cand.get("confidence"),
                              "judgement": (cand.get("surprise") or {}).get("judgement"), "open_to_close_pct": oc, "hit": hit})
                totals[arm]["picks"] += 1
                if hit is not None:
                    totals[arm]["scored"] += 1
                    totals[arm]["hits"] += int(hit)
            entry[arm] = {"run_id": run["run_id"], "picks": picks,
                          "buyable": [p["ticker"] for p in picks if p["bias"] == "long" and (p["confidence"] or 0) >= 0.6]}
        if entry["live"] and entry["shadow"]:
            live_t = {p["ticker"] for p in entry["live"]["picks"]}
            shadow_t = {p["ticker"] for p in entry["shadow"]["picks"]}
            entry["overlap"] = sorted(live_t & shadow_t)
            entry["only_live"] = sorted(live_t - shadow_t)
            entry["only_shadow"] = sorted(shadow_t - live_t)
        out.append(entry)
    for t in totals.values():
        t["hit_rate"] = round(t["hits"] / t["scored"], 3) if t["scored"] else None
        t["low_sample"] = t["scored"] < MIN_SAMPLE
    return {"sessions": out, "totals": totals,
            "note": "live = with desk memory + skills; shadow = same agent without memory, never traded"}
