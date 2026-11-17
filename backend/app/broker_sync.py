"""Read-only broker observation import for the competition paper account.

The backend process cannot reach the moomoo MCP, but it can call the local moomoo CLI with a
structural read-only allowlist. This module pulls funds, positions and order history, stores them
in observation tables that are deliberately separate from `paper_orders` / `execution_fills`, and
compares the broker book against the engine ledger. It never submits, cancels or modifies an order.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

from . import moomoo
from .config import settings
from .db import session

SOURCE = "moomoo-cli:sim-read"
START_EQUITY = 100_000.0
MARKET_NAMES = {100: "US"}

_SIDE = {1: "buy", 2: "sell"}
_ORDER_TYPE = {1: "limit", 3: "market"}
_STATUS = {
    2: "submitted",
    3: "partially_filled",
    4: "filled",
    5: "cancelled",
    6: "failed",
}


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _iso(us: int | None) -> str | None:
    if not us:
        return None
    return datetime.fromtimestamp(us / 1_000_000, tz=timezone.utc).isoformat()


def _market_name(market_id: int) -> str:
    name = MARKET_NAMES.get(int(market_id))
    if not name:
        raise ValueError(f"no CLI market name for market_id {market_id}")
    return name


def _records(payload: Any, *keys: str) -> list[dict]:
    """Find the first list of dicts under the given keys (top level or inside data)."""
    nodes = [payload]
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        nodes.append(payload["data"])
    for node in nodes:
        if not isinstance(node, dict):
            continue
        for key in keys:
            value = node.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
    return []


def _orders_payload(result: moomoo.CliResult) -> tuple[list[dict], str | None]:
    if not result.ok:
        return [], (result.stderr or "order history failed")[:500]
    return _records(result.payload, "orders"), None


def _history(account_id: str, market: str, start_us: int, end_us: int) -> tuple[list[dict], str | None]:
    """Page through the CLI history until exhausted. Returns (orders, error)."""
    rows: list[dict] = []
    next_key: str | None = None
    for _ in range(10):
        result = moomoo.sim_history_orders(account_id, market, start_us, end_us, page_size=50, next_key=next_key)
        page, error = _orders_payload(result)
        if error:
            return rows, error
        rows.extend(page)
        pagination = (result.payload or {}).get("pagination") if isinstance(result.payload, dict) else None
        if not isinstance(pagination, dict) or not pagination.get("has_more"):
            return rows, None
        next_key = str(pagination.get("next_key") or "")
        if not next_key:
            return rows, None
    return rows, None


def _normalize_order(record: dict) -> dict | None:
    broker_order_id = str(record.get("order_id") or "").strip()
    if not broker_order_id:
        return None
    create_us = int(_num(record.get("create_time")) or 0)
    update_us = int(_num(record.get("update_time")) or 0) or None
    status_code = int(_num(record.get("status")) or 0)
    side_code = int(_num(record.get("side")) or 0)
    type_code = int(_num(record.get("order_type")) or 0)
    qty = _num(record.get("qty")) or 0.0
    cum_qty = _num(record.get("cum_qty")) or 0.0
    price = _num(record.get("avg_fill_price"))
    if not create_us:
        return None
    return {
        "broker_order_id": broker_order_id,
        "market": int(_num(record.get("market")) or 0),
        "symbol": str(record.get("symbol") or "").removeprefix("US.").strip().upper(),
        "stock_name": str(record.get("stock_name") or ""),
        "side": _SIDE.get(side_code, f"side_{side_code}"),
        "qty": qty,
        "order_type": _ORDER_TYPE.get(type_code, f"type_{type_code}"),
        "status_code": status_code,
        "status": _STATUS.get(status_code, f"status_{status_code}"),
        "cum_qty": cum_qty,
        "avg_fill_price": price if price and price > 0 else None,
        "order_time_type": int(_num(record.get("order_trade_time_type")) or 0) or None,
        "remark": str(record.get("text") or ""),
        "create_us": create_us,
        "update_us": update_us,
        "create_ts": _iso(create_us) or "",
        "update_ts": _iso(update_us),
        "raw": record,
    }


def _store_orders(account_id: str, orders: list[dict], now_iso: str) -> tuple[int, int]:
    new = 0
    for order in orders:
        with session() as conn:
            exists = conn.execute(
                "SELECT 1 FROM broker_orders WHERE account_id=? AND broker_order_id=?",
                (account_id, order["broker_order_id"]),
            ).fetchone()
            conn.execute(
                """
                INSERT INTO broker_orders(account_id, broker_order_id, market, symbol, stock_name, side, qty,
                                          order_type, status_code, status, cum_qty, avg_fill_price, order_time_type,
                                          remark, create_us, update_us, create_ts, update_ts, source, first_seen_at,
                                          observed_at, raw_json)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(account_id, broker_order_id) DO UPDATE SET
                    status_code=excluded.status_code, status=excluded.status, cum_qty=excluded.cum_qty,
                    avg_fill_price=excluded.avg_fill_price, update_us=excluded.update_us,
                    update_ts=excluded.update_ts, remark=excluded.remark, observed_at=excluded.observed_at,
                    raw_json=excluded.raw_json
                """,
                (
                    account_id,
                    order["broker_order_id"],
                    order["market"],
                    order["symbol"],
                    order["stock_name"],
                    order["side"],
                    order["qty"],
                    order["order_type"],
                    order["status_code"],
                    order["status"],
                    order["cum_qty"],
                    order["avg_fill_price"],
                    order["order_time_type"],
                    order["remark"],
                    order["create_us"],
                    order["update_us"],
                    order["create_ts"],
                    order["update_ts"],
                    SOURCE,
                    now_iso,
                    now_iso,
                    json.dumps(order["raw"])[:20000],
                ),
            )
            if not exists:
                new += 1
    return len(orders), new


def _store_fills(account_id: str, orders: list[dict], now_iso: str) -> tuple[int, int]:
    """One aggregate fill row per order (the simulation API reports cumulative quantity, no commission)."""
    filled = [o for o in orders if o["cum_qty"] > 0 and o["avg_fill_price"]]
    new = 0
    for order in filled:
        with session() as conn:
            exists = conn.execute(
                "SELECT 1 FROM broker_fills WHERE account_id=? AND broker_order_id=?",
                (account_id, order["broker_order_id"]),
            ).fetchone()
            conn.execute(
                """
                INSERT INTO broker_fills(account_id, broker_order_id, symbol, side, qty, price, filled_us,
                                         filled_ts, fee, fee_source, source, first_seen_at, observed_at, raw_json)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(account_id, broker_order_id) DO UPDATE SET
                    qty=excluded.qty, price=excluded.price, filled_us=excluded.filled_us,
                    filled_ts=excluded.filled_ts, observed_at=excluded.observed_at, raw_json=excluded.raw_json
                """,
                (
                    account_id,
                    order["broker_order_id"],
                    order["symbol"],
                    order["side"],
                    order["cum_qty"],
                    order["avg_fill_price"],
                    order["update_us"] or order["create_us"],
                    order["update_ts"] or order["create_ts"],
                    None,
                    "not_reported",
                    SOURCE,
                    now_iso,
                    now_iso,
                    json.dumps(order["raw"])[:20000],
                ),
            )
            if not exists:
                new += 1
    return len(filled), new


def _positions(result: moomoo.CliResult) -> tuple[list[dict], str | None]:
    if not result.ok:
        return [], (result.stderr or "position query failed")[:500]
    rows = _records(result.payload, "positions", "data")
    out = []
    for row in rows:
        out.append(
            {
                "symbol": str(row.get("symbol") or "").removeprefix("US.").upper(),
                "qty": _num(row.get("qty")) or 0.0,
                "qty_avbl": _num(row.get("qty_avbl")),
                "cost_price": _num(row.get("cost_price")),
                "cur_price": _num(row.get("cur_price")),
                "market_value": _num(row.get("mv")),
                "profit": _num(row.get("profit")),
                "today_turnover": _num(row.get("today_turnover")),
            }
        )
    return out, None


def _funds(result: moomoo.CliResult) -> tuple[dict | None, str | None]:
    if not result.ok:
        return None, (result.stderr or "funds query failed")[:500]
    data = moomoo.envelope_data(result.payload)
    if not isinstance(data, dict):
        return None, "funds response was not an object"
    return {
        "total_asset": _num(data.get("total_asset")),
        "cash": _num(data.get("balance")),
        "market_value": _num(data.get("mv")),
        "long_market_value": _num(data.get("long_mv")),
        "short_market_value": _num(data.get("short_mv")),
        "buying_power": _num(data.get("max_power_long")),
        "hold": _num(data.get("hold")),
        "raw": data,
    }, None


def _last_account(account_id: str) -> dict | None:
    with session() as conn:
        row = conn.execute(
            "SELECT * FROM broker_accounts WHERE account_id=? ORDER BY ts DESC, id DESC LIMIT 1",
            (account_id,),
        ).fetchone()
    return dict(row) if row else None


def _store_account(account_id: str, market: str, funds: dict, positions: list[dict], now_iso: str) -> str:
    positions_json = json.dumps(positions, sort_keys=True)
    last = _last_account(account_id)
    if last and all(
        last.get(key) == funds.get(key) for key in ("total_asset", "cash", "market_value", "buying_power", "hold")
    ) and last.get("positions_json") == positions_json:
        return "unchanged"
    with session() as conn:
        conn.execute(
            """
            INSERT INTO broker_accounts(account_id, market, ts, total_asset, cash, market_value,
                                        long_market_value, short_market_value, buying_power, hold,
                                        positions_json, source, raw_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                account_id,
                market,
                now_iso,
                funds.get("total_asset"),
                funds.get("cash"),
                funds.get("market_value"),
                funds.get("long_market_value"),
                funds.get("short_market_value"),
                funds.get("buying_power"),
                funds.get("hold"),
                positions_json,
                SOURCE,
                json.dumps(funds.get("raw", {}))[:20000],
            ),
        )
    return "recorded"


def _engine_positions(account_id: str) -> list[dict]:
    """The automated execution ledger. Read-only here: observations never write to it."""
    with session() as conn:
        rows = conn.execute(
            "SELECT symbol, qty, avg_price FROM execution_positions WHERE account_id=?", (account_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def _engine_orders(account_id: str, since_iso: str) -> list[dict]:
    with session() as conn:
        rows = conn.execute(
            "SELECT idempotency, broker_order_id, status FROM paper_orders WHERE created_at >= ?",
            (since_iso,),
        ).fetchall()
    return [dict(row) for row in rows]


def _agent_cash() -> dict | None:
    with session() as conn:
        row = conn.execute(
            "SELECT value, updated_at FROM system_state WHERE key='execution.cash'"
        ).fetchone()
    if not row:
        return None
    try:
        value = json.loads(row["value"])
    except (TypeError, ValueError):
        return None
    return {
        "total_asset": _num(value.get("total_asset")),
        "cash": _num(value.get("cash")),
        "reported_at": row["updated_at"],
    }


def reconcile(
    account_id: str,
    positions: list[dict],
    orders: list[dict],
    funds: dict | None,
    now_iso: str,
    orders_available: bool = True,
) -> dict:
    broker_positions = {row["symbol"]: float(row["qty"] or 0.0) for row in positions if abs(float(row["qty"] or 0.0)) > 1e-9}
    ledger = {row["symbol"]: float(row["qty"] or 0.0) for row in _engine_positions(account_id)}
    mismatches = [
        {"symbol": symbol, "broker_qty": broker_positions.get(symbol, 0.0), "ledger_qty": ledger.get(symbol, 0.0)}
        for symbol in sorted(set(broker_positions) | set(ledger))
        if abs(broker_positions.get(symbol, 0.0) - ledger.get(symbol, 0.0)) > 1e-6
    ]

    since_iso = min((order["create_ts"] for order in orders if order["create_ts"]), default=now_iso)
    engine_orders = _engine_orders(account_id, since_iso)
    engine_ids = {row["broker_order_id"] for row in engine_orders if row.get("broker_order_id")}
    broker_ids = {order["broker_order_id"] for order in orders}
    if orders_available:
        unrouted = sorted(broker_ids - engine_ids)
        missing_at_broker = sorted(rid for rid in engine_ids - broker_ids if rid)
    else:
        # A failed history query must not be reported as "everything the engine routed is missing".
        unrouted, missing_at_broker = [], []

    agent = _agent_cash()
    cash_drift = None
    if funds and agent and funds.get("total_asset") is not None and agent.get("total_asset") is not None:
        cash_drift = round(float(funds["total_asset"]) - float(agent["total_asset"]), 6)

    if not positions:
        status = "unavailable"
    elif mismatches or missing_at_broker or (cash_drift is not None and abs(cash_drift) > 0.01):
        status = "mismatch"
    else:
        status = "match"
    if not orders_available:
        routing = "unavailable"
    elif not orders:
        routing = "no_orders"
    else:
        routing = "supervised_unrouted" if unrouted else "aligned"

    detail = {
        "read_only": True,
        "broker_as_of": now_iso,
        "broker_positions": [{"symbol": s, "qty": q} for s, q in sorted(broker_positions.items())],
        "engine_ledger_positions": [{"symbol": s, "qty": q} for s, q in sorted(ledger.items())],
        "position_mismatches": mismatches,
        "broker_orders_not_routed_by_engine": unrouted,
        "engine_orders_missing_at_broker": missing_at_broker,
        "agent_cash": agent,
        "cash_drift": cash_drift,
        "counts": {"broker_orders": len(orders), "engine_orders": len(engine_orders), "supervised_unrouted": len(unrouted)},
        "note": "Read-only comparison. Observed broker orders are never converted into engine tickets and positions are never auto-healed.",
    }
    return {"ts": now_iso, "status": status, "routing": routing, "detail": detail}


def _last_reconciliation(account_id: str) -> dict | None:
    with session() as conn:
        row = conn.execute(
            "SELECT ts, status, routing, detail_json FROM broker_reconciliations WHERE account_id=? ORDER BY id DESC LIMIT 1",
            (account_id,),
        ).fetchone()
    if not row:
        return None
    return {
        "ts": row["ts"],
        "status": row["status"],
        "routing": row["routing"],
        "detail": json.loads(row["detail_json"] or "{}"),
    }


def _stable_detail(detail: dict) -> str:
    """Drop the volatile pull timestamp so identical books do not re-log a reconciliation."""
    stable = {key: value for key, value in detail.items() if key != "broker_as_of"}
    return json.dumps(stable, sort_keys=True)


def _store_reconciliation(account_id: str, result: dict) -> bool:
    previous = _last_reconciliation(account_id)
    detail_json = json.dumps(result["detail"], sort_keys=True)
    if previous:
        if (
            previous["status"] == result["status"]
            and previous["routing"] == result["routing"]
            and _stable_detail(previous["detail"]) == _stable_detail(result["detail"])
        ):
            return False
    with session() as conn:
        conn.execute(
            "INSERT INTO broker_reconciliations(ts, account_id, status, routing, detail_json) VALUES (?,?,?,?,?)",
            (result["ts"], account_id, result["status"], result["routing"], detail_json),
        )
        summary = f"broker {result['status']} · {len(result['detail']['position_mismatches'])} position diff(s) · {result['routing']}"
        conn.execute(
            "INSERT INTO decisions(ts, actor, kind, summary, payload_json) VALUES (?,?,?,?,?)",
            (result["ts"], "broker-sync", "broker_reconciliation", summary, detail_json[:20000]),
        )
    return True


def sync(account_id: str | None = None, lookback_days: int = 7, now: datetime | None = None) -> dict:
    """Pull the broker book read-only and persist observations. Never places or cancels an order."""
    account = account_id or settings.account_id
    if account != settings.account_id:
        raise ValueError(f"broker sync is restricted to the configured account {settings.account_id}")

    started = time.perf_counter()
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    market = _market_name(settings.market_id)
    now_dt = now or datetime.now(timezone.utc)
    start_us = int((now_dt.timestamp() - lookback_days * 86_400) * 1_000_000)
    end_us = int((now_dt.timestamp() + 86_400) * 1_000_000)

    errors: list[str] = []
    funds_result = moomoo.sim_funds(account)
    funds, funds_error = _funds(funds_result)
    if funds_error:
        errors.append(f"funds: {funds_error}")
    positions_result = moomoo.sim_positions(account, market)
    position_rows, positions_error = _positions(positions_result)
    if positions_error:
        errors.append(f"positions: {positions_error}")
    history_rows, orders_error = _history(account, market, start_us, end_us)
    if orders_error:
        errors.append(f"orders: {orders_error}")

    orders = [row for row in (_normalize_order(record) for record in history_rows) if row]
    orders_seen, orders_new = _store_orders(account, orders, now_iso)
    fills_seen, fills_new = _store_fills(account, orders, now_iso)
    snapshot = "skipped"
    if funds and not funds_error:
        snapshot = _store_account(account, market, funds, position_rows, now_iso)

    reconciliation = None
    if position_rows:
        reconciliation = reconcile(account, position_rows, orders, funds, now_iso, orders_available=not orders_error)
        _store_reconciliation(account, reconciliation)

    if errors and (not funds or not position_rows):
        status = "failed"
    elif errors:
        status = "partial"
    else:
        status = "ok"
    duration_ms = int((time.perf_counter() - started) * 1000)
    with session() as conn:
        conn.execute(
            """
            INSERT INTO broker_sync_runs(ts, account_id, status, orders_seen, orders_new, fills_seen, fills_new,
                                         snapshot, error, duration_ms)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                now_iso,
                account,
                status,
                orders_seen,
                orders_new,
                fills_seen,
                fills_new,
                snapshot,
                "; ".join(errors)[:1000] or None,
                duration_ms,
            ),
        )
    return {
        "status": status,
        "account_id": account,
        "synced_at": now_iso,
        "orders": {"seen": orders_seen, "new": orders_new},
        "fills": {"seen": fills_seen, "new": fills_new},
        "snapshot": snapshot,
        "reconciliation": reconciliation,
        "errors": errors,
        "duration_ms": duration_ms,
        "read_only": True,
    }


def reconcile_only() -> dict:
    """Recompare the last stored broker observation with the engine ledger. No broker call, no writes to orders."""
    account = settings.account_id
    last = _last_account(account)
    if not last:
        return {"status": "unavailable", "detail": "no broker observation yet; run a read-only sync first"}
    positions = json.loads(last["positions_json"] or "[]")
    with session() as conn:
        rows = conn.execute(
            "SELECT * FROM broker_orders WHERE account_id=? ORDER BY create_us DESC LIMIT 500", (account,)
        ).fetchall()
    orders = [
        {
            "broker_order_id": row["broker_order_id"],
            "create_ts": row["create_ts"],
            "symbol": row["symbol"],
            "side": row["side"],
            "status": row["status"],
            "cum_qty": row["cum_qty"],
            "avg_fill_price": row["avg_fill_price"],
        }
        for row in rows
    ]
    result = reconcile(account, positions, orders, {"total_asset": last["total_asset"]}, datetime.now(timezone.utc).isoformat())
    _store_reconciliation(account, result)
    return result


def _sync_run() -> dict | None:
    with session() as conn:
        row = conn.execute(
            "SELECT ts, status, orders_seen, orders_new, fills_seen, fills_new, snapshot, error, duration_ms "
            "FROM broker_sync_runs WHERE account_id=? ORDER BY id DESC LIMIT 1",
            (settings.account_id,),
        ).fetchone()
    return dict(row) if row else None


def _order_rows(limit: int = 200) -> list[dict]:
    with session() as conn:
        rows = conn.execute(
            """
            SELECT broker_order_id, symbol, stock_name, side, qty, order_type, status, status_code, cum_qty,
                   avg_fill_price, remark, create_ts, update_ts, create_us, observed_at
            FROM broker_orders WHERE account_id=? ORDER BY create_us DESC LIMIT ?
            """,
            (settings.account_id, min(limit, 500)),
        ).fetchall()
    return [dict(row) for row in rows]


def _fill_rows(limit: int = 200) -> list[dict]:
    with session() as conn:
        rows = conn.execute(
            """
            SELECT broker_order_id, symbol, side, qty, price, filled_ts, filled_us, fee, fee_source, observed_at
            FROM broker_fills WHERE account_id=? ORDER BY filled_us DESC LIMIT ?
            """,
            (settings.account_id, min(limit, 500)),
        ).fetchall()
    return [dict(row) for row in rows]


def latest() -> dict:
    last = _last_account(settings.account_id)
    positions = json.loads(last["positions_json"] or "[]") if last else []
    reconciliation = _last_reconciliation(settings.account_id)
    account = None
    if last:
        total = last["total_asset"]
        account = {
            "account_id": last["account_id"],
            "market": last["market"],
            "as_of": last["ts"],
            "total_asset": total,
            "cash": last["cash"],
            "market_value": last["market_value"],
            "buying_power": last["buying_power"],
            "positions": positions,
            "pnl_vs_start": round(total - START_EQUITY, 6) if total is not None else None,
            "source": SOURCE,
            "read_only": True,
        }
    return {
        "account": account,
        "orders": _order_rows(),
        "fills": _fill_rows(),
        "sync": _sync_run(),
        "reconciliation": reconciliation,
        "fees_reported": False,
        "note": (
            "Broker observations are read-only. They are stored separately from the automated execution "
            "ledger and are never converted into tickets."
        ),
        "paper_only": True,
    }
