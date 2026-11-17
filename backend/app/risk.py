from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from . import market_calendar
from .config import settings
from .db import session

NY = ZoneInfo("America/New_York")

LIMITS = {
    "max_symbol_weight": 0.40,       # strictly below 40%
    "max_gross_exposure": 1.00,
    "max_leverage": 1.0,
    "daily_loss_limit": 0.02,        # 2% of starting equity
    "drawdown_reduce": 0.08,         # halve size beyond 8% drawdown
    "drawdown_halt": 0.15,           # stop new entries beyond 15%
    "max_data_age_seconds_intraday": 900,
    "max_data_age_seconds_daily": 4 * 86400,
    "eod_liquidation_time": "15:55",
    "max_orders_per_day": 200,       # competition cap
    "max_open_positions": 100,       # competition cap
}


@dataclass
class OrderIntent:
    strategy: str
    symbol: str
    side: str
    qty: float
    price: float
    idempotency: str
    mode: str = "paper"  # live requires the execution gate; shadow/backtest never route


@dataclass
class Portfolio:
    equity: float
    cash: float
    positions: dict[str, dict[str, float]] = field(default_factory=dict)
    day_start_equity: float | None = None
    peak_equity: float | None = None


@dataclass
class MarketContext:
    data_age_seconds: int | None = None
    is_market_open: bool | None = None
    now: datetime | None = None
    kill_switch: bool = False
    open_idempotency_keys: set[str] = field(default_factory=set)
    orders_today: int | None = None  # None is treated as unknown and fails closed
    session: dict | None = None      # market_calendar.Session.to_dict(); None falls back to is_market_open
    extended_hours: bool = False     # only a strategy that declares extended-hours trading may enter


def get_state(key: str) -> str | None:
    with session() as conn:
        row = conn.execute("SELECT value FROM system_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def set_state(key: str, value: str) -> None:
    with session() as conn:
        conn.execute(
            "INSERT INTO system_state(key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, datetime.now(timezone.utc).isoformat()),
        )


def kill_switch_engaged() -> bool:
    return (get_state("kill_switch") or "off").lower() in {"on", "true", "1"}


def set_kill_switch(engaged: bool, reason: str = "") -> None:
    set_state("kill_switch", "on" if engaged else "off")
    record_event("risk", "kill_switch", "critical" if engaged else "info", reason or ("engaged" if engaged else "released"))


def record_event(strategy: str, rule: str, severity: str, detail: str) -> None:
    with session() as conn:
        conn.execute(
            "INSERT INTO risk_events(ts, strategy, rule, severity, detail) VALUES (?,?,?,?,?)",
            (datetime.now(timezone.utc).isoformat(), strategy, rule, severity, detail[:2000]),
        )


def _weight(mv: float, equity: float) -> float:
    return abs(mv) / equity if equity > 0 else float("inf")


def evaluate(order: OrderIntent | None, portfolio: Portfolio, market: MarketContext) -> dict:
    """Deterministic, fail-closed pre-trade risk evaluation. No model output is trusted here."""
    now = market.now or datetime.now(NY)
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, detail: str, severity: str = "high") -> None:
        checks.append({"rule": name, "passed": bool(passed), "detail": detail, "severity": severity})

    # Halts and cutoffs stop *new* exposure; they must never trap an open position.
    reduces_exposure = False
    if order is not None:
        existing_qty = float(portfolio.positions.get(order.symbol, {}).get("qty", 0.0))
        signed = order.qty if order.side == "buy" else -order.qty
        reduces_exposure = abs(existing_qty + signed) < abs(existing_qty) - 1e-9

    kill = market.kill_switch or kill_switch_engaged()
    check(
        "kill_switch",
        not kill or reduces_exposure,
        "Kill switch is off" if not kill else ("exposure-reducing exit allowed" if reduces_exposure else "Kill switch must be off"),
        "critical",
    )
    session_info = market.session or {}
    phase = session_info.get("phase")
    if market.session is not None:
        accepting = bool(session_info.get("accepting_orders"))
        detail = (
            f"session={phase} date={session_info.get('date')}"
            + (f" holiday={session_info['holiday']}" if session_info.get("holiday") else "")
            + (" early_close" if session_info.get("early_close") else "")
        )
        if not session_info.get("calendar_known", True):
            accepting = False
            detail += " (year not in the verified exchange calendar)"
    else:
        accepting = market.is_market_open is not False
        detail = f"US market open={market.is_market_open}"
    check("market_open", accepting, detail, "high")

    if market.data_age_seconds is None:
        check("data_freshness", False, "No market data timestamp available", "critical")
    else:
        limit = LIMITS["max_data_age_seconds_intraday"]
        check(
            "data_freshness",
            market.data_age_seconds <= limit,
            f"data age {market.data_age_seconds}s (limit {limit}s)",
            "critical",
        )

    equity = portfolio.equity
    day_start = portfolio.day_start_equity or equity
    peak = portfolio.peak_equity or equity
    check("equity_positive", equity > 0, f"equity={equity:.2f}", "critical")

    day_pnl_pct = (equity / day_start - 1) if day_start > 0 else -1.0
    check(
        "daily_loss_limit",
        day_pnl_pct >= -LIMITS["daily_loss_limit"] or reduces_exposure,
        f"day P&L {day_pnl_pct:.2%} (limit -{LIMITS['daily_loss_limit']:.0%})",
        "critical",
    )

    drawdown = (equity / peak - 1) if peak > 0 else -1.0
    check(
        "drawdown_halt",
        drawdown > -LIMITS["drawdown_halt"] or reduces_exposure,
        f"drawdown {drawdown:.2%} (halt at -{LIMITS['drawdown_halt']:.0%})",
        "critical",
    )

    if settings.require_human_approval and not settings.execution_enabled:
        check(
            "execution_gate",
            order is None or order.mode != "live",
            "Live order routing is disabled (dry-run mode); shadow and backtest only",
            "critical",
        )
    else:
        check("execution_gate", True, "Execution gate open", "critical")

    gross_mv = sum(abs(p["qty"] * p["price"]) for p in portfolio.positions.values())

    if order:
        check("order_qty_positive", order.qty > 0, f"qty={order.qty}", "critical")
        check("order_price_positive", order.price > 0, f"price={order.price}", "critical")
        check(
            "duplicate_order",
            order.idempotency not in market.open_idempotency_keys,
            f"idempotency key {order.idempotency} "
            + ("already active" if order.idempotency in market.open_idempotency_keys else "is new"),
            "critical",
        )
        check(
            "mode_allowed",
            order.mode in {"paper", "shadow", "backtest"},
            f"mode={order.mode}; live routing requires explicit approval",
            "critical",
        )
        if market.session is not None:
            extended_entry = phase in {"premarket", "after_hours"} and not reduces_exposure
            check(
                "extended_hours_entry",
                not extended_entry or market.extended_hours,
                f"session={phase}; new exposure outside regular hours requires a strategy that trades extended hours",
                "critical",
            )
        check(
            "order_rate_limit",
            market.orders_today is not None and market.orders_today < LIMITS["max_orders_per_day"],
            f"orders today {market.orders_today if market.orders_today is not None else 'unknown'} "
            f"(competition cap {LIMITS['max_orders_per_day']}/day)",
            "critical",
        )

        existing = portfolio.positions.get(order.symbol, {"qty": 0.0, "price": order.price})
        held_mv = abs(float(existing["qty"]) * float(existing.get("price") or order.price))
        signed_add = order.qty if order.side == "buy" else -order.qty
        new_qty = existing["qty"] + signed_add
        new_mv = new_qty * order.price
        symbol_weight = _weight(new_mv, equity)
        # The projected position replaces the symbol's current exposure; adding it would double count.
        gross_mv = gross_mv - held_mv + abs(new_mv)
        check(
            "symbol_weight",
            symbol_weight < LIMITS["max_symbol_weight"],
            f"{order.symbol} weight {symbol_weight:.2%} (cap <{LIMITS['max_symbol_weight']:.0%})",
            "critical",
        )
        held = sum(1 for row in portfolio.positions.values() if abs(float(row.get("qty", 0.0))) > 1e-9)
        opens_new = abs(existing["qty"]) <= 1e-9 and abs(new_qty) > 1e-9
        next_positions = held + (1 if opens_new else 0)
        check(
            "open_position_limit",
            next_positions <= LIMITS["max_open_positions"],
            f"{next_positions} open position(s) after this order (competition cap {LIMITS['max_open_positions']})",
            "critical",
        )

    gross = gross_mv / equity if equity > 0 else float("inf")
    check(
        "gross_exposure",
        gross <= LIMITS["max_gross_exposure"] + 1e-9,
        f"gross exposure {gross:.2%} (limit {LIMITS['max_gross_exposure']:.0%})",
        "critical",
    )
    check("leverage", gross <= LIMITS["max_leverage"] + 1e-9, f"implied leverage {gross:.2f}x", "critical")

    if market.now is not None:
        if market.session is not None:
            cutoff = datetime.fromisoformat(session_info["entry_cutoff"])
            extended_close = datetime.fromisoformat(session_info["extended_close"])
            in_eod = cutoff <= now < extended_close
            window = f"{session_info['entry_cutoff'][11:16]}-{session_info['extended_close'][11:16]} ET"
        else:
            in_eod = now.strftime("%H:%M") >= LIMITS["eod_liquidation_time"] and now.weekday() < 5
            window = f"from {LIMITS['eod_liquidation_time']} ET"
        # Any exposure-increasing order is an entry: a sell that opens or grows a short is blocked like a buy.
        is_entry = order is not None and not reduces_exposure
        check(
            "eod_window",
            not (in_eod and is_entry),
            f"No new entries {window} (forced flat at the regular close)" if in_eod and is_entry else "outside EOD entry block",
            "high",
        )

    if drawdown <= -LIMITS["drawdown_reduce"]:
        checks.append(
            {
                "rule": "size_reduction",
                "passed": True,
                "detail": f"drawdown {drawdown:.2%}: halve new position size",
                "severity": "medium",
            }
        )

    allowed = all(c["passed"] for c in checks)
    result = {"allowed": allowed, "checks": checks, "evaluated_at": now.isoformat()}
    if not allowed:
        failures = [c for c in checks if not c["passed"]]
        for failure in failures:
            record_event(order.strategy if order else "portfolio", failure["rule"], failure["severity"], failure["detail"])
        result["violations"] = failures
    return result


def size_reduction(drawdown: float) -> float:
    """Position-size multiplier applied after the risk gate."""
    if drawdown <= -LIMITS["drawdown_halt"]:
        return 0.0
    if drawdown <= -LIMITS["drawdown_reduce"]:
        return 0.5
    return 1.0


def eod_liquidation_due(now: datetime, has_positions: bool) -> bool:
    if now.tzinfo is None:
        now = now.replace(tzinfo=NY)
    else:
        now = now.astimezone(NY)
    session = market_calendar.session_for(now)
    if not session.trading_day or not has_positions:
        return False
    return session.entry_cutoff <= now < session.rth_close + timedelta(minutes=10)


def evaluate_and_log(order: OrderIntent | None, portfolio: Portfolio, market: MarketContext) -> dict:
    result = evaluate(order, portfolio, market)
    with session() as conn:
        conn.execute(
            "INSERT INTO decisions(ts, actor, kind, summary, payload_json) VALUES (?,?,?,?,?)",
            (
                datetime.now(timezone.utc).isoformat(),
                "risk-engine",
                "pretrade_check",
                ("ALLOW " if result["allowed"] else "DENY ") + (f"{order.side} {order.qty} {order.symbol}" if order else "portfolio check"),
                json.dumps(result),
            ),
        )
    return result
