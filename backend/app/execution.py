from __future__ import annotations

import json
import math
import threading
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import pandas as pd

from . import market_calendar, market_data, risk, strategy_noise_band as strat
from .config import settings
from .db import session
from .watchdog import TIMEFRAME_LIMIT_SECONDS

NY = ZoneInfo("America/New_York")

COMPETITION_TITLE = "Moomoo x Qoder AI Paper Trading Agent Challenge"
FORBIDDEN_ACCOUNT_IDS = {"5825020"}

EXECUTION_LIMITS = {
    "symbol_budget": 0.38,            # competition 40% cap minus a 2% safety buffer
    "gross_budget": 1.00,
    "cash_buffer": 0.01,
    "stale_price_pct": 0.01,
    "max_quote_age_seconds": 900,
    "reconciliation_max_age_seconds": 900,
    "daily_loss_cutoff": 0.02,
    "max_orders_per_day": 200,
}

OPEN_STATUSES = ("pending", "submitted", "partially_filled", "approved_pending_dispatch", "unknown")
# Only tickets that passed the gate and were prepared for the agent may accept a broker report.
REPORTABLE_STATUSES = {"pending", "unknown", "submitted", "partially_filled", "filled"}
REPORT_STATUSES = {"filled", "partially_filled", "submitted", "rejected", "failed", "unknown"}
_LOCK = threading.RLock()
_SYMBOL_LOCKS: dict[str, threading.Lock] = defaultdict(threading.Lock)


class BrokerError(RuntimeError):
    pass


class BrokerUnavailable(BrokerError):
    pass


@dataclass
class Intent:
    strategy: str
    symbol: str
    side: str          # buy | sell
    qty: float
    price: float       # reference price for limit orders / risk checks
    idempotency: str
    order_type: str = "market"  # market | limit
    limit_price: float | None = None
    note: str = ""


def _iso_now(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).isoformat()


def _ny_today(now: datetime | None = None) -> datetime:
    now = now or datetime.now(NY)
    if now.tzinfo is None:
        now = now.replace(tzinfo=NY)
    return now.astimezone(NY)


def _day_start_utc(now: datetime | None = None) -> str:
    return _ny_today(now).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()


def _to_float(value: Any, default: float | None = None) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- brokers


class Broker(Protocol):
    name: str

    def account(self) -> dict: ...
    def cash(self) -> dict: ...
    def positions(self) -> dict[str, dict]: ...
    def submit(self, payload: dict) -> dict: ...
    def open_orders(self) -> list[dict]: ...
    def short_capacity(self, symbol: str) -> float | None: ...


class MockBroker:
    """Deterministic in-memory broker for lifecycle tests. Never touches the network."""

    name = "mock"

    def __init__(
        self,
        *,
        account_id: str | None = None,
        market: int | None = None,
        account_type: int = 2,
        title: str = COMPETITION_TITLE,
        permissions: str = "trade",
        cash: float = 100_000.0,
        positions: dict[str, float] | None = None,
        outcome: str = "filled",
        short_capacity: float | None = 1_000.0,
    ) -> None:
        self.account_id = account_id or settings.account_id
        self.market = market if market is not None else settings.market_id
        self.account_type = account_type
        self.title = title
        self.permissions = permissions
        self.cash_balance = cash
        self.book = {symbol: {"qty": qty, "avg_price": 100.0} for symbol, qty in (positions or {}).items()}
        self.outcome = outcome
        self.short_capacity_qty = short_capacity
        self.orders: list[dict] = []
        self._seq = 0

    def account(self) -> dict:
        return {
            "ok": True,
            "account_id": self.account_id,
            "market": self.market,
            "account_type": self.account_type,
            "title": self.title,
            "permissions": self.permissions,
        }

    def cash(self) -> dict:
        mv = sum(row["qty"] * row["avg_price"] for row in self.book.values())
        return {"ok": True, "cash": self.cash_balance, "total_asset": self.cash_balance + mv, "buying_power": self.cash_balance * 2}

    def positions(self) -> dict[str, dict]:
        return {symbol: dict(row) for symbol, row in self.book.items() if abs(row["qty"]) > 1e-9}

    def short_capacity(self, symbol: str) -> float | None:
        return self.short_capacity_qty

    def open_orders(self) -> list[dict]:
        return [dict(order) for order in self.orders if order["status"] in {"filled", "partially_filled", "working"}]

    def submit(self, payload: dict) -> dict:
        if payload.get("order_side") not in (1, 2):
            raise BrokerError("invalid order side")
        self._seq += 1
        broker_id = f"MOCK-{self._seq:05d}"
        qty = float(payload["qty"])
        price = float(payload.get("price") or 100.0)
        side = 1 if payload["order_side"] == 1 else -1
        record = {"broker_order_id": broker_id, "status": "working", "filled_qty": 0.0, "avg_price": price, "text": payload.get("text", "")}
        self.orders.append(record)
        if self.outcome == "timeout":
            # The broker accepted the order but the response was lost.
            record.update(status="filled", filled_qty=qty)
            self._apply(side, payload["symbol"].removeprefix("US."), qty, price)
            raise TimeoutError("simulated response timeout after acceptance")
        if self.outcome == "error":
            record.update(status="working")
            raise BrokerUnavailable("simulated transport fault")
        if self.outcome == "failed":
            record.update(status="rejected")
            raise BrokerError("simulated broker fault before acceptance")
        if self.outcome == "rejected":
            record.update(status="rejected")
            return {"kind": "rejected", "broker_order_id": broker_id, "error": "simulated rejection", "raw": record}
        filled = qty / 2 if self.outcome == "partial" else qty
        record.update(status="partially_filled" if filled < qty else "filled", filled_qty=filled)
        self._apply(side, payload["symbol"].removeprefix("US."), filled, price)
        kind = "partially_filled" if filled < qty else "filled"
        return {
            "kind": kind,
            "broker_order_id": broker_id,
            "filled_qty": filled,
            "avg_price": price,
            "fills": [{"qty": filled, "price": price, "commission": 0.0, "ts": _iso_now()}],
            "raw": record,
        }

    def _apply(self, side: int, symbol: str, qty: float, price: float) -> None:
        self.cash_balance -= side * qty * price
        row = self.book.setdefault(symbol, {"qty": 0.0, "avg_price": price})
        new_qty = row["qty"] + side * qty
        if abs(row["qty"]) < 1e-9 or (row["qty"] > 0) != (new_qty > 0):
            row["avg_price"] = price
        row["qty"] = new_qty


class McpTicketBroker:
    """MCP is not reachable from the FastAPI process, so the engine emits approved dispatch tickets.

    A Qoder Cloud Agent holding the `sim_trade_*` tools is the only component allowed to turn a
    ticket into an order, and only when automation is explicitly enabled. Until the agent reports
    a verified account state, every preflight check fails closed.
    """

    name = "mcp_ticket"

    def account(self) -> dict:
        state = _state("execution.account")
        if not state:
            return {"ok": False, "error": "No agent-reported paper account state yet; verify via the MCP sim tools first."}
        return json.loads(state)

    def cash(self) -> dict:
        state = _state("execution.cash")
        if not state:
            return {"ok": False, "error": "No agent-reported cash snapshot yet."}
        return json.loads(state)

    def positions(self) -> dict[str, dict]:
        rows = _state("execution.broker_positions")
        return json.loads(rows) if rows else {}

    def open_orders(self) -> list[dict]:
        rows = _state("execution.broker_orders")
        return json.loads(rows) if rows else []

    def short_capacity(self, symbol: str) -> float | None:
        state = _state("execution.short_capacity")
        if not state:
            return None
        return _to_float(json.loads(state).get(symbol))

    def submit(self, payload: dict) -> dict:
        # Never called: the engine only marks tickets for the agent when automation is enabled.
        raise BrokerUnavailable("MCP tickets are dispatched by the Qoder execution agent, not the backend process")


# --------------------------------------------------------------------------- state helpers


def _state(key: str) -> str | None:
    with session() as conn:
        row = conn.execute("SELECT value FROM system_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def _set_state(key: str, value: Any) -> None:
    with session() as conn:
        conn.execute(
            "INSERT INTO system_state(key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, json.dumps(value) if not isinstance(value, str) else value, _iso_now()),
        )


def _event(strategy: str, rule: str, severity: str, detail: str) -> None:
    risk.record_event(strategy, rule, severity, detail)


def _ledger_positions(account_id: str) -> dict[str, dict]:
    with session() as conn:
        rows = conn.execute("SELECT symbol, qty, avg_price FROM execution_positions WHERE account_id=?", (account_id,)).fetchall()
    return {row["symbol"]: {"qty": float(row["qty"]), "avg_price": float(row["avg_price"])} for row in rows}


def _apply_fill(account_id: str, symbol: str, signed_qty: float, price: float) -> None:
    with session() as conn:
        row = conn.execute(
            "SELECT qty, avg_price FROM execution_positions WHERE account_id=? AND symbol=?", (account_id, symbol)
        ).fetchone()
        old_qty = float(row["qty"]) if row else 0.0
        old_avg = float(row["avg_price"]) if row else 0.0
        new_qty = old_qty + signed_qty
        if abs(new_qty) < 1e-9:
            conn.execute("DELETE FROM execution_positions WHERE account_id=? AND symbol=?", (account_id, symbol))
            return
        if abs(old_qty) < 1e-9 or (old_qty > 0) != (new_qty > 0):
            avg = price
        else:
            avg = (abs(old_qty) * old_avg + abs(signed_qty) * price) / (abs(old_qty) + abs(signed_qty))
        conn.execute(
            "INSERT INTO execution_positions(account_id, symbol, qty, avg_price, source, updated_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(account_id, symbol) DO UPDATE SET qty=excluded.qty, avg_price=excluded.avg_price, "
            "source=excluded.source, updated_at=excluded.updated_at",
            (account_id, symbol, new_qty, avg, "broker", _iso_now()),
        )


def _record_fill(intent_id: str, broker_order_id: str | None, fill: dict) -> None:
    with session() as conn:
        conn.execute(
            "INSERT INTO execution_fills(idempotency, broker_order_id, ts, qty, price, commission, raw_json) VALUES (?,?,?,?,?,?,?)",
            (
                intent_id,
                broker_order_id,
                str(fill.get("ts") or _iso_now()),
                float(fill["qty"]),
                float(fill["price"]),
                float(fill.get("commission") or 0.0),
                json.dumps(fill),
            ),
        )


def _orders_today(now: datetime | None = None) -> int:
    with session() as conn:
        row = conn.execute("SELECT COUNT(*) FROM paper_orders WHERE created_at >= ?", (_day_start_utc(now),)).fetchone()
    return int(row[0]) if row else 0


def _open_keys() -> set[str]:
    placeholders = ",".join("?" for _ in OPEN_STATUSES)
    with session() as conn:
        rows = conn.execute(f"SELECT idempotency FROM paper_orders WHERE status IN ({placeholders})", OPEN_STATUSES).fetchall()
    return {row["idempotency"] for row in rows}


def latest_quote(symbol: str) -> tuple[int | None, float | None]:
    bars = market_data.load_bars(symbol, "30m")
    if bars.empty:
        return None, None
    last = bars.iloc[-1]
    return int(last["ts"]), float(last["close"])


def _day_equity(total_asset: float, now: datetime) -> tuple[float, float]:
    day_key = f"execution.day_start_equity.{_ny_today(now).date().isoformat()}"
    stored = _state(day_key)
    if stored is None:
        _set_state(day_key, total_asset)
        start = total_asset
    else:
        start = float(stored)
    peak = _to_float(_state("execution.peak_equity"), total_asset) or total_asset
    if total_asset > peak:
        peak = total_asset
        _set_state("execution.peak_equity", peak)
    return start, max(start, peak)


# --------------------------------------------------------------------------- engine


class ExecutionEngine:
    def __init__(self, broker: Broker, *, allow_delivery: bool, account_id: str | None = None) -> None:
        self.broker = broker
        self.allow_delivery = allow_delivery
        self.account_id = account_id or settings.account_id
        self.market_id = settings.market_id

    # ---------------------------------------------------------------- preflight

    def preflight(self) -> dict:
        checks: list[dict[str, Any]] = []

        def check(rule: str, passed: bool, detail: str) -> None:
            checks.append({"rule": rule, "passed": bool(passed), "detail": detail})

        check("account_configured", bool(self.account_id), f"account_id={self.account_id or 'missing'}")
        check("not_legacy_practice", self.account_id not in FORBIDDEN_ACCOUNT_IDS, f"account_id={self.account_id}")
        check("market_us_margin", self.market_id == 100, f"market_id={self.market_id}")
        try:
            account = self.broker.account()
        except BrokerError as exc:
            account = {"ok": False, "error": str(exc)}
        check("broker_reachable", bool(account.get("ok")), str(account.get("error") or "ok"))
        check(
            "account_identity",
            str(account.get("account_id")) == self.account_id
            and _to_float(account.get("market"), -1) == float(self.market_id),
            f"broker account {account.get('account_id')} market {account.get('market')}",
        )
        check(
            "competition_account_type",
            _to_float(account.get("account_type"), -1) == 2,
            f"account_type={account.get('account_type')}",
        )
        title = str(account.get("title") or "")
        check("competition_account_title", "challenge" in title.lower(), title or "no title reported")
        check("trading_permission", str(account.get("permissions") or "") == "trade", f"permissions={account.get('permissions')}")
        cash = {}
        try:
            cash = self.broker.cash()
        except BrokerError as exc:
            cash = {"ok": False, "error": str(exc)}
        check("cash_available", bool(cash.get("ok")) and _to_float(cash.get("total_asset"), 0) > 0, str(cash.get("error") or f"total_asset={cash.get('total_asset')}"))
        return {"passed": all(row["passed"] for row in checks), "checks": checks}

    # ---------------------------------------------------------------- evaluation

    def _reference_position(self, symbol: str) -> dict[str, float]:
        positions = self.broker.positions()
        return positions.get(symbol, {"qty": 0.0, "avg_price": 0.0})

    def evaluate(self, intent: Intent, *, now: datetime | None = None, require_heartbeat: bool = False) -> dict:
        now = _ny_today(now)
        checks: list[dict[str, Any]] = []
        preflight = self.preflight()
        checks.extend(preflight["checks"])

        def check(rule: str, passed: bool, detail: str) -> None:
            checks.append({"rule": rule, "passed": bool(passed), "detail": detail})

        try:
            cash = self.broker.cash()
            positions = self.broker.positions()
        except BrokerError as exc:
            cash, positions = {"ok": False, "error": str(exc)}, {}
            check("broker_state", False, str(exc))

        equity = _to_float(cash.get("total_asset"), 0.0) or 0.0
        if equity > 0:
            day_start, peak = _day_equity(equity, now)
        else:
            day_start = peak = None

        ts, close = latest_quote(intent.symbol)
        age = int(now.timestamp() - ts) if ts else None
        calendar = market_calendar.session_for(now)
        phase = calendar.phase
        open_positions = {s: {"qty": float(p["qty"]), "price": float(p["avg_price"])} for s, p in positions.items()}

        existing = self._reference_position(intent.symbol)["qty"]
        signed = intent.qty if intent.side == "buy" else -intent.qty
        projected = existing + signed
        entry = abs(projected) > abs(existing) + 1e-9
        reduces = abs(projected) < abs(existing) - 1e-9

        market = risk.MarketContext(
            data_age_seconds=age,
            is_market_open=None if calendar.accepting_orders else False,
            now=now,
            kill_switch=risk.kill_switch_engaged(),
            open_idempotency_keys=_open_keys(),
            orders_today=_orders_today(now),
            session=calendar.to_dict(),
            extended_hours=False,
        )
        portfolio = risk.Portfolio(
            equity=equity,
            cash=_to_float(cash.get("cash"), 0.0) or 0.0,
            positions=open_positions,
            day_start_equity=day_start,
            peak_equity=peak,
        )
        order = risk.OrderIntent(
            strategy=intent.strategy,
            symbol=intent.symbol,
            side=intent.side,
            qty=intent.qty,
            price=intent.limit_price or intent.price,
            idempotency=intent.idempotency,
            mode="paper",
        )
        risk_result = risk.evaluate(order, portfolio, market)
        checks.extend(risk_result["checks"])

        price = intent.limit_price or intent.price
        check("price_positive", price > 0, f"price={price}")
        if close:
            deviation = abs(price / close - 1) if close > 0 else 1.0
            check(
                "stale_price",
                deviation <= EXECUTION_LIMITS["stale_price_pct"],
                f"{intent.symbol} order {price:.4f} vs last close {close:.4f} ({deviation:.2%})",
            )
        else:
            check("stale_price", False, f"{intent.symbol}: no 30m bar to validate price against")

        weight = abs(projected) * price / equity if equity > 0 else float("inf")
        check(
            "execution_symbol_budget",
            weight < EXECUTION_LIMITS["symbol_budget"],
            f"{intent.symbol} projected weight {weight:.2%} (budget <{EXECUTION_LIMITS['symbol_budget']:.0%})",
        )

        strategy_ok, strategy_detail = market_calendar.strategy_allows_phase(intent.strategy, phase)
        check(
            "strategy_session",
            strategy_ok or reduces,
            f"{strategy_detail} (session={phase}); exits may still reduce exposure",
        )
        type_ok, type_detail = market_calendar.order_type_allowed(phase, intent.order_type)
        check("order_type_session", type_ok, type_detail)

        if intent.side == "buy":
            cost = intent.qty * price * (1 + EXECUTION_LIMITS["cash_buffer"]) + intent.qty * 0.0035
            check("buying_power", cost <= (_to_float(cash.get("cash"), 0.0) or 0.0), f"buy cost {cost:.2f} vs cash {cash.get('cash')}")
        elif entry:
            capacity = self.broker.short_capacity(intent.symbol)
            check(
                "short_capacity",
                capacity is not None and intent.qty <= capacity,
                f"short qty {intent.qty:g} vs capacity {capacity if capacity is not None else 'unverified'}",
            )

        if entry and now >= calendar.entry_cutoff:
            check(
                "eod_entries",
                False,
                f"new exposure is blocked at or after {calendar.entry_cutoff.strftime('%H:%M')} ET",
            )

        if require_heartbeat:
            heartbeat = scheduler_health(now=now)
            check("scheduler_heartbeat", heartbeat["status"] == "ok", f"last tick {heartbeat.get('last_tick') or 'never'}")

        allowed = all(row["passed"] for row in checks)
        return {
            "allowed": allowed,
            "checks": checks,
            "violations": [row for row in checks if not row["passed"]],
            "risk": risk_result,
            "reference": {"ts": ts, "close": close, "age_seconds": age, "phase": phase, "session": calendar.to_dict()},
            "evaluated_at": now.isoformat(),
        }

    # ---------------------------------------------------------------- submission

    def _payload(self, intent: Intent) -> dict:
        payload = {
            "acc_id": self.account_id,
            "market": self.market_id,
            "symbol": f"US.{intent.symbol}",
            "order_side": 1 if intent.side == "buy" else 2,
            "order_type": 3 if intent.order_type == "market" else 1,
            "qty": f"{intent.qty:g}",
            "order_trade_time_type": 0,
            "text": f"{intent.strategy}:{intent.idempotency}"[:100],
        }
        if intent.order_type == "limit":
            payload["price"] = f"{(intent.limit_price or intent.price):.4f}"
        return payload

    def submit(self, intent: Intent, *, now: datetime | None = None, allow_delivery: bool | None = None) -> dict:
        delivery = self.allow_delivery if allow_delivery is None else allow_delivery
        with _LOCK, _SYMBOL_LOCKS[intent.symbol]:
            existing = self._load_order(intent.idempotency)
            if existing:
                return {"status": "duplicate", "order": existing}
            evaluation = self.evaluate(intent, now=now)
            if not evaluation["allowed"]:
                order = self._store_order(intent, "blocked", error=self._violation_summary(evaluation))
                self._decision(intent, "DENY", evaluation, order)
                return {"status": "blocked", "order": order, "evaluation": evaluation}
            if not delivery:
                order = self._store_order(intent, "blocked_disabled", error="automation disabled; deterministic checks passed")
                self._decision(intent, "BLOCKED-DISABLED", evaluation, order)
                return {"status": "blocked_disabled", "order": order, "evaluation": evaluation}

            payload = self._payload(intent)
            order = self._store_order(intent, "pending", payload_json=payload)
            try:
                result = self.broker.submit(payload)
            except (TimeoutError, BrokerUnavailable) as exc:
                order = self._update_order(
                    intent.idempotency,
                    status="unknown",
                    error=str(exc)[:300],
                    submitted_at=_iso_now(),
                )
                _event(intent.strategy, "order_unknown", "critical", f"{intent.symbol} {intent.side} {intent.qty:g}: {exc}")
                self._decision(intent, "UNKNOWN", evaluation, order)
                return {"status": "unknown", "order": order, "evaluation": evaluation}
            except BrokerError as exc:
                order = self._update_order(intent.idempotency, status="failed", error=str(exc)[:300])
                _event(intent.strategy, "order_failed", "critical", str(exc)[:300])
                return {"status": "failed", "order": order, "evaluation": evaluation}

            kind = result.get("kind", "rejected")
            status = {
                "filled": "filled",
                "partially_filled": "partially_filled",
                "accepted": "submitted",
                "rejected": "rejected",
            }.get(kind, "unknown")
            filled = float(result.get("filled_qty") or 0.0)
            broker_id = result.get("broker_order_id")
            order = self._update_order(
                intent.idempotency,
                status=status,
                broker_order_id=broker_id,
                broker_status=kind,
                filled_qty=filled,
                avg_fill_price=result.get("avg_price"),
                error=(result.get("error") or "")[:300] or None,
                submitted_at=_iso_now(),
                response_json=result.get("raw"),
            )
            if filled:
                signed = filled if intent.side == "buy" else -filled
                _apply_fill(self.account_id, intent.symbol, signed, float(result.get("avg_price") or intent.price))
                for fill in result.get("fills") or []:
                    if float(fill.get("qty") or 0) > 0:
                        _record_fill(intent.idempotency, broker_id, fill)
            if status == "rejected":
                _event(intent.strategy, "order_rejected", "high", f"{intent.symbol}: {result.get('error')}")
            self._decision(intent, "ALLOW" if status in {"filled", "partially_filled", "submitted"} else "DENY", evaluation, order)
            return {"status": status, "order": order, "evaluation": evaluation}

    # ---------------------------------------------------------------- persistence

    def _load_order(self, idempotency: str) -> dict | None:
        with session() as conn:
            row = conn.execute("SELECT * FROM paper_orders WHERE idempotency=?", (idempotency,)).fetchone()
        return dict(row) if row else None

    def _store_order(self, intent: Intent, status: str, *, error: str | None = None, payload_json: dict | None = None) -> dict:
        payload = payload_json or self._payload(intent)
        now = _iso_now()
        with session() as conn:
            try:
                conn.execute(
                    "INSERT INTO paper_orders(idempotency, strategy, symbol, side, qty, order_type, limit_price, status, "
                    "request_json, response_json, created_at, updated_at, account_id, error) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        intent.idempotency,
                        intent.strategy,
                        intent.symbol,
                        intent.side,
                        intent.qty,
                        intent.order_type,
                        intent.limit_price,
                        status,
                        json.dumps(payload),
                        "{}",
                        now,
                        now,
                        self.account_id,
                        error,
                    ),
                )
            except Exception:
                row = conn.execute("SELECT * FROM paper_orders WHERE idempotency=?", (intent.idempotency,)).fetchone()
                if row:
                    return dict(row)
                raise
            row = conn.execute("SELECT * FROM paper_orders WHERE idempotency=?", (intent.idempotency,)).fetchone()
        return dict(row)

    def _update_order(self, idempotency: str, **fields: Any) -> dict:
        allowed = {"status", "broker_order_id", "broker_status", "filled_qty", "avg_fill_price", "error", "submitted_at", "response_json"}
        updates = {key: value for key, value in fields.items() if key in allowed}
        if fields.get("response_json") is not None:
            updates["response_json"] = json.dumps(fields["response_json"])
        assignments = ", ".join(f"{key}=?" for key in updates)
        with session() as conn:
            conn.execute(
                f"UPDATE paper_orders SET {assignments}, updated_at=? WHERE idempotency=?",
                (*updates.values(), _iso_now(), idempotency),
            )
            row = conn.execute("SELECT * FROM paper_orders WHERE idempotency=?", (idempotency,)).fetchone()
        return dict(row)

    def _violation_summary(self, evaluation: dict) -> str:
        return "; ".join(f"{row['rule']}: {row['detail']}" for row in evaluation["violations"])[:500]

    def _decision(self, intent: Intent, verdict: str, evaluation: dict, order: dict) -> None:
        with session() as conn:
            conn.execute(
                "INSERT INTO decisions(ts, actor, kind, summary, payload_json) VALUES (?,?,?,?,?)",
                (
                    _iso_now(),
                    "execution-engine",
                    "paper_order",
                    f"{verdict} {intent.side} {intent.qty:g} {intent.symbol} [{order.get('status')}]",
                    json.dumps({"intent": intent.__dict__, "evaluation": evaluation, "order_id": order.get("id")})[:60000],
                ),
            )

    # ---------------------------------------------------------------- reconcile / flatten / proposals

    def reconcile(self, now: datetime | None = None) -> dict:
        now = _ny_today(now)
        try:
            broker_positions = self.broker.positions()
            broker_ok = True
        except BrokerError as exc:
            broker_positions, broker_ok = {}, False
            error = str(exc)
        resolved: list[dict] = []
        for order in self._unresolved_orders():
            match = next(
                (
                    row
                    for row in self._broker_orders()
                    if (order.get("broker_order_id") and row.get("broker_order_id") == order["broker_order_id"])
                    or order["idempotency"] in str(row.get("text") or "")
                ),
                None,
            )
            if not match:
                continue
            status = "filled" if match.get("status") == "filled" else str(match.get("status"))
            prev_filled = float(order.get("filled_qty") or 0.0)
            new_filled = float(match.get("filled_qty") or 0.0) if status in {"filled", "partially_filled"} else prev_filled
            if new_filled > prev_filled:
                delta = new_filled - prev_filled
                price = float(match.get("avg_price") or 0.0)
                signed = delta if order["side"] == "buy" else -delta
                _apply_fill(self.account_id, order["symbol"], signed, price)
                _record_fill(order["idempotency"], match.get("broker_order_id"), {"qty": delta, "price": price, "ts": _iso_now()})
            self._update_order(
                order["idempotency"],
                status=status,
                broker_order_id=match.get("broker_order_id"),
                broker_status=str(match.get("status")),
                filled_qty=new_filled,
                avg_fill_price=match.get("avg_price"),
            )
            resolved.append({"idempotency": order["idempotency"], "status": status, "filled_qty": new_filled})
        ledger = _ledger_positions(self.account_id)
        mismatches: list[dict[str, Any]] = []
        if broker_ok:
            for symbol in sorted(set(broker_positions) | set(ledger)):
                broker_qty = float(broker_positions.get(symbol, {}).get("qty", 0.0))
                ledger_qty = float(ledger.get(symbol, {}).get("qty", 0.0))
                if abs(broker_qty - ledger_qty) > 1e-6:
                    mismatches.append({"symbol": symbol, "broker_qty": broker_qty, "ledger_qty": ledger_qty})
        if not broker_ok:
            status = "unavailable"
        elif mismatches:
            status = "mismatch"
        else:
            status = "match"
        detail = {
            "broker_positions": broker_positions,
            "ledger_positions": ledger,
            "mismatches": mismatches,
            "resolved_orders": resolved,
            "error": None if broker_ok else error,
        }
        with session() as conn:
            conn.execute(
                "INSERT INTO reconciliation_runs(ts, status, detail_json) VALUES (?,?,?)",
                (now.isoformat(), status, json.dumps(detail)),
            )
        _set_state("execution.last_recon", {"ts": now.isoformat(), "status": status})
        return {"status": status, **detail, "checked_at": now.isoformat()}

    def _unresolved_orders(self) -> list[dict]:
        with session() as conn:
            rows = conn.execute(
                "SELECT * FROM paper_orders WHERE status='unknown' OR broker_status='working' ORDER BY id"
            ).fetchall()
        return [dict(row) for row in rows]

    def _broker_orders(self) -> list[dict]:
        try:
            return self.broker.open_orders()
        except BrokerError:
            return []

    def flatten_eod(self, *, now: datetime | None = None, allow_delivery: bool | None = None) -> dict:
        """Closes existing exposure only. Quantity is capped at the open position so it cannot flip."""
        now = _ny_today(now)
        positions = self.broker.positions()
        day = now.date().isoformat()
        results: list[dict[str, Any]] = []
        for symbol, row in sorted(positions.items()):
            qty = float(row.get("qty") or 0.0)
            if abs(qty) < 1e-9:
                continue
            close_qty = math.floor(abs(qty) + 1e-9)
            if close_qty <= 0:
                results.append({"symbol": symbol, "status": "skipped", "reason": "fractional position; no flip allowed"})
                continue
            ts, close = latest_quote(symbol)
            price = close or float(row.get("avg_price") or 0.0)
            # Outside regular hours only limit orders exist, so a delayed flatten cannot pretend
            # to be a market order.
            order_type = "market" if market_calendar.session_for(now).phase == "open" else "limit"
            intent = Intent(
                strategy="execution",
                symbol=symbol,
                side="sell" if qty > 0 else "buy",
                qty=close_qty,
                price=price,
                idempotency=f"eod-{day}-{symbol}",
                order_type=order_type,
                limit_price=price if order_type == "limit" else None,
                note="end-of-day flatten",
            )
            outcome = self.submit(intent, now=now, allow_delivery=allow_delivery)
            remaining = self._reference_position(symbol)["qty"]
            flipped = (qty > 0 > remaining) or (qty < 0 < remaining)
            if flipped:
                _event("execution", "flatten_overshoot", "critical", f"{symbol} flattened past zero: {qty} -> {remaining}")
            results.append({"symbol": symbol, "close_qty": close_qty, "remaining": remaining, "flipped": flipped, "submit": outcome["status"]})
        return {"checked_at": now.isoformat(), "results": results}

    def proposals(self, capital: float = 100_000.0, now: datetime | None = None) -> dict:
        """Strategy A proposals for the current bar, using the same rules as the backtest.

        Every proposal comes from `strategy_noise_band.decide_bar`, fed with the account's actual ledger
        position, so entries, trailing-stop exits, same-bar reversals and the session-close flatten match
        the tested rules. Nothing is sized from a band location alone, and a stale bar produces no proposal.
        """
        now = _ny_today(now)
        preflight = self.preflight()
        if not preflight["passed"]:
            return {"status": "unavailable", "reason": "preflight failed; verify the paper account through the agent", "proposals": [], "preflight": preflight}
        calendar = market_calendar.session_for(now)
        ledger = _ledger_positions(self.account_id)
        params = strat.Params()
        per_symbol = capital / max(len(settings.universe), 1)
        proposals: list[dict] = []
        stale: list[str] = []
        warming: list[str] = []
        for symbol in settings.universe:
            bars = market_data.load_bars(symbol, "30m")
            if bars.empty:
                warming.append(symbol)
                continue
            frame = strat.build_features(bars, params)
            frame = frame[frame["sigma"].notna()]
            if frame.empty:
                warming.append(symbol)
                continue
            last = frame.iloc[-1]
            age = int(now.timestamp()) - int(last["ts"])
            if age > TIMEFRAME_LIMIT_SECONDS["30m"]:
                stale.append(symbol)
                continue
            position = float(ledger.get(symbol, {}).get("qty") or 0.0)
            qty_for_day = strat._size_for_day(params, per_symbol, float(last["session_open"]), float(last["session_vol"]) if pd.notna(last["session_vol"]) else None)
            actions = strat.decide_bar(
                close=float(last["close"]),
                band_upper=float(last["band_upper"]),
                band_lower=float(last["band_lower"]),
                vwap=float(last["vwap"]),
                is_last_bar=bool(last["is_last_bar"]),
                position=position,
                qty_for_day=qty_for_day,
                mode=params.mode,
                allow_same_bar_reversal=params.allow_same_bar_reversal,
            )
            regular = calendar.phase == "open" and now < calendar.entry_cutoff
            for action in actions:
                kind = action["action"]
                is_exit = kind.startswith("exit")
                if not is_exit and not regular:
                    continue  # entries are regular-session only, matching the execution gate
                qty = abs(position) if is_exit else float(action.get("qty") or 0.0)
                if qty <= 0:
                    continue
                proposals.append(
                    {
                        "strategy": strat.STRATEGY_KEY,
                        "symbol": symbol,
                        "action": kind,
                        "side": "buy" if kind in {"enter_long", "exit_short"} else "sell",
                        "qty": qty,
                        "price": round(float(last["close"]), 4),
                        "order_type": "market" if regular else "limit",
                        "limit_price": None if regular else round(float(last["close"]), 4),
                        "idempotency": f"A-{kind}-{symbol}-{int(last['ts'])}",
                        "reason": action["reason"],
                        "reference": {
                            "ts": int(last["ts"]),
                            "session": str(last["session"]),
                            "tod": last["tod"],
                            "close": round(float(last["close"]), 4),
                            "band_upper": round(float(last["band_upper"]), 4),
                            "band_lower": round(float(last["band_lower"]), 4),
                            "vwap": round(float(last["vwap"]), 4),
                            "position": position,
                            "qty_for_day": qty_for_day,
                            "bar_age_seconds": age,
                        },
                    }
                )
        if stale and not proposals:
            status = "stale"
            reason = f"no proposal: {', '.join(stale)} bar(s) older than {TIMEFRAME_LIMIT_SECONDS['30m'] // 60} minutes"
        elif proposals:
            status = "ok"
            reason = f"{len(proposals)} proposal(s) from the {calendar.phase} session"
        elif warming:
            status = "warming_up"
            reason = f"no completed sessions with bands yet for {', '.join(warming)}"
        else:
            status = "none"
            reason = f"no action from the Strategy A rules in the {calendar.phase} session"
        return {
            "status": status,
            "reason": reason,
            "as_of": now.isoformat(),
            "session": calendar.to_dict(),
            "capital": capital,
            "per_symbol_capital": per_symbol,
            "stale": stale,
            "warming_up": warming,
            "proposals": proposals,
        }


def get_engine() -> ExecutionEngine:
    return ExecutionEngine(McpTicketBroker(), allow_delivery=settings.delivery_enabled)


def scheduler_health(cadence_minutes: int = 30, now: datetime | None = None) -> dict:
    now = _ny_today(now)
    raw = _state("execution.last_tick")
    if not raw:
        return {"status": "never", "last_tick": None, "cadence_minutes": cadence_minutes}
    last = datetime.fromisoformat(raw)
    if last.tzinfo is None:
        last = last.replace(tzinfo=NY)
    age = (now - last.astimezone(NY)).total_seconds()
    limit = cadence_minutes * 60
    status = "ok" if age <= limit else "late"
    return {
        "status": status,
        "last_tick": last.astimezone(NY).isoformat(),
        "age_seconds": int(age),
        "cadence_minutes": cadence_minutes,
    }


def heartbeat(now: datetime | None = None) -> None:
    _set_state("execution.last_tick", _ny_today(now).isoformat())


def execution_status() -> dict:
    engine = get_engine()
    with session() as conn:
        orders = [dict(row) for row in conn.execute("SELECT * FROM paper_orders ORDER BY id DESC LIMIT 50")]
        fills = [dict(row) for row in conn.execute("SELECT * FROM execution_fills ORDER BY id DESC LIMIT 100")]
        recon = conn.execute("SELECT * FROM reconciliation_runs ORDER BY id DESC LIMIT 1").fetchone()
        ledger = [dict(row) for row in conn.execute("SELECT * FROM execution_positions WHERE account_id=?", (settings.account_id,))]
        denied = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM decisions WHERE kind='paper_order' ORDER BY id DESC LIMIT 15"
            )
        ]
    recon_row = dict(recon) if recon else None
    if recon_row:
        recon_row["detail"] = json.loads(recon_row.pop("detail_json") or "{}")
        recon_row.pop("id", None)
    return {
        "config": {
            "account_id": settings.account_id,
            "market_id": settings.market_id,
            "mode": settings.execution_mode,
            "adapter": settings.execution_adapter,
            "automation_enabled": settings.automation_enabled,
            "allow_order_submission": settings.allow_order_submission,
            "delivery_enabled": settings.delivery_enabled,
            "limits": EXECUTION_LIMITS,
        },
        "preflight": engine.preflight(),
        "scheduler": scheduler_health(),
        "orders": orders,
        "fills": fills,
        "positions": ledger,
        "reconciliation": recon_row,
        "recent_decisions": denied,
        "note": (
            "Delivery is disabled. The engine evaluates and records, but no ticket is dispatchable and no order is sent."
            if not settings.delivery_enabled
            else "Delivery is enabled for paper only; the agent still needs an explicit activation."
        ),
    }


def record_report(idempotency: str, report: dict) -> dict:
    """The execution agent reports the MCP result for a dispatch ticket.

    `filled_qty` is the cumulative fill for the ticket, so only the delta since the last accepted
    report moves the ledger. Repeats and out-of-order reports are no-ops, never extra shares.
    """
    engine = get_engine()
    with _LOCK:
        order = engine._load_order(idempotency)
        if not order:
            raise KeyError(idempotency)
        ticket_status = str(order.get("status") or "")
        if ticket_status not in REPORTABLE_STATUSES:
            raise ValueError(
                f"ticket status {ticket_status!r} is not reportable; only approved, dispatched tickets accept a broker report"
            )
        status = str(report.get("status") or "unknown").strip().lower()
        if status not in REPORT_STATUSES:
            raise ValueError(f"unsupported report status {status!r}")
        previous = float(order.get("filled_qty") or 0.0)
        reported = float(report.get("filled_qty") or 0.0)
        if not math.isfinite(reported) or reported < 0:
            raise ValueError("filled_qty must be a finite, non-negative number")
        order_qty = float(order.get("qty") or 0.0)
        if reported > order_qty + 1e-9:
            raise ValueError(f"reported filled_qty {reported:g} exceeds ticket qty {order_qty:g}")
        delta = reported - previous
        if delta > 1e-9:
            price = float(report.get("avg_price") or order.get("avg_fill_price") or order.get("limit_price") or 0.0)
            if price <= 0:
                raise ValueError("avg_price is required for a fill report")
            signed = delta if order["side"] == "buy" else -delta
            _apply_fill(str(order.get("account_id") or settings.account_id), order["symbol"], signed, price)
            _record_fill(idempotency, report.get("broker_order_id"), {"qty": delta, "price": price, "ts": _iso_now()})
        elif delta < -1e-9 and status in {"filled", "partially_filled"}:
            status = str(order.get("status") or status)  # a stale partial report must not downgrade a fill
        engine._update_order(
            idempotency,
            status=status,
            broker_order_id=report.get("broker_order_id") or order.get("broker_order_id"),
            broker_status=report.get("broker_status") or status,
            filled_qty=max(previous, reported),
            avg_fill_price=report.get("avg_price") or order.get("avg_fill_price"),
            error=report.get("error"),
            submitted_at=_iso_now(),
            response_json=report,
        )
        return engine._load_order(idempotency) or {}


def record_agent_state(*, account: dict, cash: dict | None = None, positions: dict | None = None, short_capacity: dict | None = None) -> dict:
    """Stores MCP-verified facts reported by the execution agent. No orders are placed."""
    _set_state("execution.account", account)
    if cash is not None:
        _set_state("execution.cash", cash)
    if positions is not None:
        _set_state("execution.broker_positions", positions)
    if short_capacity is not None:
        _set_state("execution.short_capacity", short_capacity)
    return {"stored": True, "account_id": account.get("account_id"), "ts": _iso_now()}
