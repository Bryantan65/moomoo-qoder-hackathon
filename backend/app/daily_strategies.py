"""Daily overnight sleeves: RSI(2) dip-buying and SMA(200) trend. Long-only, one decision per session.

Pure functions over a series of daily closes, shared by the research backtest and the live proposal path so the two
cannot drift. The live caller passes completed prior-session closes plus the decision-bar price for today (the
30-minute bar that ends 30 minutes before the regular close), never an in-progress daily bar.

Rules (textbook defaults, fixed before the 2026-11-18 research run; not tuned):
  DIP   (Connors RSI(2)): enter when RSI(2) < 10 and close > SMA(200); exit when close > SMA(5).
  TREND (Faber SMA(200)): hold while close > SMA(200); exit when it closes below.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

RSI_PERIOD = 2
DIP_RSI_ENTRY = 10.0
SMA_LONG = 200
SMA_EXIT = 5
MIN_HISTORY = SMA_LONG + 5


def rsi(closes: pd.Series, period: int = RSI_PERIOD) -> pd.Series:
    delta = closes.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    return 100 - 100 / (1 + up / down.replace(0, np.nan))


def dip_action(closes: pd.Series, held: bool) -> dict | None:
    """Decision for the newest close. None = no action."""
    closes = pd.Series(closes, dtype=float).reset_index(drop=True)
    if len(closes) < MIN_HISTORY:
        return None
    last = float(closes.iloc[-1])
    sma_long = float(closes.iloc[-SMA_LONG:].mean())
    sma_exit = float(closes.iloc[-SMA_EXIT:].mean())
    value = float(rsi(closes).iloc[-1])
    context = {"close": last, "rsi2": round(value, 2) if not np.isnan(value) else None,
               "sma200": round(sma_long, 4), "sma5": round(sma_exit, 4)}
    if held:
        if last > sma_exit:
            return {"action": "exit_long", "reason": "close above SMA(5)", **context}
        return None
    if not np.isnan(value) and value < DIP_RSI_ENTRY and last > sma_long:
        return {"action": "enter_long", "reason": f"RSI(2) {value:.1f} < {DIP_RSI_ENTRY:g} above SMA(200)", **context}
    return None


def trend_action(closes: pd.Series, held: bool) -> dict | None:
    closes = pd.Series(closes, dtype=float).reset_index(drop=True)
    if len(closes) < MIN_HISTORY:
        return None
    last = float(closes.iloc[-1])
    sma_long = float(closes.iloc[-SMA_LONG:].mean())
    context = {"close": last, "sma200": round(sma_long, 4)}
    if held and last < sma_long:
        return {"action": "exit_long", "reason": "close below SMA(200)", **context}
    if not held and last > sma_long:
        return {"action": "enter_long", "reason": "close above SMA(200)", **context}
    return None


ACTIONS = {"dip": dip_action, "trend": trend_action}


def replay(closes: pd.Series, kind: str) -> pd.Series:
    """Held (1) / flat (0) after each close, applying the live decision function day by day (backtest path)."""
    decide = ACTIONS[kind]
    closes = pd.Series(closes, dtype=float)
    held, out = False, []
    for i in range(len(closes)):
        decision = decide(closes.iloc[: i + 1], held)
        if decision is not None:
            held = decision["action"] == "enter_long"
        out.append(1.0 if held else 0.0)
    return pd.Series(out, index=closes.index)
