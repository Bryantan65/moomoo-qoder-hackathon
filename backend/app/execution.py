from __future__ import annotations

import json
import math
import threading
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import pandas as pd

from . import ai_agents, daily_strategies, market_calendar, market_data, regime, risk, sleeves, strategy_noise_band as strat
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

# Ticket lifecycle (MCP dispatch):
#   awaiting_approval --approve--> approved_pending_dispatch --claim--> dispatching --report--> submitted |
#   partially_filled | filled | rejected | failed | unknown.
#   Unclaimed tickets past their TTL become `expired` (never sent). A claim whose lease runs out without a report
#   becomes `unknown`: the order may or may not exist, so only broker history can resolve it (`not_submitted` or a
#   matched broker status). Nothing is ever re-dispatched blindly; a later bar or flatten slot uses a new key.
OPEN_STATUSES = (
    "pending",
    "submitted",
    "partially_filled",
    "awaiting_approval",
    "approved_pending_dispatch",
    "dispatching",
    "unknown",
)
UNCLAIMED_STATUSES = ("awaiting_approval", "approved_pending_dispatch")
# Only tickets that passed the gate and were claimed by the agent (or legacy direct submits) accept a broker report.
REPORTABLE_STATUSES = {"pending", "dispatching", "unknown", "submitted", "partially_filled", "filled"}
REPORT_STATUSES = {"filled", "partially_filled", "submitted", "rejected", "failed", "unknown"}

# Operational timing for the ticket path. Overridable (tighten or loosen within reason) in
# config/trading.json -> execution.dispatch; risk limits are not configured here.
DISPATCH_DEFAULTS = {
    "ticket_ttl_seconds": 600,             # an unclaimed ticket older than this is expired, never sent
    "claim_lease_seconds": 240,            # the agent must report within this window after claiming
    "agent_state_max_age_seconds": 180,    # broker facts older than this cannot create or release tickets
    "history_grace_seconds": 60,           # order history must postdate a lapsed lease by this much
    "flatten_lead_minutes": 20,            # flatten window starts this long before the regular close
    "flatten_step_minutes": 5,             # one flatten attempt key per step inside the window
}


def _utc_iso(moment: datetime | None = None) -> str:
    """UTC ISO-8601 so stored deadlines compare correctly as strings."""
    return (moment or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()


LAST_FILL_REPORT_KEY = "execution.last_fill_report_at"


def dispatch_setting(key: str) -> float:
    configured = (settings.raw.get("execution") or {}).get("dispatch") or {}
    return float(configured.get(key, DISPATCH_DEFAULTS[key]))


def execution_limits() -> dict[str, float]:
    """Static limits with the configured starter budgets. Config can only tighten the budgets."""
    configured = (settings.raw.get("execution") or {}).get("limits") or {}
    limits = dict(EXECUTION_LIMITS)
    for key in ("symbol_budget", "gross_budget"):
        if key in configured:
            limits[key] = min(EXECUTION_LIMITS[key], float(configured[key]))
    return limits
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
    dispatch = "ticket"

    def state_age_seconds(self, now: datetime | None = None) -> float | None:
        """Age of the oldest broker fact the engine relies on (account, cash, positions).

        None (= unusable) when the snapshot predates a fill the agent reported afterwards: its positions are then
        out of date however recent it is. Acting on it once produced a second set of flatten tickets for positions
        that had already been covered (2026-11-17 15:45 ET). The agent's next state post clears this."""
        stamps = [_state_updated(key) for key in ("execution.account", "execution.cash", "execution.broker_positions")]
        if any(stamp is None for stamp in stamps):
            return None
        oldest = min(stamps)  # type: ignore[type-var]
        last_fill = _state(LAST_FILL_REPORT_KEY)
        if last_fill and datetime.fromisoformat(last_fill).astimezone(timezone.utc) > oldest:
            return None
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        return max(0.0, (current - oldest).total_seconds())

    def order_history_meta(self) -> dict | None:
        raw = _state("execution.broker_orders_meta")
        return json.loads(raw) if raw else None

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
        # Never called: with `dispatch = "ticket"` the engine stores tickets for the agent instead.
        raise BrokerUnavailable("MCP tickets are dispatched by the Qoder execution agent, not the backend process")


# --------------------------------------------------------------------------- state helpers


def _state(key: str) -> str | None:
    with session() as conn:
        row = conn.execute("SELECT value FROM system_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def _state_updated(key: str) -> datetime | None:
    with session() as conn:
        row = conn.execute("SELECT updated_at FROM system_state WHERE key=?", (key,)).fetchone()
    if not row or not row["updated_at"]:
        return None
    stamp = datetime.fromisoformat(row["updated_at"])
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


# moomoo reports a sim account's trading authorization as the markets it may trade (`trd_market_auth`), e.g.
# "US_STOCK"; the original mock used the literal "trade". Only the market the desk trades counts.
_MARKET_TRADE_AUTH = {100: "US_STOCK"}


def _has_trading_permission(permissions: Any, market_id: int) -> bool:
    if isinstance(permissions, (list, tuple, set)):
        tokens = {str(item).strip().upper() for item in permissions}
    else:
        tokens = {part.strip().upper() for part in str(permissions or "").replace("/", ",").replace(" ", ",").split(",") if part.strip()}
    required = _MARKET_TRADE_AUTH.get(market_id)
    return "TRADE" in tokens or (required is not None and required in tokens)


def _open_tickets(exclude: str | None = None) -> list[dict]:
    placeholders = ",".join("?" for _ in OPEN_STATUSES)
    with session() as conn:
        rows = conn.execute(
            f"SELECT * FROM paper_orders WHERE status IN ({placeholders}) ORDER BY id", OPEN_STATUSES
        ).fetchall()
    return [dict(row) for row in rows if row["idempotency"] != exclude]


def _pending_legs(exclude: str | None = None) -> dict[str, dict[str, float]]:
    """Unfilled remainder of every open ticket per symbol, split into buy and sell legs.

    `unknown` and `dispatching` count in full: until broker history says otherwise the order may exist.
    """
    legs: dict[str, dict[str, float]] = defaultdict(lambda: {"buy": 0.0, "sell": 0.0})
    for row in _open_tickets(exclude):
        remaining = max(0.0, float(row["qty"] or 0.0) - float(row.get("filled_qty") or 0.0))
        if remaining > 0:
            legs[row["symbol"]][row["side"]] += remaining
    return legs


def _worst_case_qty(position: float, legs: dict[str, float], signed_add: float = 0.0) -> float:
    """Largest absolute position reachable if any subset of the pending legs fills, plus this order."""
    longest = position + legs.get("buy", 0.0) + max(signed_add, 0.0)
    shortest = position - legs.get("sell", 0.0) + min(signed_add, 0.0)
    return max(abs(longest), abs(shortest))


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


def _open_keys(exclude: str | None = None) -> set[str]:
    placeholders = ",".join("?" for _ in OPEN_STATUSES)
    with session() as conn:
        rows = conn.execute(f"SELECT idempotency FROM paper_orders WHERE status IN ({placeholders})", OPEN_STATUSES).fetchall()
    return {row["idempotency"] for row in rows if row["idempotency"] != exclude}


def flatten_window(now: datetime) -> dict:
    """The pre-close window in which exposure is flattened and new entries are refused.

    Anchored on the calendar's regular close (16:00, or 13:00 on early closes), never a fixed clock time.
    """
    now = _ny_today(now)
    calendar = market_calendar.session_for(now)
    lead = timedelta(minutes=dispatch_setting("flatten_lead_minutes"))
    step = timedelta(minutes=dispatch_setting("flatten_step_minutes"))
    start = calendar.rth_close - lead
    active = calendar.trading_day and calendar.calendar_known and start <= now < calendar.rth_close
    slot = int((now - start) / step) if active else None
    return {
        "active": active,
        "start": start.isoformat(),
        "close": calendar.rth_close.isoformat(),
        "slot": slot,
        "early_close": calendar.early_close,
    }


BAR_CLOCK_TOLERANCE_SECONDS = 60


def completed_bars(symbol: str, now: datetime | None = None) -> pd.DataFrame:
    """30m bars whose close time has passed. moomoo emits a placeholder for the slot still in progress (stamped at
    its future close, partial volume); acting on it would trade a half-formed candle and make data age negative."""
    bars = market_data.load_bars(symbol, "30m")
    if bars.empty:
        return bars
    cutoff = int(_ny_today(now).timestamp()) + BAR_CLOCK_TOLERANCE_SECONDS
    return bars[bars["ts"] <= cutoff]


def latest_quote(symbol: str, now: datetime | None = None) -> tuple[int | None, float | None]:
    bars = completed_bars(symbol, now)
    if bars.empty:
        return None, None
    last = bars.iloc[-1]
    return int(last["ts"]), float(last["close"])


LIVE_QUOTE_PREFIX = "quote.live."


def store_live_quote(symbol: str, ts: int, price: float) -> None:
    """A last-trade price from the quote-only feed (the flatten watchdog fetches these in the close window)."""
    if ts > 0 and price > 0:
        _set_state(LIVE_QUOTE_PREFIX + symbol, json.dumps({"ts": int(ts), "price": float(price)}))


def reference_quote(symbol: str, now: datetime | None = None) -> tuple[int | None, float | None]:
    """Price and timestamp that orders are checked against: the newer of the latest completed 30m bar and a stored
    live quote. The freshness limit is unchanged; this only supplies fresher data when there is some. Without it,
    the 15:30 bar is older than 900s from 15:45 ET, so every flatten retry failed `data_freshness` (2026-11-19).
    A quote stamped in the future (clock skew beyond the bar tolerance) is ignored."""
    ts, close = latest_quote(symbol, now)
    raw = _state(LIVE_QUOTE_PREFIX + symbol)
    if raw:
        try:
            live = json.loads(raw)
            live_ts, live_price = int(live["ts"]), float(live["price"])
        except (ValueError, KeyError, TypeError):
            return ts, close
        limit = int(_ny_today(now).timestamp()) + BAR_CLOCK_TOLERANCE_SECONDS
        if live_price > 0 and live_ts <= limit and live_ts > (ts or 0):
            return live_ts, live_price
    return ts, close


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
        check(
            "trading_permission",
            _has_trading_permission(account.get("permissions"), self.market_id),
            f"permissions={account.get('permissions')} (market {self.market_id})",
        )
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

    def evaluate(
        self,
        intent: Intent,
        *,
        now: datetime | None = None,
        require_heartbeat: bool = False,
        exclude_idempotency: str | None = None,
    ) -> dict:
        """Deterministic pre-trade evaluation. `exclude_idempotency` re-checks an existing ticket against
        everything except itself (claim-time re-validation)."""
        now = _ny_today(now)
        checks: list[dict[str, Any]] = []
        preflight = self.preflight()
        checks.extend(preflight["checks"])
        limits = execution_limits()

        def check(rule: str, passed: bool, detail: str) -> None:
            checks.append({"rule": rule, "passed": bool(passed), "detail": detail})

        state_age = getattr(self.broker, "state_age_seconds", None)
        if callable(state_age):
            age_s = state_age(now)
            max_age = dispatch_setting("agent_state_max_age_seconds")
            check(
                "broker_state_fresh",
                age_s is not None and age_s <= max_age,
                f"agent-reported broker state age {'none' if age_s is None else f'{age_s:.0f}s'} (limit {max_age:.0f}s)",
            )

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

        ts, close = reference_quote(intent.symbol, now)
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
            open_idempotency_keys=_open_keys(exclude=exclude_idempotency),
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
                f"{intent.symbol} order {price:.4f} vs reference {close:.4f} ({deviation:.2%})",
            )
        else:
            check("stale_price", False, f"{intent.symbol}: no 30m bar to validate price against")

        # Budgets use the worst case over broker positions plus every unfilled open ticket, so queued or
        # in-flight orders cannot stack past the cap. Exposure-reducing orders are never blocked by a budget.
        legs = _pending_legs(exclude=exclude_idempotency)
        worst = _worst_case_qty(existing, legs.get(intent.symbol, {}), signed)
        weight = worst * price / equity if equity > 0 else float("inf")
        check(
            "execution_symbol_budget",
            reduces or weight < limits["symbol_budget"],
            f"{intent.symbol} worst-case weight incl. pending {weight:.2%} (budget <{limits['symbol_budget']:.0%})"
            + ("; exposure-reducing order exempt" if reduces else ""),
        )
        gross_mv = 0.0
        for symbol in sorted(set(positions) | set(legs) | {intent.symbol}):
            held = float(positions.get(symbol, {}).get("qty") or 0.0)
            add = signed if symbol == intent.symbol else 0.0
            sym_price = price if symbol == intent.symbol else (latest_quote(symbol, now)[1] or float(positions.get(symbol, {}).get("avg_price") or 0.0))
            gross_mv += _worst_case_qty(held, legs.get(symbol, {}), add) * sym_price
        gross = gross_mv / equity if equity > 0 else float("inf")
        check(
            "execution_gross_budget",
            reduces or gross <= limits["gross_budget"] + 1e-9,
            f"worst-case gross incl. pending {gross:.2%} (budget {limits['gross_budget']:.0%})"
            + ("; exposure-reducing order exempt" if reduces else ""),
        )
        same_symbol = [row["idempotency"] for row in _open_tickets(exclude=exclude_idempotency) if row["symbol"] == intent.symbol]
        check(
            "symbol_ticket_open",
            not same_symbol,
            f"{intent.symbol}: open ticket(s) {', '.join(same_symbol)} must resolve first" if same_symbol else "no other open ticket",
        )
        window = flatten_window(now)
        if entry and window["active"]:
            check(
                "flatten_window_entries",
                False,
                f"new exposure is blocked from {window['start'][11:16]} ET (flatten window before the {window['close'][11:16]} ET close)",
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
            # A buy-to-cover returns borrowed shares (the short's proceeds already sit in the account); requiring
            # free cash for it trapped a QQQ short overnight on 2026-11-19 after the overnight sleeves had used the
            # cash. Only a buy that adds exposure must be paid for.
            cost = intent.qty * price * (1 + EXECUTION_LIMITS["cash_buffer"]) + intent.qty * 0.0035
            available = _to_float(cash.get("cash"), 0.0) or 0.0
            covers = existing < -1e-9 and projected <= 1e-9          # shrinks a short without flipping to a long
            check(
                "buying_power",
                covers or cost <= available,
                f"buy cost {cost:.2f} vs cash {cash.get('cash')}" + ("; buy-to-cover exempt" if covers else ""),
            )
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

            if getattr(self.broker, "dispatch", None) == "ticket":
                # The backend never sends: it stores a ticket the MCP agent must claim, place once and report.
                status = "awaiting_approval" if settings.require_human_approval else "approved_pending_dispatch"
                expires = _ny_today(now) + timedelta(seconds=dispatch_setting("ticket_ttl_seconds"))
                order = self._store_order(intent, status, ticket_expires_at=_utc_iso(expires))
                self._decision(intent, "AWAITING-APPROVAL" if status == "awaiting_approval" else "APPROVED-TICKET", evaluation, order)
                return {"status": status, "order": order, "evaluation": evaluation}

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

    def _store_order(
        self,
        intent: Intent,
        status: str,
        *,
        error: str | None = None,
        payload_json: dict | None = None,
        ticket_expires_at: str | None = None,
    ) -> dict:
        payload = payload_json or self._payload(intent)
        now = _iso_now()
        with session() as conn:
            try:
                conn.execute(
                    "INSERT INTO paper_orders(idempotency, strategy, symbol, side, qty, order_type, limit_price, status, "
                    "request_json, response_json, created_at, updated_at, account_id, error, ticket_expires_at, "
                    "reference_price) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                        ticket_expires_at,
                        intent.price if intent.price and intent.price > 0 else None,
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
        allowed = {
            "status",
            "broker_order_id",
            "broker_status",
            "filled_qty",
            "avg_fill_price",
            "error",
            "submitted_at",
            "response_json",
            "ticket_expires_at",
            "claimed_by",
            "claimed_at",
            "lease_expires_at",
        }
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
        resolved.extend(self._resolve_absent_unknowns())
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
                "SELECT * FROM paper_orders WHERE status IN ('unknown','submitted','partially_filled') "
                "OR broker_status='working' ORDER BY id"
            ).fetchall()
        return [dict(row) for row in rows]

    def _resolve_absent_unknowns(self) -> list[dict]:
        """An `unknown` ticket with no matching broker order becomes `not_submitted`, but only when the agent's
        order history provably covers it: the history starts at or before the claim and was reported after the
        lapsed lease plus a grace period. Anything weaker leaves it `unknown` (still counted as exposure)."""
        meta_fn = getattr(self.broker, "order_history_meta", None)
        meta = meta_fn() if callable(meta_fn) else None
        if not meta or not meta.get("since") or not meta.get("reported_at"):
            return []
        since = datetime.fromisoformat(meta["since"]).astimezone(timezone.utc)
        reported = datetime.fromisoformat(meta["reported_at"]).astimezone(timezone.utc)
        grace = timedelta(seconds=dispatch_setting("history_grace_seconds"))
        texts = [str(row.get("text") or "") for row in self._broker_orders()]
        resolved: list[dict] = []
        with session() as conn:
            rows = conn.execute("SELECT * FROM paper_orders WHERE status='unknown' AND claimed_at IS NOT NULL").fetchall()
        for row in rows:
            order = dict(row)
            if any(order["idempotency"] in text for text in texts):
                continue
            claimed = datetime.fromisoformat(order["claimed_at"]).astimezone(timezone.utc)
            lease = datetime.fromisoformat(order["lease_expires_at"] or order["claimed_at"]).astimezone(timezone.utc)
            if since <= claimed and reported >= lease + grace and float(order.get("filled_qty") or 0.0) == 0.0:
                self._update_order(order["idempotency"], status="not_submitted", error="no broker order with this ticket id in complete order history")
                _event(order["strategy"], "ticket_not_submitted", "info", f"{order['symbol']} {order['idempotency']}: absent from broker history")
                resolved.append({"idempotency": order["idempotency"], "status": "not_submitted", "filled_qty": 0.0})
        return resolved

    def _broker_orders(self) -> list[dict]:
        try:
            return self.broker.open_orders()
        except BrokerError:
            return []

    def flatten_eod(self, *, now: datetime | None = None, allow_delivery: bool | None = None) -> dict:
        """Closes existing exposure only. Quantity is capped at the open position so it cannot flip."""
        now = _ny_today(now)
        day = now.date().isoformat()
        results: list[dict[str, Any]] = []
        state_age = getattr(self.broker, "state_age_seconds", None)
        if callable(state_age):
            age_s = state_age(now)
            if age_s is None or age_s > dispatch_setting("agent_state_max_age_seconds"):
                _event("execution", "flatten_stale_state", "critical", f"flatten deferred: broker state age {age_s}")
                return {"checked_at": now.isoformat(), "status": "stale_state", "results": results}
        withdrawn = self.withdraw_unclaimed_entries(reason="flatten window")
        window = flatten_window(now)
        attempt = f"s{window['slot']}" if window["slot"] is not None else "late"
        positions = self.broker.positions()
        open_symbols = {row["symbol"] for row in _open_tickets()}
        overnight = sleeves.overnight_symbols(now)
        for symbol, row in sorted(positions.items()):
            qty = float(row.get("qty") or 0.0)
            if abs(qty) < 1e-9:
                continue
            if qty > 0 and symbol in overnight:
                results.append({"symbol": symbol, "status": "held_overnight", "reason": "long position of an overnight sleeve"})
                continue
            if symbol in open_symbols:
                # An in-flight ticket (possibly an earlier flatten attempt) must resolve first; the next slot retries.
                results.append({"symbol": symbol, "status": "deferred", "reason": "open ticket in flight"})
                continue
            close_qty = math.floor(abs(qty) + 1e-9)
            if close_qty <= 0:
                results.append({"symbol": symbol, "status": "skipped", "reason": "fractional position; no flip allowed"})
                continue
            ts, close = reference_quote(symbol, now)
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
                idempotency=f"eod-{day}-{symbol}-{attempt}",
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
        return {"checked_at": now.isoformat(), "status": "ok", "window": window, "withdrawn": withdrawn, "results": results}

    def withdraw_unclaimed_entries(self, reason: str) -> list[str]:
        """Withdraw queued tickets that would add exposure. Exits stay queued. Conditional update: a ticket
        claimed in the meantime is left to its agent."""
        withdrawn: list[str] = []
        positions = {}
        try:
            positions = self.broker.positions()
        except BrokerError:
            pass
        placeholders = ",".join("?" for _ in UNCLAIMED_STATUSES)
        with session() as conn:
            rows = conn.execute(f"SELECT * FROM paper_orders WHERE status IN ({placeholders})", UNCLAIMED_STATUSES).fetchall()
            for row in rows:
                held = float(positions.get(row["symbol"], {}).get("qty") or 0.0)
                signed = float(row["qty"]) if row["side"] == "buy" else -float(row["qty"])
                if abs(held + signed) > abs(held) + 1e-9:
                    cursor = conn.execute(
                        f"UPDATE paper_orders SET status='withdrawn', error=?, updated_at=? WHERE idempotency=? AND status IN ({placeholders})",
                        (f"withdrawn: {reason}", _iso_now(), row["idempotency"], *UNCLAIMED_STATUSES),
                    )
                    if cursor.rowcount:
                        withdrawn.append(row["idempotency"])
        return withdrawn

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
        params = strat.live_params()
        symbols = strat.live_symbols()
        per_symbol = capital / max(len(symbols), 1)
        proposals: list[dict] = []
        stale: list[str] = []
        warming: list[str] = []
        trend: dict[str, dict] = {}
        for symbol in symbols:
            bars = completed_bars(symbol, now)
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
            trend[symbol] = {
                "adx_prev": None if pd.isna(last["adx_prev"]) else round(float(last["adx_prev"]), 2),
                "entries_allowed": strat.entries_allowed(last["adx_prev"], params),
            }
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
                allow_entries=strat.entries_allowed(last["adx_prev"], params),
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
                            "adx_prev": None if pd.isna(last["adx_prev"]) else round(float(last["adx_prev"]), 2),
                            "trend_filter_adx": params.trend_filter_adx,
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
            blocked = [sym for sym, info in trend.items() if not info["entries_allowed"]]
            if blocked:
                reason += f"; trend filter: no new entries in {', '.join(blocked)} (ADX <= {params.trend_filter_adx})"
        return {
            "status": status,
            "reason": reason,
            "as_of": now.isoformat(),
            "session": calendar.to_dict(),
            "capital": capital,
            "per_symbol_capital": per_symbol,
            "stale": stale,
            "warming_up": warming,
            "trend_filter": {"threshold": params.trend_filter_adx, "symbols": trend},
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


def execution_costs(limit: int = 200) -> dict:
    """Live execution cost per filled ticket: fill vs the price the strategy decided on, in basis points.
    Positive = worse than the backtest assumption (paid up on buys, sold lower on sells)."""
    with session() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT idempotency, strategy, symbol, side, filled_qty, avg_fill_price, reference_price, updated_at "
            "FROM paper_orders WHERE status IN ('filled','partially_filled') AND reference_price > 0 "
            "AND avg_fill_price > 0 ORDER BY id DESC LIMIT ?", (limit,))]
    for row in rows:
        sign = 1.0 if row["side"] == "buy" else -1.0
        row["cost_bp"] = round(sign * (row["avg_fill_price"] - row["reference_price"]) / row["reference_price"] * 1e4, 2)
    by_strategy: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        by_strategy[row["strategy"]].append(row["cost_bp"])
    summary = {k: {"n": len(v), "mean_bp": round(sum(v) / len(v), 2)} for k, v in by_strategy.items()}
    every = [row["cost_bp"] for row in rows]
    return {
        "n": len(every),
        "mean_bp": round(sum(every) / len(every), 2) if every else None,
        "by_strategy": summary,
        "backtest_assumption_bp": 2.0,
        "fills": rows,
    }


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
        "costs": {k: v for k, v in execution_costs().items() if k != "fills"},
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
            _set_state(LAST_FILL_REPORT_KEY, _utc_iso())  # broker snapshots taken before this fill are now stale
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


def record_agent_state(
    *,
    account: dict,
    cash: dict | None = None,
    positions: dict | None = None,
    short_capacity: dict | None = None,
    orders: list[dict] | None = None,
    orders_since: str | None = None,
) -> dict:
    """Stores MCP-verified facts reported by the execution agent. No orders are placed.

    `orders` is today's broker order history (each with the ticket text the agent sent); `orders_since` is the
    earliest time that history is complete from. Together they let an `unknown` ticket be resolved.
    """
    _set_state("execution.account", account)
    if cash is not None:
        _set_state("execution.cash", cash)
    if positions is not None:
        _set_state("execution.broker_positions", positions)
    if short_capacity is not None:
        _set_state("execution.short_capacity", short_capacity)
    if orders is not None:
        _set_state("execution.broker_orders", orders)
        _set_state(
            "execution.broker_orders_meta",
            {"reported_at": _utc_iso(), "since": _utc_iso(datetime.fromisoformat(orders_since)) if orders_since else None, "count": len(orders)},
        )
    return {"stored": True, "account_id": account.get("account_id"), "ts": _iso_now()}


# --------------------------------------------------------------------------- ticket dispatch


class StaleBrokerState(RuntimeError):
    pass


def _require_fresh_state(engine: ExecutionEngine, now: datetime) -> None:
    state_age = getattr(engine.broker, "state_age_seconds", None)
    if not callable(state_age):
        return
    age = state_age(now)
    limit = dispatch_setting("agent_state_max_age_seconds")
    if age is None or age > limit:
        raise StaleBrokerState(
            f"agent-reported broker state is {'missing' if age is None else f'{age:.0f}s old'} (limit {limit:.0f}s); "
            "post /api/execution/agent-state first"
        )


def expire_tickets(now: datetime | None = None) -> dict:
    """Unclaimed tickets past their TTL expire (never sent). Claimed tickets whose lease lapsed without a report
    become `unknown`: the order may exist, so they keep counting as exposure until broker history resolves them."""
    current = _utc_iso(_ny_today(now))
    placeholders = ",".join("?" for _ in UNCLAIMED_STATUSES)
    with session() as conn:
        expired = conn.execute(
            f"UPDATE paper_orders SET status='expired', error='ticket TTL elapsed before a claim', updated_at=? "
            f"WHERE status IN ({placeholders}) AND ticket_expires_at IS NOT NULL AND ticket_expires_at < ? RETURNING idempotency",
            (_iso_now(), *UNCLAIMED_STATUSES, current),
        ).fetchall()
        lapsed = conn.execute(
            "UPDATE paper_orders SET status='unknown', error='claim lease lapsed without a report; resolve from broker history', "
            "updated_at=? WHERE status='dispatching' AND lease_expires_at < ? RETURNING idempotency, symbol, strategy",
            (_iso_now(), current),
        ).fetchall()
    for row in lapsed:
        _event(row["strategy"], "ticket_lease_lapsed", "critical", f"{row['symbol']} {row['idempotency']}: agent did not report")
    return {"expired": [row["idempotency"] for row in expired], "lapsed": [row["idempotency"] for row in lapsed]}


def approve_ticket(idempotency: str, now: datetime | None = None) -> dict:
    """Owner approval (control token): awaiting_approval -> approved_pending_dispatch with a fresh TTL."""
    expires = _utc_iso(_ny_today(now) + timedelta(seconds=dispatch_setting("ticket_ttl_seconds")))
    with session() as conn:
        cursor = conn.execute(
            "UPDATE paper_orders SET status='approved_pending_dispatch', ticket_expires_at=?, updated_at=? "
            "WHERE idempotency=? AND status='awaiting_approval'",
            (expires, _iso_now(), idempotency),
        )
        row = conn.execute("SELECT * FROM paper_orders WHERE idempotency=?", (idempotency,)).fetchone()
    if not row:
        raise KeyError(idempotency)
    if not cursor.rowcount:
        raise ValueError(f"ticket is {row['status']}; only awaiting_approval tickets can be approved")
    return dict(row)


def _intent_from_row(row: dict, now: datetime | None = None) -> Intent:
    return Intent(
        strategy=row["strategy"],
        symbol=row["symbol"],
        side=row["side"],
        qty=float(row["qty"]),
        price=float(row["limit_price"] or json.loads(row["request_json"] or "{}").get("price") or 0.0) or _row_reference_price(row, now),
        idempotency=row["idempotency"],
        order_type=row["order_type"],
        limit_price=row["limit_price"],
    )


def _row_reference_price(row: dict, now: datetime | None = None) -> float:
    _, close = latest_quote(row["symbol"], now)
    return float(close or 0.0)


def claim_tickets(agent_id: str, *, limit: int = 10, now: datetime | None = None, engine: ExecutionEngine | None = None) -> dict:
    """Atomically hand approved tickets to one agent run.

    Each ticket is re-evaluated against current facts (kill switch, flatten window, budgets incl. other pending
    tickets, fresh broker state) and withdrawn if it no longer passes. Exposure-reducing tickets go first. The
    status change is a conditional UPDATE, so two overlapping agent runs can never claim the same ticket.
    """
    engine = engine or get_engine()
    now = _ny_today(now)
    _require_fresh_state(engine, now)
    expire_tickets(now)
    with session() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM paper_orders WHERE status='approved_pending_dispatch' ORDER BY id").fetchall()]
    positions = engine.broker.positions()

    def reduces(row: dict) -> bool:
        held = float(positions.get(row["symbol"], {}).get("qty") or 0.0)
        signed = float(row["qty"]) if row["side"] == "buy" else -float(row["qty"])
        return abs(held + signed) < abs(held) - 1e-9

    rows.sort(key=lambda r: (not reduces(r), r["id"]))
    claimed: list[dict] = []
    withdrawn: list[dict] = []
    lease = _utc_iso(now + timedelta(seconds=dispatch_setting("claim_lease_seconds")))
    for row in rows:
        if len(claimed) >= limit:
            break
        intent = _intent_from_row(row, now)
        evaluation = engine.evaluate(intent, now=now, exclude_idempotency=row["idempotency"])
        with session() as conn:
            if not evaluation["allowed"]:
                summary = engine._violation_summary(evaluation)
                cursor = conn.execute(
                    "UPDATE paper_orders SET status='withdrawn', error=?, updated_at=? WHERE idempotency=? AND status='approved_pending_dispatch'",
                    (f"withdrawn at claim: {summary}"[:500], _iso_now(), row["idempotency"]),
                )
                if cursor.rowcount:
                    withdrawn.append({"idempotency": row["idempotency"], "reason": summary})
                continue
            cursor = conn.execute(
                "UPDATE paper_orders SET status='dispatching', claimed_by=?, claimed_at=?, lease_expires_at=?, updated_at=? "
                "WHERE idempotency=? AND status='approved_pending_dispatch'",
                (agent_id[:64], _utc_iso(now), lease, _iso_now(), row["idempotency"]),
            )
            if not cursor.rowcount:
                continue  # another run claimed or expired it first
            fresh = dict(conn.execute("SELECT * FROM paper_orders WHERE idempotency=?", (row["idempotency"],)).fetchone())
        claimed.append(
            {
                "idempotency": fresh["idempotency"],
                "symbol": fresh["symbol"],
                "side": fresh["side"],
                "qty": fresh["qty"],
                "order_type": fresh["order_type"],
                "limit_price": fresh["limit_price"],
                "lease_expires_at": fresh["lease_expires_at"],
                "sim_order": json.loads(fresh["request_json"]),
            }
        )
    return {"claimed": claimed, "withdrawn": withdrawn, "agent_id": agent_id, "claimed_at": _utc_iso(now)}


def carryover_exits(engine: ExecutionEngine, now: datetime | None = None) -> dict:
    """Positions left open past a close they should have been flat at (a blocked flatten, a missed run).

    A position is a carryover when it was not allowed overnight (any short; a long outside the overnight sleeves
    and owner picks, judged without today's flatten-day override) and nothing on that symbol has filled since
    today's NY midnight, so it cannot be one of today's intraday trades. During the regular session it gets a
    market exit capped at the open quantity (never flips), one key per completed bar so a failed exit retries on
    the next cycle. It goes through the same `submit` checks as every other ticket.
    """
    now = _ny_today(now)
    if market_calendar.session_for(now).phase != "open" or flatten_window(now)["active"]:
        return {"status": "inactive", "proposals": []}
    allowed_long = sleeves.overnight_symbols() | set(sleeves.owner_picks())
    with session() as conn:
        traded_today = {row["symbol"] for row in conn.execute(
            "SELECT DISTINCT symbol FROM paper_orders WHERE status IN ('filled','partially_filled') AND updated_at >= ?",
            (_day_start_utc(now),)).fetchall()}
    proposals: list[dict] = []
    for symbol, row in sorted(engine.broker.positions().items()):
        qty = float(row.get("qty") or 0.0)
        if abs(qty) < 1e-9 or (qty > 0 and symbol in allowed_long) or symbol in traded_today:
            continue
        close_qty = math.floor(abs(qty) + 1e-9)
        ts, close = latest_quote(symbol, now)
        if close_qty <= 0 or ts is None:
            continue
        proposals.append({
            "strategy": "execution", "symbol": symbol, "action": "exit_carryover",
            "side": "sell" if qty > 0 else "buy", "qty": close_qty, "price": close,
            "order_type": "market", "limit_price": None,
            "idempotency": f"carry-{now.date().isoformat()}-{symbol}-{ts}",
            "reason": f"carried over from a prior session ({qty:g} held, not allowed overnight)",
        })
    return {"status": "ok", "proposals": proposals}


def run_cycle(now: datetime | None = None, engine: ExecutionEngine | None = None) -> dict:
    """One execution cycle, triggered by the agent right after it posts fresh broker state.

    Housekeeping (expiry, lapsed leases, reconciliation) always runs. Inside the flatten window it creates exit
    tickets only; otherwise it turns the current Strategy A proposals into tickets through the same `submit`
    path (which re-runs every deterministic check). Never sends an order itself.
    """
    engine = engine or get_engine()
    now = _ny_today(now)
    _require_fresh_state(engine, now)
    heartbeat(now)
    housekeeping = expire_tickets(now)
    recon = engine.reconcile(now)
    window = flatten_window(now)
    created: list[dict] = []
    if window["active"]:
        flatten = engine.flatten_eod(now=now)
        mode = "flatten"
        detail: Any = flatten
    else:
        proposals = engine.proposals(capital=_proposal_capital(engine, now), now=now)
        daily = daily_sleeve_proposals(engine, now)
        sip = sip_proposals(engine, now)
        owner = owner_proposals(engine, now)
        carry = carryover_exits(engine, now)
        mode = "proposals"
        detail = {key: proposals.get(key) for key in ("status", "reason")}
        detail["sleeves"] = {"status": daily.get("status"), "count": len(daily.get("proposals", []))}
        detail["sip"] = {"status": sip.get("status"), "count": len(sip.get("proposals", [])), "notes": sip.get("notes", {})}
        detail["owner"] = {"status": owner.get("status"), "count": len(owner.get("proposals", [])), "notes": owner.get("notes", {})}
        detail["carryover"] = {"status": carry.get("status"), "count": len(carry.get("proposals", []))}
        # Carryover exits go first so a strategy's same-symbol ticket waits behind them (one open ticket per symbol).
        for proposal in (carry.get("proposals", []) + proposals.get("proposals", []) + daily.get("proposals", [])
                         + sip.get("proposals", []) + owner.get("proposals", [])):
            intent = Intent(
                strategy=proposal["strategy"],
                symbol=proposal["symbol"],
                side=proposal["side"],
                qty=float(proposal["qty"]),
                price=float(proposal["price"]),
                idempotency=proposal["idempotency"],
                order_type=proposal["order_type"],
                limit_price=proposal.get("limit_price"),
                note=proposal.get("reason", ""),
            )
            outcome = engine.submit(intent, now=now)
            created.append({"idempotency": intent.idempotency, "status": outcome["status"]})
    return {
        "mode": mode,
        "as_of": now.isoformat(),
        "housekeeping": housekeeping,
        "reconciliation": recon["status"],
        "tickets": created,
        "detail": detail,
        "delivery_enabled": settings.delivery_enabled,
    }


PROPOSAL_BUDGET_FILL = 0.95  # size to 95% of the per-symbol budget so price drift stays under the strict cap


def _proposal_capital(engine: ExecutionEngine, now: datetime | None = None) -> float:
    """Capital handed to Strategy A so that each symbol's allocation equals its execution budget.

    `proposals()` splits capital equally across the universe, so capital = basis x min(budget x N, gross) x fill.
    The basis is the session's start-of-day equity (fixed before the session's first decision, i.e. prior-day
    equity; AGENTS.md rule 15), not intraday equity.
    """
    now = _ny_today(now)
    cash = engine.broker.cash()
    equity = _to_float(cash.get("total_asset"), 0.0) or 0.0
    if equity <= 0:
        return 0.0
    basis, _ = _day_equity(equity, now)
    limits = execution_limits()
    # Never hand out more than the gross budget, however many symbols the universe has.
    allocation = min(limits["symbol_budget"] * len(strat.live_symbols()), limits["gross_budget"])
    weight = sleeves.a_weight()
    if weight is not None:
        allocation = min(allocation, weight * limits["gross_budget"])
    return basis * allocation * PROPOSAL_BUDGET_FILL


def _start_equity(engine: ExecutionEngine, now: datetime) -> float:
    equity = _to_float(engine.broker.cash().get("total_asset"), 0.0) or 0.0
    if equity <= 0:
        return 0.0
    basis, _ = _day_equity(equity, now)
    return basis


decision_bar_ts = sleeves.decision_bar_ts


def daily_closes(symbol: str, now: datetime) -> pd.Series | None:
    """Completed prior-session daily closes plus today's decision-bar close. None unless that bar is the newest
    completed 30m bar (the decision happens once, right after it closes). Never reads an in-progress daily bar."""
    label = decision_bar_ts(now)
    if label is None:
        return None
    bars = completed_bars(symbol, now)
    if bars.empty or int(bars["ts"].iloc[-1]) != label:
        return None
    if int(now.timestamp()) - label > TIMEFRAME_LIMIT_SECONDS["30m"]:
        return None
    calendar = market_calendar.session_for(now)
    daily = market_data.load_bars(symbol, "1d")
    if daily.empty:
        return None
    prior = daily[daily["ts"] < int(calendar.rth_open.timestamp())]
    return pd.concat([prior["close"].astype(float), pd.Series([float(bars["close"].iloc[-1])])], ignore_index=True)


SIP_RVOL_SESSIONS = 20
SIP_MIN_HISTORY = 10


def first_bar_stats(symbol: str, now: datetime) -> tuple[dict | None, str]:
    """Today's first regular-session 30m bar and its relative volume vs the median first bar of the prior 20
    sessions (completed bars only, prior sessions only for the baseline)."""
    label = sleeves.first_bar_ts(now)
    bars = completed_bars(symbol, now)
    if label is None or bars.empty:
        return None, "no bars"
    today = bars[bars["ts"] == label]
    if today.empty:
        return None, "first bar missing"
    first = today.iloc[0]
    tod = pd.to_datetime(bars["ts"], unit="s", utc=True).dt.tz_convert(NY).dt.strftime("%H:%M")
    prior = bars[(tod == "10:00") & (bars["ts"] < label)].tail(SIP_RVOL_SESSIONS)
    if len(prior) < SIP_MIN_HISTORY:
        return None, f"only {len(prior)} prior first bars"
    median = float(prior["volume"].median())
    if median <= 0:
        return None, "zero baseline volume"
    return {
        "open": float(first["open"]), "high": float(first["high"]), "low": float(first["low"]),
        "close": float(first["close"]), "volume": float(first["volume"]), "rvol": float(first["volume"]) / median,
        "newest_ts": int(bars["ts"].iloc[-1]), "newest_close": float(bars["close"].iloc[-1]), "label": label,
    }, ""


def _sip_bought_today(key: str, now: datetime) -> set[str]:
    start = _day_start_utc(now)
    with session() as conn:
        rows = conn.execute(
            "SELECT DISTINCT symbol FROM paper_orders WHERE strategy=? AND side='buy' "
            "AND status IN ('filled','partially_filled') AND created_at >= ?", (key, start)).fetchall()
    return {row["symbol"] for row in rows}


def sip_proposals(engine: ExecutionEngine, now: datetime | None = None) -> dict:
    """Stocks-in-Play sleeve (owner decision 2026-11-18): the scout nominates, the VPS confirms.

    Entry (first-bar decision only): nominated today, long bias, not owned by another sleeve, flat, first 30m bar
    closed up with relative volume >= min_rvol. Stop: a completed bar closing at or below the first bar's low exits
    the whole position. Flat by the close through the normal flatten (SIP is intraday). Long-only.
    """
    now = _ny_today(now)
    cfg = sleeves.sip_config()
    if cfg is None:
        return {"status": "disabled", "proposals": []}
    calendar = market_calendar.session_for(now)
    if calendar.phase != "open" or now >= calendar.entry_cutoff:
        return {"status": "closed", "proposals": []}
    day = now.date().isoformat()
    ledger = _ledger_positions(engine.account_id)
    open_symbols = {row["symbol"] for row in _open_tickets()}
    proposals: list[dict] = []
    notes: dict[str, str] = {}

    for symbol in sorted(_sip_bought_today(cfg["key"], now)):
        qty = float(ledger.get(symbol, {}).get("qty") or 0.0)
        if qty <= 0 or symbol in open_symbols:
            continue
        info, why = first_bar_stats(symbol, now)
        if info is None:
            notes[symbol] = f"stop check skipped: {why}"
            continue
        if info["newest_ts"] > info["label"] and info["newest_close"] <= info["low"]:
            proposals.append({
                "strategy": cfg["key"], "symbol": symbol, "action": "exit_long", "side": "sell",
                "qty": float(math.floor(qty + 1e-9)), "price": round(info["newest_close"], 4), "order_type": "market",
                "limit_price": None, "idempotency": f"{cfg['key']}-stop-{symbol}-{day}",
                "reason": f"closed {info['newest_close']:.2f} <= first-bar low {info['low']:.2f}",
                "reference": {"stop": info["low"], "close": info["newest_close"]},
            })

    nominations = ai_agents.sip_nominations(
        now, max_names=cfg["max_names"], min_confidence=cfg["min_confidence"], judgements=cfg["judgements"],
        exclude=sleeves.static_symbols())
    if nominations:
        basis = _start_equity(engine, now)
        slot = basis * execution_limits()["gross_budget"] * cfg["weight"] * PROPOSAL_BUDGET_FILL / max(cfg["max_names"], 1)
    for pick in nominations:
        symbol = pick["ticker"]
        if abs(float(ledger.get(symbol, {}).get("qty") or 0.0)) > 1e-9 or symbol in open_symbols:
            notes[symbol] = "already held or ticket in flight"
            continue
        info, why = first_bar_stats(symbol, now)
        if info is None:
            notes[symbol] = why
            continue
        if info["newest_ts"] != info["label"] or int(now.timestamp()) - info["label"] > TIMEFRAME_LIMIT_SECONDS["30m"]:
            notes[symbol] = "not the first-bar decision"
            continue
        if info["close"] <= info["open"]:
            notes[symbol] = "first bar did not close up"
            continue
        if info["rvol"] < cfg["min_rvol"]:
            notes[symbol] = f"relative volume {info['rvol']:.2f} < {cfg['min_rvol']}"
            continue
        qty = float(math.floor(slot / info["close"]))
        if qty <= 0:
            notes[symbol] = "size rounds to zero"
            continue
        proposals.append({
            "strategy": cfg["key"], "symbol": symbol, "action": "enter_long", "side": "buy", "qty": qty,
            "price": round(info["close"], 4), "order_type": "market", "limit_price": None,
            "idempotency": f"{cfg['key']}-enter-{symbol}-{day}",
            "reason": f"scout {pick['judgement']} ({pick['confidence']:.2f}); first bar up, RVOL {info['rvol']:.2f}",
            "reference": {"rvol": round(info["rvol"], 2), "stop": info["low"], "scout_run": pick["run_id"],
                          "catalyst": (pick.get("catalyst") or "")[:200]},
        })
    return {"status": "ok", "as_of": now.isoformat(), "nominations": nominations, "proposals": proposals, "notes": notes}


TOPUP_THRESHOLD = 0.75  # a held name is topped up only when worth less than 75% of its target (saves fees)


def overnight_sizing() -> dict:
    """Owner sizing for DIP/TREND (`overnight_sizing` in config). Absent or invalid -> legacy 1/N slots.

    max_position:     cap per name as a fraction of start-of-day equity (equal split of the sleeve budget across the
                      names it will hold after today's decisions, capped here).
    size_down_equity: when start-of-day equity is below this, fall back to the legacy 1/N slots (drawdown response).
    """
    from . import advisor  # owner-approved overrides apply from their effective session

    raw = advisor.overlay(settings.raw).get("overnight_sizing") or {}
    try:
        cap = float(raw.get("max_position"))
    except (TypeError, ValueError):
        return {"mode": "slots"}
    if not 0.0 < cap <= execution_limits()["symbol_budget"]:
        return {"mode": "slots", "problem": f"max_position {cap} outside (0, symbol_budget]"}
    try:
        floor = float(raw.get("size_down_equity") or 0.0)
    except (TypeError, ValueError):
        floor = 0.0
    return {"mode": "equal_split", "max_position": cap, "size_down_equity": floor}


def owner_proposals(engine: ExecutionEngine, now: datetime | None = None) -> dict:
    """Owner discretionary picks (owner decision 2026-11-19, ANT IPO): one entry per pick, limit order capped at
    max_price for at most `notional` dollars, only from a completed 30m bar of today; exit when a completed 30m bar
    closes below stop_close_below, or at market from `sell_from` when the owner orders an exit. Held overnight inside the pick's window; the close flatten sells it on a flatten
    day or after `until`. Every ticket goes through the same deterministic checks as the strategies."""
    now = _ny_today(now)
    picks = sleeves.owner_picks(now)
    if not picks:
        return {"status": "none", "proposals": []}
    calendar = market_calendar.session_for(now)
    if calendar.phase != "open" or now >= calendar.entry_cutoff:
        return {"status": "closed", "proposals": []}
    ledger = _ledger_positions(engine.account_id)
    open_symbols = {row["symbol"] for row in _open_tickets()}
    day = now.date().isoformat()
    proposals: list[dict] = []
    notes: dict[str, str] = {}
    for symbol, pick in sorted(picks.items()):
        held = float(ledger.get(symbol, {}).get("qty") or 0.0)
        if symbol in open_symbols:
            notes[symbol] = "ticket in flight"
            continue
        ts, close = _latest_traded_bar(symbol, now)
        if ts is None or close is None:
            notes[symbol] = "no completed 30m bar with volume yet (not trading or not fetched)"
            continue
        age = int(now.timestamp()) - ts
        if age > TIMEFRAME_LIMIT_SECONDS["30m"]:
            notes[symbol] = f"latest bar is {age}s old"
            continue
        if held > 0:
            if pick.get("sell_from") and day >= pick["sell_from"]:
                # Owner exit order: sell at market from the first completed bar of sell_from; one key per bar so
                # a failed exit retries on the next cycle.
                proposals.append({
                    "strategy": sleeves.OWNER_KEY, "symbol": symbol, "action": "exit_long", "side": "sell",
                    "qty": float(math.floor(held + 1e-9)), "price": round(close, 4), "order_type": "market",
                    "limit_price": None, "idempotency": f"{sleeves.OWNER_KEY}-sell-{symbol}-{ts}",
                    "reason": f"owner exit order: sell from {pick['sell_from']}",
                    "reference": {"sell_from": pick["sell_from"], "close": close},
                })
            elif close < pick["stop_close_below"]:
                proposals.append({
                    "strategy": sleeves.OWNER_KEY, "symbol": symbol, "action": "exit_long", "side": "sell",
                    "qty": float(math.floor(held + 1e-9)), "price": round(close, 4), "order_type": "market",
                    "limit_price": None, "idempotency": f"{sleeves.OWNER_KEY}-stop-{symbol}-{day}",
                    "reason": f"30m close {close:.2f} < owner stop {pick['stop_close_below']:.2f}",
                    "reference": {"stop": pick["stop_close_below"], "close": close},
                })
            continue
        if pick.get("sell_from") and day >= pick["sell_from"]:
            notes[symbol] = f"owner exit order from {pick['sell_from']}: no entries"
            continue
        if flatten_day_or_after(pick, now):
            notes[symbol] = "no entries on a flatten day"
            continue
        if _owner_entered(symbol):
            notes[symbol] = "already entered once (one shot; no re-entry after an exit)"
            continue
        if close > pick["max_price"]:
            notes[symbol] = f"last close {close:.2f} above max price {pick['max_price']:.2f}; not chasing"
            continue
        if close < pick["stop_close_below"]:
            notes[symbol] = f"last close {close:.2f} already below the stop {pick['stop_close_below']:.2f}"
            continue
        # 0.5% above the last completed close: room to fill, inside the 1% stale-price check (never relaxed).
        limit = round(min(pick["max_price"], close * 1.005), 2)
        qty = float(math.floor(pick["notional"] / limit))
        if qty <= 0:
            notes[symbol] = "size rounds to zero"
            continue
        proposals.append({
            "strategy": sleeves.OWNER_KEY, "symbol": symbol, "action": "enter_long", "side": "buy", "qty": qty,
            "price": round(close, 4), "order_type": "limit", "limit_price": limit,
            "idempotency": f"{sleeves.OWNER_KEY}-enter-{symbol}-{ts}",
            "reason": f"owner pick: limit {limit:.2f} (cap {pick['max_price']:.2f}), stop on close < {pick['stop_close_below']:.2f}",
            "reference": {"bar_ts": ts, "close": close, **pick},
        })
    return {"status": "ok", "as_of": now.isoformat(), "proposals": proposals, "notes": notes}


def flatten_day_or_after(pick: dict, now: datetime) -> bool:
    return sleeves.flatten_day(now) or now.date().isoformat() >= pick["until"]


def _latest_traded_bar(symbol: str, now: datetime | None = None) -> tuple[int | None, float | None]:
    """Latest completed 30m bar that actually traded. Before an IPO opens (or during a halt) moomoo emits
    zero-volume placeholder bars at the reference price; acting on one priced the ANT entry at the $83 offer price
    before the stock had traded (2026-11-19, ticket 18, rejected by the broker)."""
    bars = completed_bars(symbol, now)
    if not bars.empty and "volume" in bars:
        bars = bars[bars["volume"].fillna(0) > 0]
    if bars.empty:
        return None, None
    last = bars.iloc[-1]
    return int(last["ts"]), float(last["close"])


def _owner_entered(symbol: str) -> bool:
    with session() as conn:
        row = conn.execute(
            "SELECT 1 FROM paper_orders WHERE strategy=? AND symbol=? AND side='buy' AND COALESCE(filled_qty,0) > 0 LIMIT 1",
            (sleeves.OWNER_KEY, symbol)).fetchone()
    return row is not None


def daily_sleeve_proposals(engine: ExecutionEngine, now: datetime | None = None) -> dict:
    """Overnight sleeves (DIP, TREND): one decision per session at the decision bar, long-only.

    Sizing: legacy 1/N slots, or (owner `overnight_sizing`) an equal split of the sleeve budget across the names held
    after today's decisions, capped at max_position, with under-sized holdings topped up and never more than the
    sleeve budget in total. Below size_down_equity the legacy slots apply again.
    """
    now = _ny_today(now)
    active, problems = sleeves.configured(execution_limits()["gross_budget"])
    if problems:
        _event("execution", "sleeve_config", "critical", "; ".join(problems)[:500])
        return {"status": "invalid_config", "problems": problems, "proposals": []}
    calendar = market_calendar.session_for(now)
    if calendar.phase != "open" or now >= calendar.entry_cutoff:
        return {"status": "closed", "proposals": []}
    basis = _start_equity(engine, now)
    gross = execution_limits()["gross_budget"]
    ledger = _ledger_positions(engine.account_id)
    sizing = overnight_sizing()
    if sizing["mode"] == "equal_split" and basis < sizing["size_down_equity"]:
        sizing = {**sizing, "mode": "slots", "sized_down": True}
    pre_holiday = sleeves.flatten_day(now)
    market = regime.current(now)
    proposals: list[dict] = []
    skipped: dict[str, str] = {}
    day = now.date().isoformat()

    def proposal(sleeve, symbol, kind, qty, price, reason, reference):
        side = "sell" if kind == "exit_long" else "buy"
        tag = {"enter_long": "enter", "exit_long": "exit", "add_long": "topup"}[kind]
        return {
            "strategy": sleeve.key, "symbol": symbol, "action": kind, "side": side, "qty": qty,
            "price": round(price, 4), "order_type": "market", "limit_price": None,
            "idempotency": f"{sleeve.key}-{tag}-{symbol}-{day}", "reason": reason, "reference": reference,
        }

    for sleeve in active:
        if not sleeve.overnight:
            continue
        budget = basis * gross * sleeve.weight * PROPOSAL_BUDGET_FILL
        rows = []  # (symbol, price, position, decision)
        for symbol in sleeve.symbols:
            closes = daily_closes(symbol, now)
            if closes is None:
                skipped[symbol] = "not the decision bar"
                continue
            position = float(ledger.get(symbol, {}).get("qty") or 0.0)
            if position < 0:
                skipped[symbol] = "short position in a long-only sleeve; left to the close flatten"
                continue
            decision = daily_strategies.ACTIONS[sleeve.kind](closes, position > 0)
            if pre_holiday:
                decision = ({"action": "exit_long", "reason": "pre-holiday flatten (owner rule)", "close": float(closes.iloc[-1])}
                            if position > 0 else None)
            rows.append((symbol, float(closes.iloc[-1]), position, decision))

        for symbol, price, position, decision in rows:
            if decision and decision["action"] == "exit_long":
                qty = float(math.floor(position + 1e-9))
                if qty > 0:
                    ref = {k: v for k, v in decision.items() if k not in {"action", "reason"}}
                    proposals.append(proposal(sleeve, symbol, "exit_long", qty, price, decision["reason"], ref))
        keep = [(s, p, q) for s, p, q, d in rows if q > 0 and not (d and d["action"] == "exit_long")]
        enter = [(s, p, d) for s, p, q, d in rows if q <= 0 and d and d["action"] == "enter_long"]

        if sizing["mode"] != "equal_split":
            slot = budget / max(len(sleeve.symbols), 1)
            wants = [(s, p, d, slot) for s, p, d in enter]
            topups: list[tuple] = []
        else:
            held_after = len(keep) + len(enter)
            target = min(basis * sizing["max_position"], budget / max(held_after, 1))
            topups = [(s, p, q, target - q * p) for s, p, q in keep if q * p < TOPUP_THRESHOLD * target]
            wants = [(s, p, d, target) for s, p, d in enter]
            # Never exceed the sleeve budget: scale new money down if holdings + adds would overshoot.
            room = max(budget - sum(q * p for _, p, q in keep), 0.0)
            asked = sum(w for *_, w in topups) + sum(w for *_, w in wants)
            scale = min(1.0, room / asked) if asked > 0 else 1.0
            topups = [(s, p, q, w * scale) for s, p, q, w in topups]
            wants = [(s, p, d, w * scale) for s, p, d, w in wants]

        if regime.blocks_entries(sleeve.kind, market) and (wants or topups):
            for symbol, *_ in wants + topups:
                skipped[symbol] = f"market regime {market['regime']} ({market['votes']}): no new entries or top-ups"
            try:  # what-if record for the nightly dream replay; never allowed to affect trading
                from . import dream

                dream.record_blocked(now.date().isoformat(), [
                    {"symbol": s, "close": round(p, 4), "dollars": round(w, 2), "kind": kind, "sleeve": sleeve.key}
                    for kind, rows in (("entry", [(s, p, w) for s, p, _, w in wants]),
                                       ("top-up", [(s, p, w) for s, p, _, w in topups]))
                    for s, p, w in rows])
            except Exception:  # noqa: BLE001
                pass
            wants, topups = [], []
        for symbol, price, decision, dollars in wants:
            qty = float(math.floor(dollars / price))
            if qty <= 0:
                skipped[symbol] = "size rounds to zero"
                continue
            ref = {k: v for k, v in decision.items() if k not in {"action", "reason"}}
            proposals.append(proposal(sleeve, symbol, "enter_long", qty, price, decision["reason"], ref))
        for symbol, price, position, dollars in topups:
            qty = float(math.floor(dollars / price))
            if qty <= 0:
                continue
            ref = {"close": price, "held_qty": position, "target_value": round(position * price + dollars, 2)}
            proposals.append(proposal(sleeve, symbol, "add_long", qty, price,
                                      f"top up to {sizing['max_position']:.0%} sizing target", ref))
    return {"status": "ok", "as_of": now.isoformat(), "proposals": proposals, "skipped": skipped,
            "sizing": sizing, "flatten_day": pre_holiday, "regime": market}
