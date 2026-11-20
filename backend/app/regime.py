"""Market regime detector: is the broad US market in a downtrend? Deterministic, price-only, free to run.

Rule (fixed before the 2026-11-20 research run, not tuned): an index is "risk-off" when its close is below its
50-day average AND its 20-day average is below its 50-day average. The market is RISK-OFF when a majority of the
indexes with data (SPY, QQQ, IWM) are risk-off.

Closes are completed prior-session daily closes plus, during the session, the newest completed 30m bar as today's
provisional close. Today's stored daily bar is never read: it is imported mid-session and only corrected the next
morning. No future bar can enter (completed bars only; test).

Effect (config `regime`): sleeves listed in `block_entries` (default DIP) take no new entries and no top-ups while
RISK-OFF or UNKNOWN (fail closed). Exits are never blocked. It only ever reduces exposure: no shorts, no hedges.
Evidence (research 2026-11-20, 2001-2026 daily data): the entry filter kept DIP's Sharpe (0.58 -> 0.60) at lower
volatility and turned 2022 from -2.3% to +0.2%; selling holdings or adding an index hedge in RISK-OFF lowered Sharpe
in every variant, so neither is implemented.
"""
from __future__ import annotations

from datetime import datetime

import pandas as pd

from . import market_calendar, market_data
from .config import settings

DEFAULT_INDEXES = ("SPY", "QQQ", "IWM")
FAST, SLOW = 20, 50
BAR_CLOCK_TOLERANCE_SECONDS = 60


def config() -> dict:
    raw = settings.raw.get("regime") or {}
    indexes = tuple(str(s) for s in (raw.get("indexes") or DEFAULT_INDEXES))
    blocks = tuple(str(k) for k in (raw.get("block_entries") or ("dip",)))
    return {"enabled": raw.get("enabled", True) is not False, "indexes": indexes, "block_entries": blocks}


def index_closes(symbol: str, now: datetime) -> pd.Series:
    """Prior-session daily closes, plus today's newest completed 30m close during the session."""
    calendar = market_calendar.session_for(now)
    open_ts = int(calendar.rth_open.timestamp())
    daily = market_data.load_bars(symbol, "1d")
    if daily.empty:
        return pd.Series(dtype=float)
    closes = daily[daily["ts"] < open_ts]["close"].astype(float).reset_index(drop=True)
    if calendar.trading_day and now >= calendar.rth_open:
        bars = market_data.load_bars(symbol, "30m")
        if not bars.empty:
            cutoff = int(now.timestamp()) + BAR_CLOCK_TOLERANCE_SECONDS
            today = bars[(bars["ts"] > open_ts) & (bars["ts"] <= cutoff)]
            if not today.empty:
                closes = pd.concat([closes, pd.Series([float(today["close"].iloc[-1])])], ignore_index=True)
    return closes


def index_state(symbol: str, now: datetime) -> dict:
    closes = index_closes(symbol, now)
    if len(closes) < SLOW:
        return {"symbol": symbol, "risk_off": None, "reason": f"only {len(closes)} closes (need {SLOW})"}
    close = float(closes.iloc[-1])
    fast, slow = float(closes.iloc[-FAST:].mean()), float(closes.iloc[-SLOW:].mean())
    high = float(closes.iloc[-60:].max())
    return {"symbol": symbol, "risk_off": bool(close < slow and fast < slow), "close": round(close, 4),
            "sma20": round(fast, 4), "sma50": round(slow, 4), "from_60d_high_pct": round((close / high - 1) * 100, 2)}


def current(now: datetime | None = None) -> dict:
    now = (now or datetime.now(market_calendar.NY)).astimezone(market_calendar.NY)
    cfg = config()
    states = [index_state(s, now) for s in cfg["indexes"]]
    known = [s for s in states if s["risk_off"] is not None]
    votes = sum(1 for s in known if s["risk_off"])
    if not known:
        regime = "unknown"
    else:
        regime = "risk_off" if votes >= (len(known) // 2 + 1) else "normal"
    blocks = cfg["enabled"] and regime in {"risk_off", "unknown"}
    return {
        "regime": regime,
        "votes": f"{votes}/{len(known)} indexes risk-off" if known else "no index data",
        "enabled": cfg["enabled"],
        "blocks_entries_for": list(cfg["block_entries"]) if blocks else [],
        "indexes": states,
        "rule": f"index risk-off = close < SMA{SLOW} and SMA{FAST} < SMA{SLOW}; market risk-off = majority",
        "as_of": now.isoformat(),
    }


def blocks_entries(kind: str, state: dict) -> bool:
    return kind in state.get("blocks_entries_for", [])
