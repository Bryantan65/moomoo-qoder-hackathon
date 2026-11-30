from __future__ import annotations

import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

import logging

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import accounts, advisor, ai_agents, backtests, broker_sync, cloud_schedule, enhanced_momentum, execution, market_calendar, market_data, market_intelligence, memory, moomoo, news_hunter, risk, signal_runner, strategy_noise_band as strat, watchdog
from .config import settings
from .db import init_db, session

STRATEGY_META = {
    "A": {
        "name": strat.STRATEGY_NAME,
        "short": "Noise-Band Momentum",
        "status": "BACKTEST",
        "universe": list(settings.universe),
        "methodology": (
            "Intraday momentum on ETFs. 14-session time-of-day volatility bands around the session open, "
            "adjusted for the overnight gap, evaluated every 30 minutes. Entries on a close outside the band; "
            "trailing stop at max(band, VWAP) for longs and min(band, VWAP) for shorts; always flat into the close. "
            "Costs: moomoo US retail fees ($0 commission, SEC fee on sells, CAT) plus a $0.001/share slippage "
            "assumption. No leverage."
        ),
        "source": "Zarattini, Aziz & Barbon (2025), 'Beat the Market'",
        "description": "Primary competition paper-trading candidate. Backtests are simulated and never mixed with paper fills.",
    },
    "B": {
        "name": "AI News Hunter",
        "short": "News Hunter",
        "status": "SHADOW",
        "universe": list(settings.universe),
        "methodology": (
            "Catalyst news from the moomoo feed builds a dynamic watchlist. Entry and exit stay Strategy A price/volume "
            "rules with a catalyst gate; a headline alone never opens a position. Simulated fills go to a separate shadow ledger."
        ),
        "description": "Shadow-only. No capital allocated and no competition paper orders; performance is tracked independently from Strategy A.",
    },
    "C": {
        "name": "Enhanced Momentum",
        "short": "Enhanced Momentum",
        "status": "SHADOW",
        "universe": list(settings.universe),
        "methodology": (
            "Strategy A noise bands plus confirmation gates: time-of-day relative volume, a high-volatility session "
            "regime, and ETF breadth aligned with the trade direction. Exits are unchanged from Strategy A."
        ),
        "description": "Shadow research. Independent runs, signals and performance; no capital and no competition paper orders.",
    },
}

SEED_AGENTS = [
    {
        "id": "qca_sess_00vobmdc8cf7kr57lipt",
        "agent": "moomoo-market-research",
        "role": "Market Research Agent",
        "status": "failed",
        "started_at": "2026-11-17T00:00:00+00:00",
        "finished_at": None,
        "credits": 2.53,
        "summary": "Cloud connectivity test failed with HTTP 401 before the OAuth vault was attached. Imported from QCA session metadata; exact start time was not captured.",
        "session_id": "sess_00vobmdc8cf7kr57lipt",
        "source": "qca-import",
    },
    {
        "id": "qca_sess_00vocutnhz4sgszeqgke",
        "agent": "moomoo-market-research",
        "role": "Market Research Agent",
        "status": "succeeded",
        "started_at": "2026-11-17T00:00:00+00:00",
        "finished_at": None,
        "credits": 2.51,
        "summary": "Vault-authenticated cloud session retrieved quotes, candles, market state and the competition account. Imported from QCA session metadata; exact start time was not captured.",
        "session_id": "sess_00vocutnhz4sgszeqgke",
        "source": "qca-import",
    },
    {
        "id": "qca_sess_00vrpqj29qy2onank87i",
        "agent": "market-intelligence",
        "role": "Market Intelligence Agent",
        "status": "succeeded",
        "started_at": "2026-11-17T12:41:02+00:00",
        "finished_at": "2026-11-17T12:41:45+00:00",
        "credits": 1.11,
        "summary": (
            "One-off vault-backed verification: 75 read-only moomoo tools (69 quote + 7 read/sim), prior-session closes "
            "declared stale (~15.7 h), no proposal emitted, 5829922 visible, zero errors. Order tools not exposed."
        ),
        "session_id": "sess_00vrpqj29qy2onank87i",
        "source": "qca-import",
    },
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _seed() -> None:
    with session() as conn:
        for item in SEED_AGENTS:
            conn.execute(
                """
                INSERT OR IGNORE INTO agent_runs(id, agent, role, status, started_at, finished_at, credits,
                                                 summary, session_id, source, meta_json)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    item["id"],
                    item["agent"],
                    item["role"],
                    item["status"],
                    item["started_at"],
                    item["finished_at"],
                    item["credits"],
                    item["summary"],
                    item["session_id"],
                    item["source"],
                    json.dumps({"timestamp_precision": "date"}),
                ),
            )
        for key, meta in STRATEGY_META.items():
            conn.execute(
                "INSERT OR IGNORE INTO strategy_state(strategy, symbol, mode, status, updated_at) VALUES (?,?,?,?,?)",
                (key, "*", "shadow" if key != "A" else "backtest", meta["status"], _now()),
            )


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    _seed()
    yield


app = FastAPI(title="Trading Intelligence API", version="0.1.0", lifespan=lifespan)

_agent_log = logging.getLogger("uvicorn.error")


@app.exception_handler(RequestValidationError)
async def _log_agent_validation_errors(request: Request, exc: RequestValidationError):
    """Agent payload rejections are logged by field location and message only, never by value."""
    if request.url.path.startswith("/api/execution/"):
        problems = [f"{'.'.join(str(part) for part in err.get('loc', ()))}: {err.get('msg')}" for err in exc.errors()][:20]
        _agent_log.warning("422 on %s: %s", request.url.path, "; ".join(problems))
    return await request_validation_exception_handler(request, exc)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class BacktestRequest(BaseModel):
    symbols: list[str] = Field(default_factory=lambda: list(settings.universe))
    modes: list[str] = Field(default_factory=lambda: ["long_short", "long_only"])
    params: dict[str, Any] = Field(default_factory=dict)


class ImportRequest(BaseModel):
    symbols: list[str] = Field(default_factory=lambda: list(settings.universe))
    timeframes: list[str] = Field(default_factory=lambda: ["1d", "30m"])
    intraday_pages: int = 10


class PortfolioRequest(BaseModel):
    symbols: list[str] = Field(default_factory=lambda: list(settings.universe))
    mode: str = "long_short"
    params: dict[str, Any] = Field(default_factory=dict)


class ValidationRequest(BaseModel):
    symbol: str = "SPY"
    mode: str = "long_short"
    params: dict[str, Any] = Field(default_factory=dict)


class EnhancedRequest(BaseModel):
    symbols: list[str] = Field(default_factory=lambda: list(settings.universe))
    mode: str = "long_short"
    params: dict[str, Any] = Field(default_factory=dict)
    gates: dict[str, Any] = Field(default_factory=dict)


class SignalRunRequest(BaseModel):
    symbols: list[str] = Field(default_factory=lambda: list(settings.universe))
    as_of: datetime | None = None
    refresh: bool = True


class IntelligenceRunRequest(BaseModel):
    symbols: list[str] = Field(default_factory=lambda: list(settings.universe))
    as_of: datetime | None = None
    refresh: bool = True
    include_news: bool = True
    include_strategy_c: bool = True


class KillSwitchRequest(BaseModel):
    engaged: bool
    reason: str = ""


class OrderCheckRequest(BaseModel):
    strategy: str = "A"
    symbol: str
    side: str
    qty: float
    price: float
    idempotency: str
    mode: str = "shadow"


class ExecutionIntentRequest(BaseModel):
    strategy: str = "A"
    symbol: str
    side: str
    qty: float = Field(gt=0)
    price: float = Field(gt=0)
    idempotency: str | None = None
    order_type: str = "market"
    limit_price: float | None = None


FINITE = Annotated[float, Field(allow_inf_nan=False)]


class AgentAccount(BaseModel):
    model_config = ConfigDict(extra="allow")

    ok: bool = True
    account_id: str = Field(min_length=1, max_length=32)
    market: int
    account_type: int
    title: str = Field(min_length=1, max_length=120)
    permissions: str = Field(min_length=1, max_length=32)


class AgentCash(BaseModel):
    model_config = ConfigDict(extra="allow")

    ok: bool = True
    cash: FINITE
    total_asset: FINITE
    buying_power: FINITE | None = None


class AgentPosition(BaseModel):
    model_config = ConfigDict(extra="allow")

    qty: FINITE
    avg_price: FINITE = Field(gt=0)


class AgentOrder(BaseModel):
    """One broker order from today's sim order history, as the agent read it via MCP."""

    model_config = ConfigDict(extra="allow")

    broker_order_id: str = Field(min_length=1, max_length=128)
    status: str = Field(min_length=1, max_length=32)
    text: str | None = Field(default=None, max_length=200)
    symbol: str | None = Field(default=None, max_length=32)
    side: str | None = Field(default=None, max_length=8)
    qty: FINITE | None = Field(default=None, ge=0)
    filled_qty: FINITE = Field(default=0.0, ge=0)
    avg_price: FINITE | None = Field(default=None, ge=0)


class AgentStateRequest(BaseModel):
    account: AgentAccount
    cash: AgentCash | None = None
    positions: dict[str, AgentPosition] | None = None
    short_capacity: dict[str, FINITE] | None = None
    orders: list[AgentOrder] | None = None
    orders_since: datetime | None = None  # history is complete from this instant (timezone-aware)


class ClaimRequest(BaseModel):
    agent_id: str = Field(min_length=1, max_length=64)
    limit: int = Field(default=10, ge=1, le=20)


class TicketReportRequest(BaseModel):
    idempotency: str = Field(min_length=1, max_length=128)
    status: str = Field(min_length=1, max_length=32)
    broker_order_id: str | None = Field(default=None, max_length=128)
    broker_status: str | None = Field(default=None, max_length=64)
    filled_qty: FINITE = Field(default=0.0, ge=0)
    avg_price: FINITE | None = Field(default=None, ge=0)
    error: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _price_zero_means_unfilled(self) -> "TicketReportRequest":
        # The broker reports avg_price 0 for an order with no fill yet; that is "no price", not a 422 (the execution
        # agent hit this on every submitted-but-unfilled report). A fill at price 0 is still rejected.
        if self.avg_price == 0:
            if self.filled_qty > 0:
                raise ValueError("avg_price must be > 0 when filled_qty > 0")
            self.avg_price = None
        return self


def _engine_intent(request: ExecutionIntentRequest) -> execution.Intent:
    symbol = request.symbol.strip().upper()
    side = request.side.strip().lower()
    if side not in {"buy", "sell"}:
        raise HTTPException(status_code=422, detail="side must be buy or sell")
    key = request.idempotency or f"{request.strategy}-{side}-{symbol}-{request.qty:g}-{request.price:.2f}"
    return execution.Intent(
        strategy=request.strategy,
        symbol=symbol,
        side=side,
        qty=request.qty,
        price=request.price,
        idempotency=key,
        order_type=request.order_type,
        limit_price=request.limit_price,
    )


def require_control_token(x_control_token: str | None = Header(default=None)) -> None:
    """Operator controls are a write boundary: a shared secret must be configured and presented.

    Fails closed: when CONTROL_TOKEN is unset every protected endpoint answers 503, so a deployment cannot
    silently expose order-gate or kill-switch mutations to any caller that reaches the API.
    """
    expected = settings.control_token
    if not expected:
        raise HTTPException(status_code=503, detail="Operator controls are disabled: set CONTROL_TOKEN on the server")
    if not x_control_token or not secrets.compare_digest(x_control_token, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing control token")


def _latest_bar_clocks(conn: Any, now_ts: int) -> dict[str, dict[str, str | None]]:
    """Newest bar per timeframe, plus the newest one that is not stamped in the future."""
    out: dict[str, dict[str, str | None]] = {}
    rows = conn.execute(
        "SELECT timeframe, MAX(ts) AS latest, MAX(CASE WHEN ts <= ? THEN ts END) AS latest_closed "
        "FROM bars GROUP BY timeframe",
        (now_ts,),
    ).fetchall()
    for row in rows:
        out[row["timeframe"]] = {
            "latest": datetime.fromtimestamp(row["latest"], timezone.utc).isoformat() if row["latest"] else None,
            "latest_closed": datetime.fromtimestamp(row["latest_closed"], timezone.utc).isoformat()
            if row["latest_closed"]
            else None,
        }
    return out


_AUTH_TTL_SECONDS = 60.0
_auth_cache: dict[str, Any] = {"fn": None, "at": 0.0, "value": None}


def _cli_auth_status() -> tuple[dict, str | None]:
    """moomoo CLI auth status, cached for a minute: /api/health is public and must not spawn a CLI per request.

    The device/client name is dropped from the public payload."""
    import time

    fn = moomoo.auth_status
    now = time.monotonic()
    if _auth_cache["fn"] is not fn or _auth_cache["value"] is None or now - _auth_cache["at"] > _AUTH_TTL_SECONDS:
        try:
            value: tuple[dict, str | None] = (fn(), None)
        except Exception as exc:  # CLI missing or unauthenticated must not take down the API
            value = ({"token": {"status": "unavailable"}}, str(exc)[:500])
        _auth_cache.update(fn=fn, at=now, value=value)
    auth, error = _auth_cache["value"]
    token = auth.get("token") if isinstance(auth.get("token"), dict) else None
    if token is not None:
        auth = {**auth, "token": {k: v for k, v in token.items() if k != "client_name"}}
    return auth, error


@app.get("/api/health")
def health() -> dict:
    auth, cli_error = _cli_auth_status()
    coverage = [market_data.coverage(s, tf) for s in settings.universe for tf in ("1d", "30m")]
    now_ts = int(datetime.now(timezone.utc).timestamp())
    with session() as conn:
        db_ok = conn.execute("SELECT 1").fetchone() is not None
        latest = conn.execute("SELECT MAX(ts) AS ts FROM bars").fetchone()["ts"]
        latest_bars = _latest_bar_clocks(conn, now_ts)
    return {
        "status": "ok" if db_ok else "degraded",
        "db": db_ok,
        "execution": {
            "mode": settings.execution_mode,
            "allow_order_submission": settings.allow_order_submission,
            "require_human_approval": settings.require_human_approval,
            "automation_enabled": settings.automation_enabled,
            "adapter": settings.execution_adapter,
            "delivery_enabled": settings.delivery_enabled,
            "control_token_configured": bool(settings.control_token),
        },
        "moomoo_cli": {
            "logged_in": str((auth.get("token") or {}).get("status") or "").replace("_", " ").strip().lower() == "logged in",
            "error": cli_error,
            "raw": auth,
        },
        "latest_bar": datetime.fromtimestamp(latest, timezone.utc).isoformat() if latest else None,
        # A daily bar is stamped at the session close, so during RTH its timestamp is in the
        # future. MAX(ts) over every timeframe therefore stays "fresh" after the 30m feed stops;
        # opscheck must judge freshness per timeframe and ignore future-stamped bars.
        "latest_bars": latest_bars,
        "latest_closed_30m": (latest_bars.get("30m") or {}).get("latest_closed"),
        "coverage": coverage,
        "session": market_calendar.session_for().to_dict(),
    }


@app.get("/api/config")
def config() -> dict:
    return {
        "account": {
            "account_id": settings.account_id,
            "market_id": settings.market_id,
            "account_type": settings.account_type,
            "label": settings.account_label,
            "paper_only": True,
        },
        "execution": {
            "mode": settings.execution_mode,
            "allow_order_submission": settings.allow_order_submission,
            "require_human_approval": settings.require_human_approval,
            "automation_enabled": settings.automation_enabled,
            "adapter": settings.execution_adapter,
            "delivery_enabled": settings.delivery_enabled,
            "routing_implemented": False,
            "control_token_configured": bool(settings.control_token),
            "note": ("Orders leave the desk only as risk-approved tickets that the Qoder Paper Execution Agent places with "
                     "moomoo sim_trade (paper). This server has no broker routing code by design. Trading ran 2026-11-17 to "
                     "2026-11-27; all agent deployments were archived after the final close."),
        },
        "universe": list(settings.universe),
        "risk_limits": risk.LIMITS,
        "session": market_calendar.session_for().to_dict(),
    }


def _account_reason(series: Any, last_sync: Any) -> str | None:
    """Explain a missing equity value from the last sync instead of estimating one."""
    if series:
        return None
    if last_sync is None:
        return "No broker sync or account snapshot recorded yet; equity is unknown (no estimate)."
    if last_sync["error"]:
        return f"Broker funds unavailable from the last sync: {last_sync['error'][:300]} (no estimate)."
    if last_sync["snapshot"] == "skipped":
        return "The last broker sync skipped the funds snapshot; equity is unknown (no estimate)."
    return "The last broker sync returned no account funds; equity is unknown (no estimate)."


@app.get("/api/overview")
def overview() -> dict:
    with session() as conn:
        broker_rows = conn.execute(
            "SELECT ts, total_asset, cash, market_value, buying_power FROM broker_accounts "
            "WHERE account_id=? ORDER BY ts, id",
            (settings.account_id,),
        ).fetchall()
        snapshots = conn.execute(
            "SELECT ts, total_asset, cash, market_value, buying_power FROM account_snapshots ORDER BY ts"
        ).fetchall()
        decisions = conn.execute(
            "SELECT ts, actor, kind, summary FROM decisions ORDER BY ts DESC LIMIT 8"
        ).fetchall()
        agents = conn.execute("SELECT status, COUNT(*) AS n FROM agent_runs GROUP BY status").fetchall()
        open_risk = conn.execute(
            "SELECT COUNT(*) AS n FROM risk_events WHERE resolved=0 AND severity IN ('critical','high')"
        ).fetchone()["n"]
        last_sync = conn.execute(
            "SELECT ts, status, snapshot, error FROM broker_sync_runs WHERE account_id=? ORDER BY id DESC LIMIT 1",
            (settings.account_id,),
        ).fetchone()
    # Broker-verified observations win over the legacy funds snapshot: they are pulled read-only
    # from the same account and carry positions, so equity and P&L cannot drift from the broker.
    series = broker_rows or snapshots
    source = "moomoo-broker-sync" if broker_rows else ("account-snapshot" if snapshots else None)
    latest = series[-1] if series else None
    initial = 100_000.0
    total = latest["total_asset"] if latest and latest["total_asset"] is not None else None
    peak = max((s["total_asset"] for s in series if s["total_asset"] is not None), default=None)
    account_reason = _account_reason(series, last_sync)
    return {
        "account": {
            "account_id": settings.account_id,
            "label": settings.account_label,
            "total_asset": total,
            "cash": latest["cash"] if latest else None,
            "market_value": latest["market_value"] if latest else None,
            "buying_power": latest["buying_power"] if latest else None,
            "as_of": latest["ts"] if latest else None,
            "source": source,
            "reason": account_reason,
            "read_only": True,
        },
        "pnl": {
            "cumulative": (total - initial) if total is not None else None,
            "cumulative_pct": ((total / initial) - 1) if total is not None else None,
            "drawdown": ((total / peak) - 1) if total is not None and peak else None,
            "note": (
                "Broker-verified equity from the read-only moomoo sync; nothing is estimated."
                if broker_rows
                else "Snapshot-derived values only; nothing is estimated."
            ),
        },
        "equity_curve": [{"ts": s["ts"], "equity": s["total_asset"]} for s in series if s["total_asset"] is not None],
        "recent_decisions": [dict(d) for d in decisions],
        "agent_health": {row["status"]: row["n"] for row in agents},
        "open_risk_events": open_risk,
        "kill_switch": risk.kill_switch_engaged(),
    }


@app.get("/api/strategies")
def strategies() -> list[dict]:
    all_runs = backtests.list_runs(limit=200)
    out = []
    for key, meta in STRATEGY_META.items():
        runs = [r for r in all_runs if r["strategy"] == key]
        valid = [r for r in runs if not r["legacy"] and not r.get("validation")]
        summary = []
        for sym in settings.universe:
            rows = [r for r in valid if r["symbol"] == sym]
            if rows:
                # long_short is the paper's original structure; prefer it for the summary row.
                latest = next((r for r in rows if r["config"].get("mode") == "long_short"), rows[0])
                perf = latest["metrics"]
                summary.append(
                    {
                        "symbol": sym,
                        "run_id": latest["id"],
                        "mode": latest["config"].get("mode"),
                        "total_return": perf.get("total_return"),
                        "sharpe": perf.get("sharpe"),
                        "max_drawdown": perf.get("max_drawdown"),
                        "trades": perf.get("trades"),
                        "buy_hold": (perf.get("benchmarks") or {}).get("buy_hold", {}).get("total_return"),
                        "matched_risk": (perf.get("benchmarks") or {}).get("matched_risk", {}).get("total_return"),
                        "engine_version": latest["engine_version"],
                        "created_at": latest["created_at"],
                    }
                )
        portfolio = next((r for r in valid if r["symbol"] == "PORTFOLIO"), None)
        out.append(
            {
                **meta,
                "key": key,
                "latest_runs": summary,
                "portfolio": None
                if portfolio is None
                else {
                    "run_id": portfolio["id"],
                    "total_return": portfolio["metrics"].get("total_return"),
                    "sharpe": portfolio["metrics"].get("sharpe"),
                    "max_drawdown": portfolio["metrics"].get("max_drawdown"),
                    "buy_hold": (portfolio["metrics"].get("benchmarks") or {}).get("buy_hold", {}).get("total_return"),
                    "matched_risk": (portfolio["metrics"].get("benchmarks") or {}).get("matched_risk", {}).get("total_return"),
                },
                "run_count": len(valid),
                "legacy_runs": len(runs) - len(valid),
            }
        )
    return out


@app.get("/api/strategies/A")
def strategy_a(symbol: str = "SPY") -> dict:
    if symbol not in settings.universe:
        raise HTTPException(404, "symbol outside configured universe")
    bars = market_data.load_bars(symbol, "30m")
    runs = [r for r in backtests.list_runs(limit=200) if r["strategy"] == "A" and r["symbol"] == symbol]
    payload: dict = {
        **STRATEGY_META["A"],
        "key": "A",
        "symbol": symbol,
        "coverage": market_data.coverage(symbol, "30m"),
        "snapshot": strat.latest_snapshot(bars, strat.live_params(), symbol, as_of=datetime.now(market_calendar.NY)) if not bars.empty else {"status": "no_data"},
        "runs": [r for r in runs if not r.get("validation")],
        "validation_runs": [r for r in runs if r.get("validation")],
        "open_positions": [],
        "shadow_positions": [],
        "status_detail": "Backtest only. No paper or shadow orders have been routed.",
    }
    return payload


@app.get("/api/strategies/{key}/signals")
def strategy_signals(key: str, symbol: str = "SPY", limit: int = 50) -> dict:
    with session() as conn:
        rows = conn.execute(
            "SELECT * FROM signals WHERE strategy=? AND symbol=? ORDER BY bar_ts DESC LIMIT ?",
            (key.upper(), symbol, min(limit, 500)),
        ).fetchall()
    return {"strategy": key.upper(), "symbol": symbol, "signals": [dict(r) for r in rows]}


@app.post("/api/signals/run")
def run_signals(request: SignalRunRequest | None = None) -> dict:
    """Signal-only Strategy A run: refreshes bars, records fresh signals only. Never routes an order."""
    req = request or SignalRunRequest()
    for symbol in req.symbols:
        if symbol not in settings.universe:
            raise HTTPException(400, f"{symbol} is outside the configured universe")
    return signal_runner.run_once(now=req.as_of, symbols=list(req.symbols), refresh=req.refresh)


@app.post("/api/agents/intelligence/run")
def run_market_intelligence(request: IntelligenceRunRequest | None = None) -> dict:
    """One Market Intelligence pass: Strategy A signals, B context, C shadow state, proposals. Never routes an order."""
    req = request or IntelligenceRunRequest()
    for symbol in req.symbols:
        if symbol not in settings.universe:
            raise HTTPException(400, f"{symbol} is outside the configured universe")
    return market_intelligence.run_once(
        now=req.as_of,
        symbols=list(req.symbols),
        refresh=req.refresh,
        include_news=req.include_news,
        include_strategy_c=req.include_strategy_c,
    )


class CloudIntelligenceIngestRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    run_ts: str | int
    session_id: str | None = None
    credits: float | None = None
    status: str | None = None
    summary: str | None = None
    proposals: list[dict] = Field(default_factory=list)
    bars: dict = Field(default_factory=dict)
    stale: list[dict] = Field(default_factory=list)
    errors: list = Field(default_factory=list)


@app.post("/api/agents/intelligence/ingest")
def ingest_cloud_intelligence(request: CloudIntelligenceIngestRequest, http_request: Request) -> dict:
    """Persist one cloud intelligence run pulled from its QCA session. Local-only: the cloud cannot reach this port."""
    client = http_request.client.host if http_request.client else ""
    if client not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, "cloud ingest is local-only; cloud agents must not call this endpoint")
    try:
        return market_intelligence.ingest_cloud(request.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/backtests")
def list_backtests(limit: int = 30) -> list[dict]:
    return backtests.list_runs(limit=min(limit, 200))


@app.get("/api/backtests/{run_id}")
def get_backtest(run_id: str) -> dict:
    run = backtests.get_run(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    return run


@app.post("/api/backtests/run")
def run_backtest(request: BacktestRequest) -> dict:
    if not request.symbols:
        raise HTTPException(400, "no symbols requested")
    for symbol in request.symbols:
        if symbol not in settings.universe:
            raise HTTPException(400, f"{symbol} is outside the configured universe")
    try:
        runs = backtests.run_matrix(request.symbols, request.modes, request.params)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"runs": runs}


@app.post("/api/backtests/portfolio")
def run_portfolio(request: PortfolioRequest) -> dict:
    for symbol in request.symbols:
        if symbol not in settings.universe:
            raise HTTPException(400, f"{symbol} is outside the configured universe")
    if request.mode not in ("long_short", "long_only"):
        raise HTTPException(400, "mode must be long_short or long_only")
    try:
        params = strat.Params.from_dict({**request.params, "mode": request.mode})
        run = backtests.run_portfolio(request.symbols, params)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"run": run}


@app.post("/api/validation/vwap")
def validate_vwap(request: ValidationRequest) -> dict:
    if request.symbol not in settings.universe:
        raise HTTPException(404, "symbol outside configured universe")
    if request.mode not in ("long_short", "long_only"):
        raise HTTPException(400, "mode must be long_short or long_only")
    try:
        params = strat.Params.from_dict({**request.params, "mode": request.mode})
        return backtests.run_vwap_comparison(request.symbol, params)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/backtests/enhanced")
def run_enhanced(request: EnhancedRequest) -> dict:
    for symbol in request.symbols:
        if symbol not in settings.universe:
            raise HTTPException(400, f"{symbol} is outside the configured universe")
    if request.mode not in ("long_short", "long_only"):
        raise HTTPException(400, "mode must be long_short or long_only")
    try:
        params = strat.Params.from_dict({**request.params, "mode": request.mode})
        gates = enhanced_momentum.Gates.from_dict(request.gates)
        runs = enhanced_momentum.run_matrix(request.symbols, params, gates)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"runs": runs}


@app.get("/api/strategies/C")
def strategy_c(symbol: str = "SPY") -> dict:
    if symbol not in settings.universe:
        raise HTTPException(404, "symbol outside configured universe")
    bars = market_data.load_bars(symbol, "30m")
    runs = [
        row
        for row in backtests.list_runs(limit=200)
        if row["strategy"] == "C" and row["symbol"] == symbol and not row.get("validation")
    ]
    return {
        **STRATEGY_META["C"],
        "key": "C",
        "symbol": symbol,
        "coverage": market_data.coverage(symbol, "30m"),
        "snapshot": strat.latest_snapshot(bars, strat.live_params(), symbol, as_of=datetime.now(market_calendar.NY)) if not bars.empty else {"status": "no_data"},
        "gates": enhanced_momentum.Gates().to_dict(),
        "runs": runs,
        "status_detail": "Shadow research only. No orders; results are simulations.",
    }


@app.post("/api/data/import")
def import_data(request: ImportRequest | None = None) -> dict:
    req = request or ImportRequest()
    allowed = {"1d", "30m", "1m"}
    timeframes = [tf for tf in req.timeframes if tf in allowed]
    if not timeframes:
        raise HTTPException(400, f"no supported timeframe in {req.timeframes}")
    pages = min(max(req.intraday_pages, 1), 40)
    results = []
    for sym in req.symbols:
        if sym not in settings.universe:
            raise HTTPException(400, f"{sym} is outside the configured universe")
        entry: dict[str, Any] = {"symbol": sym}
        intraday: dict[str, int] = {}
        try:
            if "1d" in timeframes:
                entry["daily_rows"] = market_data.import_daily(sym)
            for tf in ("30m", "1m"):
                if tf in timeframes:
                    intraday[tf] = market_data.import_intraday(
                        sym, tf, max_pages=40 if tf == "1m" else pages
                    )
            entry["intraday_rows"] = intraday.get("30m", intraday.get("1m", 0))
            entry["intraday_rows_by_timeframe"] = intraday
            entry["coverage"] = {tf: market_data.coverage(sym, tf) for tf in timeframes}
            entry["status"] = "ok"
        except Exception as exc:  # surface CLI/auth failures verbatim
            entry["status"] = "error"
            entry["error"] = str(exc)[:1000]
        results.append(entry)
    return {"results": results}


@app.get("/api/data/coverage")
def coverage() -> dict:
    return {
        "coverage": [market_data.coverage(s, tf) for s in settings.universe for tf in ("1d", "30m", "1m")],
        "source": "moomoo history-kline via official CLI",
    }


@app.post("/api/account/verify")
def account_verify() -> dict:
    return accounts.verify()


@app.get("/api/account")
def account() -> dict:
    latest = accounts.latest_snapshot()
    with session() as conn:
        checks = conn.execute(
            "SELECT account_id, ts, passed, detail FROM account_checks ORDER BY ts DESC LIMIT 1"
        ).fetchone()
        history = conn.execute(
            "SELECT ts, total_asset, cash, market_value, buying_power FROM account_snapshots ORDER BY ts DESC LIMIT 200"
        ).fetchall()
    return {
        "latest": latest,
        "last_verification": dict(checks) if checks else None,
        "history": [dict(h) for h in history][::-1],
        "paper_only": True,
    }


@app.get("/api/risk")
def risk_center() -> dict:
    with session() as conn:
        events = conn.execute(
            "SELECT * FROM risk_events ORDER BY ts DESC LIMIT 50"
        ).fetchall()
        decisions = conn.execute(
            "SELECT * FROM decisions WHERE kind IN ('pretrade_check','kill_switch') ORDER BY ts DESC LIMIT 25"
        ).fetchall()
        recon = conn.execute("SELECT ts, status, detail_json FROM reconciliation_runs ORDER BY id DESC LIMIT 1").fetchone()
    recon_detail = json.loads(recon["detail_json"]) if recon else {}
    return {
        "limits": risk.LIMITS,
        "kill_switch": risk.kill_switch_engaged(),
        "execution_gate": {
            "mode": settings.execution_mode,
            "allow_order_submission": settings.allow_order_submission,
            "human_approval_required": settings.require_human_approval,
            "delivery_enabled": settings.delivery_enabled,
        },
        "data_watchdog": watchdog.data_health(),
        "events": [dict(e) for e in events],
        "decisions": [dict(d) for d in decisions],
        "reconciliation": (
            {"status": recon["status"], "ts": recon["ts"], **recon_detail}
            if recon
            else {
                "status": "not_run",
                "note": "No reconciliation has run yet. Paper execution is delivered through the gated engine.",
            }
        ),
        "eod_liquidation": {
            "time_et": risk.LIMITS["eod_liquidation_time"],
            "status": "armed" if settings.delivery_enabled else "armed_delivery_disabled",
            "note": (
                "The execution engine flattens at the EOD window and caps quantity at the open position."
                if settings.delivery_enabled
                else "EOD flattening logic exists but delivery is disabled; nothing is sent to the broker."
            ),
        },
    }


@app.post("/api/risk/kill-switch", dependencies=[Depends(require_control_token)])
def set_kill_switch(request: KillSwitchRequest) -> dict:
    risk.set_kill_switch(request.engaged, request.reason)
    return {"kill_switch": risk.kill_switch_engaged()}


@app.post("/api/risk/check-order")
def check_order(request: OrderCheckRequest) -> dict:
    intent = risk.OrderIntent(
        strategy=request.strategy,
        symbol=request.symbol,
        side=request.side,
        qty=request.qty,
        price=request.price,
        idempotency=request.idempotency,
        mode=request.mode,
    )
    with session() as conn:
        last = conn.execute("SELECT MAX(ts) AS ts FROM bars WHERE symbol=? AND timeframe='30m'", (request.symbol,)).fetchone()
        open_keys = {
            row["idempotency"]
            for row in conn.execute("SELECT idempotency FROM paper_orders WHERE status IN ('pending','submitted')")
        }
        day_start_utc = (
            datetime.now(risk.NY).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
        )
        orders_today = conn.execute(
            "SELECT COUNT(*) FROM paper_orders WHERE created_at >= ?", (day_start_utc,)
        ).fetchone()[0]
        snap = conn.execute("SELECT * FROM account_snapshots ORDER BY ts DESC LIMIT 1").fetchone()
    age = None
    if last and last["ts"]:
        age = int(datetime.now(timezone.utc).timestamp() - last["ts"])
    portfolio = risk.Portfolio(
        equity=(snap["total_asset"] if snap and snap["total_asset"] else 0.0),
        cash=(snap["cash"] if snap and snap["cash"] else 0.0),
        positions={},
        day_start_equity=(snap["total_asset"] if snap and snap["total_asset"] else None),
        peak_equity=(snap["total_asset"] if snap and snap["total_asset"] else None),
    )
    market = risk.MarketContext(
        data_age_seconds=age,
        is_market_open=None,
        kill_switch=risk.kill_switch_engaged(),
        open_idempotency_keys=open_keys,
        orders_today=orders_today,
    )
    return risk.evaluate_and_log(intent, portfolio, market)


@app.get("/api/execution")
def execution_status() -> dict:
    return execution.execution_status()


def require_intel_token(x_intel_token: str | None = Header(default=None)) -> None:
    """Scout/Allocator intake (docs/ai-agents.md). Separate from the execution agent token; 503 when unset."""
    expected = os.environ.get("INTEL_AGENT_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="AI agent intake is disabled: set INTEL_AGENT_TOKEN on the server")
    if not x_intel_token or not secrets.compare_digest(x_intel_token, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing intel token")


@app.post("/api/intelligence/stocks-in-play", dependencies=[Depends(require_intel_token)])
def post_stocks_in_play(payload: dict = Body(...)) -> JSONResponse:
    code, body = ai_agents.submit_stocks_in_play(payload)
    return JSONResponse(status_code=code, content=body)


def require_shadow_token(x_shadow_token: str | None = Header(default=None)) -> None:
    """A/B control arm (research run without memory). Its own token: it can post only to the shadow table, and the
    live scout endpoint never accepts it. 503 when unset."""
    expected = os.environ.get("INTEL_SHADOW_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Shadow intake is disabled: set INTEL_SHADOW_TOKEN on the server")
    if not x_shadow_token or not secrets.compare_digest(x_shadow_token, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing shadow token")


@app.post("/api/intelligence/stocks-in-play/shadow", dependencies=[Depends(require_shadow_token)])
def post_stocks_in_play_shadow(payload: dict = Body(...)) -> JSONResponse:
    code, body = ai_agents.submit_stocks_in_play(payload, arm="shadow")
    return JSONResponse(status_code=code, content=body)


@app.get("/api/memory/ab")
def memory_ab(days: int = 30) -> dict:
    return memory.ab_comparison(max(1, min(days, 90)))


@app.get("/api/intelligence/stocks-in-play")
def get_stocks_in_play() -> dict:
    return ai_agents.latest_stocks_in_play()


@app.post("/api/allocator/weights", dependencies=[Depends(require_intel_token)])
def post_allocator_weights(payload: dict = Body(...)) -> JSONResponse:
    code, body = ai_agents.submit_allocation(payload)
    return JSONResponse(status_code=code, content=body)


@app.get("/api/allocator/context", dependencies=[Depends(require_intel_token)])
def get_allocator_context() -> dict:
    return ai_agents.allocator_context()


@app.get("/api/allocator/weights")
def get_allocator_weights() -> dict:
    return ai_agents.allocator_context()


# ---------------------------------------------------------------- desk memory + advisor
def _advisor_brief() -> str:
    return memory.brief(settings.account_id, lessons=advisor.lessons(), recommendations=advisor.recommendations(10),
                        settings_view=advisor.settings_view(settings.raw))


@app.get("/api/memory/brief")
def memory_brief() -> dict:
    return {"markdown": _advisor_brief()}


@app.get("/api/memory/stats")
def memory_stats(since: str | None = None) -> dict:
    return memory.stats(settings.account_id, since=since)


@app.get("/api/memory/journal")
def memory_journal() -> dict:
    return memory.journal(settings.account_id)


@app.get("/api/memory/scout")
def memory_scout(days: int = 30) -> dict:
    return {"picks": memory.scout_outcomes(max(1, min(days, 365)))}


@app.get("/api/advisor/context", dependencies=[Depends(require_intel_token)])
def advisor_context() -> dict:
    """Everything the Desk Advisor reads in one call: brief, stats, adjustable settings, decisions so far."""
    return {
        "brief_markdown": _advisor_brief(),
        "stats": memory.stats(settings.account_id),
        "scout_outcomes": memory.scout_outcomes(30),
        "settings": advisor.settings_view(settings.raw),
        "recommendations": advisor.recommendations(20),
        "lessons": advisor.lessons(),
        "limits": {"max_pending": advisor.MAX_PENDING, "max_per_day": advisor.MAX_PER_DAY},
        "dream": _dream_or_error(),
    }


def _dream_or_error() -> dict:
    from . import dream

    try:
        return dream.compute()
    except Exception as exc:  # noqa: BLE001 - the advisor must still get its context
        return {"status": "error", "error": type(exc).__name__}


@app.get("/api/qoder/runs")
def qoder_runs(recent: int = 25) -> dict:
    """Every Qoder cloud session (from the session usage records): runs and credits by agent and by day."""
    from . import qoder_ledger

    return qoder_ledger.summary(max(1, min(recent, 200)))


@app.get("/api/qoder/learning")
def qoder_learning() -> dict:
    """Learning-loop evidence: recommendations, owner decisions, approved lessons, agent notes that cite memory."""
    from . import learning

    return learning.chain()


@app.get("/api/dream")
def dream_view() -> dict:
    """Nightly what-if replay (also in the Advisor's context and the agents' memory). Read-only."""
    return _dream_or_error()


@app.get("/api/advisor/journal", dependencies=[Depends(require_intel_token)])
def advisor_journal(strategy: str | None = None, symbol: str | None = None, limit: int = 100) -> dict:
    book = memory.journal(settings.account_id)
    keep = lambda t: (not strategy or t["strategy"] == strategy) and (not symbol or t["symbol"] == symbol)  # noqa: E731
    closed = [t for t in book["closed"] if keep(t)]
    return {"closed": closed[-max(1, min(limit, 200)):], "open": [t for t in book["open"] if keep(t)]}


@app.post("/api/advisor/recommendations", dependencies=[Depends(require_intel_token)])
def post_recommendation(payload: dict = Body(...)) -> JSONResponse:
    code, body = advisor.submit(payload, settings.raw)
    return JSONResponse(status_code=code, content=body)


@app.post("/api/advisor/notes", dependencies=[Depends(require_intel_token)])
def post_agent_note(payload: dict = Body(...)) -> JSONResponse:
    code, body = advisor.add_note(payload)
    return JSONResponse(status_code=code, content=body)


@app.get("/api/regime")
def market_regime() -> dict:
    """Market regime (price-only, deterministic): normal / risk_off / unknown, per-index detail, and which sleeves
    it is currently keeping from adding exposure."""
    from . import regime

    return regime.current()


@app.get("/api/advisor/recommendations")
def get_recommendations() -> dict:
    return {"recommendations": advisor.recommendations(100), "lessons": advisor.lessons(active_only=False),
            "overrides": advisor.overrides(), "settings": advisor.settings_view(settings.raw), "notes": advisor.notes(14)}


class AdvisorDecision(BaseModel):
    action: str = Field(pattern="^(approve|reject)$")
    note: str = Field(default="", max_length=500)


@app.post("/api/advisor/recommendations/{rec_id}/decision", dependencies=[Depends(require_control_token)])
def decide_recommendation(rec_id: int, request: AdvisorDecision) -> JSONResponse:
    code, body = advisor.decide(rec_id, request.action, request.note, settings.raw)
    return JSONResponse(status_code=code, content=body)


@app.post("/api/advisor/recommendations/{rec_id}/revert", dependencies=[Depends(require_control_token)])
def revert_recommendation(rec_id: int) -> JSONResponse:
    code, body = advisor.revert(rec_id)
    return JSONResponse(status_code=code, content=body)


@app.get("/api/execution/costs")
def execution_costs() -> dict:
    return execution.execution_costs()


@app.get("/api/execution/health")
def execution_health() -> dict:
    status = execution.execution_status()
    return {
        "preflight": status["preflight"],
        "scheduler": status["scheduler"],
        "data_watchdog": watchdog.data_health(),
        "kill_switch": risk.kill_switch_engaged(),
        "delivery_enabled": settings.delivery_enabled,
    }


@app.post("/api/execution/proposals")
def execution_proposals() -> dict:
    cash = execution.McpTicketBroker().cash()
    capital = execution._to_float(cash.get("total_asset"))
    if not capital or capital <= 0:
        return {
            "proposals": [],
            "status": "unavailable",
            "reason": "No agent-reported account equity yet; proposals need verified cash from the MCP paper account.",
        }
    return execution.get_engine().proposals(capital=capital)


@app.post("/api/execution/evaluate")
def execution_evaluate(request: ExecutionIntentRequest) -> dict:
    intent = _engine_intent(request)
    return execution.get_engine().evaluate(intent)


@app.post("/api/execution/submit", dependencies=[Depends(require_control_token)])
def execution_submit(request: ExecutionIntentRequest) -> dict:
    intent = _engine_intent(request)
    return execution.get_engine().submit(intent)


@app.post("/api/execution/reconcile", dependencies=[Depends(require_control_token)])
def execution_reconcile() -> dict:
    return execution.get_engine().reconcile()


@app.post("/api/execution/flatten", dependencies=[Depends(require_control_token)])
def execution_flatten() -> dict:
    return execution.get_engine().flatten_eod()


@app.post("/api/execution/heartbeat", dependencies=[Depends(require_control_token)])
def execution_heartbeat() -> dict:
    execution.heartbeat()
    return execution.scheduler_health()


@app.get("/api/broker")
def broker_state() -> dict:
    """Latest read-only broker observations. Does not call the broker."""
    return broker_sync.latest()


def _require_loopback(request: Request, what: str) -> None:
    client = request.client.host if request.client else ""
    if client not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, f"{what} is local-only")


@app.post("/api/broker/sync")
def broker_sync_now(http_request: Request) -> dict:
    """Pull funds, positions and order history read-only from the local moomoo CLI and store observations."""
    _require_loopback(http_request, "broker sync")
    try:
        return broker_sync.sync()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except moomoo.MoomooError as exc:
        raise HTTPException(503, str(exc)[:500]) from exc


@app.post("/api/broker/reconcile")
def broker_reconcile(http_request: Request) -> dict:
    """Recompare the last stored broker book with the engine ledger. No broker call, no orders."""
    _require_loopback(http_request, "broker reconciliation")
    return broker_sync.reconcile_only()


def require_agent_token(x_agent_token: str | None = Header(default=None)) -> None:
    """Agent-reported facts are a trust boundary: a shared secret must be configured and presented."""
    expected = settings.agent_token
    if not expected:
        raise HTTPException(status_code=503, detail="Agent reporting is disabled: set EXECUTION_AGENT_TOKEN on the server")
    if not x_agent_token or not secrets.compare_digest(x_agent_token, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing agent token")


@app.post("/api/execution/agent-state", dependencies=[Depends(require_agent_token)])
def execution_agent_state(request: AgentStateRequest) -> dict:
    account = request.account.model_dump()
    if account["account_id"] != settings.account_id:
        raise HTTPException(
            status_code=409,
            detail=f"agent reported account {account['account_id']}; configured account is {settings.account_id}",
        )
    if account["market"] != settings.market_id:
        raise HTTPException(
            status_code=422,
            detail=f"agent reported market {account['market']}; configured market is {settings.market_id}",
        )
    return execution.record_agent_state(
        account=account,
        cash=request.cash.model_dump() if request.cash else None,
        positions={symbol: row.model_dump() for symbol, row in request.positions.items()}
        if request.positions is not None
        else None,
        short_capacity=request.short_capacity,
        orders=[row.model_dump() for row in request.orders] if request.orders is not None else None,
        orders_since=_aware_iso(request.orders_since) if request.orders_since is not None else None,
    )


def _aware_iso(moment: datetime) -> str:
    if moment.tzinfo is None:
        _agent_log.warning("422 on /api/execution/agent-state: orders_since has no timezone")
        raise HTTPException(status_code=422, detail="orders_since must include a timezone")
    return moment.isoformat()


@app.post("/api/execution/cycle", dependencies=[Depends(require_agent_token)])
def execution_cycle() -> dict:
    """Agent-triggered: housekeeping, reconciliation, then tickets (flatten window: exits only). Sends nothing."""
    try:
        return execution.run_cycle()
    except execution.StaleBrokerState as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@app.post("/api/execution/tickets/claim", dependencies=[Depends(require_agent_token)])
def execution_claim(request: ClaimRequest) -> dict:
    """Atomically hands approved tickets to one agent run, re-validating each against current facts."""
    try:
        return execution.claim_tickets(request.agent_id, limit=request.limit)
    except execution.StaleBrokerState as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@app.get("/api/execution/tickets", dependencies=[Depends(require_agent_token)])
def execution_tickets() -> dict:
    return {"open": execution._open_tickets(), "window": execution.flatten_window(datetime.now(timezone.utc))}


@app.post("/api/execution/tickets/{idempotency}/approve", dependencies=[Depends(require_control_token)])
def execution_approve(idempotency: str) -> dict:
    """Owner approval for a ticket while `require_human_approval` is on (supervised go-live)."""
    try:
        return {"order": execution.approve_ticket(idempotency)}
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown ticket id") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@app.post("/api/execution/report", dependencies=[Depends(require_agent_token)])
def execution_report(request: TicketReportRequest) -> dict:
    try:
        order = execution.record_report(request.idempotency, request.model_dump())
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown ticket id") from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {"order": order}


@app.get("/api/journal")
def journal(limit: int = 100) -> dict:
    with session() as conn:
        decisions = conn.execute("SELECT * FROM decisions ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        trades = conn.execute(
            "SELECT t.*, r.symbol AS run_symbol, r.created_at AS run_created FROM backtest_trades t "
            "JOIN backtest_runs r ON r.id=t.run_id ORDER BY t.entry_ts DESC LIMIT ?",
            (limit,),
        ).fetchall()
        shadow = conn.execute("SELECT * FROM shadow_trades ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        checks = conn.execute("SELECT * FROM account_checks ORDER BY ts DESC LIMIT 10").fetchall()
        orders = conn.execute("SELECT * FROM paper_orders ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        fills = conn.execute("SELECT * FROM execution_fills ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    broker = broker_sync.latest()
    if broker["orders"]:
        note = (
            f"{len(broker['orders'])} broker-confirmed supervised order(s) are listed under Broker trades. "
            f"The desk issued {len(orders)} ticket(s); every order was a risk-approved ticket placed by the Qoder Paper "
            "Execution Agent (paper only, 2026-11-17 to 2026-11-27)."
        )
    elif orders:
        note = "Paper orders listed here are competition paper records only; none were routed to live trading."
    else:
        note = "No paper orders recorded yet. Delivery is disabled until explicit authorization."
    return {
        "decisions": [dict(d) for d in decisions],
        "backtest_trades": [dict(t) for t in trades],
        "shadow_trades": [dict(s) for s in shadow],
        "account_checks": [dict(c) for c in checks],
        "paper_orders": [dict(o) for o in orders],
        "paper_fills": [dict(f) for f in fills],
        "broker_orders": broker["orders"],
        "broker_fills": broker["fills"],
        "broker_sync": broker["sync"],
        "broker_reconciliation": broker["reconciliation"],
        "broker_note": broker["note"],
        "note": note,
    }


@app.get("/api/agents")
def agents() -> dict:
    with session() as conn:
        runs = conn.execute("SELECT * FROM agent_runs ORDER BY started_at DESC").fetchall()
        deployments = conn.execute(
            "SELECT value FROM system_state WHERE key='deployments'"
        ).fetchone()
    roster = [
        {
            "name": "Market Intelligence Agent",
            "role": "Refreshes SPY/QQQ/IWM data, runs Strategy A signals with Strategy B/C context and emits timestamped proposals",
            "state": "cloud_verified_read_only",
        },
        {
            "name": "Paper Execution Agent",
            "role": "Verifies tickets, account and risk facts, reports fills; order submission disabled until authorized",
            "state": "gated_disabled" if not settings.delivery_enabled else "armed_paper",
        },
        {
            "name": "Risk Engine",
            "role": "Deterministic pre-trade gate in backend/app/risk.py; not an LLM and not overridable",
            "state": "local_engine_only",
        },
    ]
    return {
        "roster": roster,
        "runs": [dict(r) for r in runs],
        "latest_intelligence": market_intelligence.latest(),
        "deployments": json.loads(deployments["value"]) if deployments else [],
        "connections": {
            "moomoo_mcp": "configured in Qoder Desktop (market-data use only)",
            "qca_vault": "vault_00voc9wsk8uf5ol42nt9",
            "intelligence_agent_id": "agent_00vobltbb75s0ery4rsm",
            "execution_agent_id": "agent_00vrpgifuhi4gd5os2ff",
            "environment_id": "env_00vobm0gl883md6x7prg (networking limited: no allowed hosts, MCP and package managers disabled)",
            "intelligence_ingest": "local automation pulls QCA session output → POST /api/agents/intelligence/ingest (127.0.0.1 only)",
            "credential_location": "server-side only",
        },
        "scheduling": {
            "cloud_trigger": "5-field cron + IANA timezone; no documented minimum cadence",
            "concurrency": "max_concurrent_runs=1; an overlapping trigger is recorded as skipped",
            "local_qoder_cron_min_seconds": 60,
            "cloud_schedule_state": "archived_after_competition",
            "prepared_plans": cloud_schedule.prepared_plans(),
            "competition_grid_runs": len(cloud_schedule.run_grid()),
            "measured_credits_per_run": 17.51,
            "local_pull_automation": "paused (manual) pending approval; 14 local agent runs/day when enabled",
            "note": (
                "Seven owner-approved Qoder cron deployments ran the desk from 2026-11-17 to 2026-11-27: execution every "
                "30 minutes plus close windows, pre-open research, after-close advisor. All were archived after the "
                "final close. Every session and its credits are on the Qoder Loop page."
            ),
        },
    }


@app.get("/api/intelligence")
def intelligence() -> dict:
    return news_hunter.intelligence_view()


class IntelligenceRefresh(BaseModel):
    symbols: list[str] | None = None
    discover: bool = True
    page_size: int = Field(default=20, ge=5, le=50)
    run_shadow: bool = True


@app.post("/api/intelligence/refresh")
def refresh_intelligence(request: IntelligenceRefresh | None = None) -> dict:
    req = request or IntelligenceRefresh()
    base = [symbol for symbol in (req.symbols or list(settings.universe)) if symbol in settings.universe]
    base = list(dict.fromkeys(base)) or list(settings.universe)

    discovery = news_hunter.discover_movers() if req.discover else {"status": "skipped", "movers": {}, "errors": {}}
    discovered: list[str] = []
    for rows in discovery.get("movers", {}).values():
        for row in rows:
            symbol = row["symbol"]
            if symbol not in discovered and symbol not in settings.universe:
                discovered.append(symbol)
    symbols = base + discovered[: news_hunter.MAX_DISCOVERY_SYMBOLS]

    collection = news_hunter.collect_news(symbols, page_size=req.page_size)
    watchlist = news_hunter.build_watchlist() if collection["status"] != "unavailable" else []
    community = [news_hunter.fetch_community_sentiment(symbol) for symbol in base]
    shadow = news_hunter.run_shadow(list(settings.universe)) if req.run_shadow else None

    state = {
        "ts": datetime.now(news_hunter.NY).isoformat(),
        "collection": {
            "status": collection["status"],
            "sources": collection.get("sources", []),
            "symbols": len(symbols),
            "fetched": collection.get("fetched", 0),
            "inserted": collection.get("inserted", 0),
            "errors": collection.get("errors", {}),
            "reason": collection.get("reason"),
        },
        "discovery": {"status": discovery.get("status"), "errors": discovery.get("errors", {})},
        "shadow_run": shadow["run_id"] if shadow else None,
    }
    now_iso = datetime.now(news_hunter.NY).isoformat()
    with session() as conn:
        conn.execute(
            "INSERT INTO system_state(key, value, updated_at) VALUES ('intelligence.last_run', ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (json.dumps(state), now_iso),
        )
        conn.execute(
            "INSERT INTO system_state(key, value, updated_at) VALUES ('intelligence.sentiment', ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (json.dumps({"ts": now_iso, "symbols": community}), now_iso),
        )
    return {
        "collection": collection,
        "community": community,
        "discovery": discovery,
        "watchlist": watchlist,
        "shadow": None
        if shadow is None
        else {
            "run_id": shadow["run_id"],
            "status": shadow["status"],
            "metrics": shadow["metrics"],
            "per_symbol": shadow["per_symbol"],
            "trades": len(shadow["trades"]),
            "news_items_considered": shadow["news_items_considered"],
        },
        "view": news_hunter.intelligence_view(),
    }
