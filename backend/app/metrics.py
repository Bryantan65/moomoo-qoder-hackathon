from __future__ import annotations

import math
from typing import Iterable

import numpy as np
import pandas as pd

TRADING_DAYS = 252


def _safe(value: float | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return float(value)


def daily_series(equity_points: Iterable[tuple[int, float]]) -> pd.Series:
    points = list(equity_points)
    if not points:
        return pd.Series(dtype=float)
    frame = pd.DataFrame(points, columns=["ts", "equity"])
    frame.index = pd.to_datetime(frame["ts"], unit="s", utc=True).dt.tz_convert("America/New_York")
    daily = frame["equity"].groupby(frame.index.date).last()
    return daily.astype(float)


def performance(equity_points: Iterable[tuple[int, float]], trades: list[dict]) -> dict:
    equity = daily_series(equity_points)
    result: dict = {"days": int(equity.size), "trades": len(trades)}

    if equity.size >= 2:
        start, end = float(equity.iloc[0]), float(equity.iloc[-1])
        returns = equity.pct_change().dropna()
        years = max(equity.size / TRADING_DAYS, 1e-9)
        result.update(
            {
                "start_equity": round(start, 2),
                "end_equity": round(end, 2),
                "total_return": _safe(end / start - 1),
                "cagr": _safe((end / start) ** (1 / years) - 1) if start > 0 and end > 0 else None,
                "ann_vol": _safe(returns.std(ddof=1) * math.sqrt(TRADING_DAYS)) if returns.size > 1 else None,
                "sharpe": _safe(returns.mean() / returns.std(ddof=1) * math.sqrt(TRADING_DAYS))
                if returns.size > 1 and returns.std(ddof=1) > 0
                else None,
                "best_day": _safe(returns.max()) if returns.size else None,
                "worst_day": _safe(returns.min()) if returns.size else None,
            }
        )
        running_max = equity.cummax()
        drawdown = equity / running_max - 1
        result["max_drawdown"] = _safe(drawdown.min())
        peak_idx = drawdown.idxmin()
        result["max_drawdown_date"] = str(peak_idx) if result["max_drawdown"] is not None else None
    else:
        result.update(
            {
                "start_equity": float(equity.iloc[0]) if equity.size else None,
                "end_equity": float(equity.iloc[-1]) if equity.size else None,
                "total_return": None,
                "cagr": None,
                "ann_vol": None,
                "sharpe": None,
                "max_drawdown": None,
                "best_day": None,
                "worst_day": None,
            }
        )

    if trades:
        pnls = np.array([t["pnl"] for t in trades], dtype=float)
        returns_pct = np.array([t["return_pct"] for t in trades], dtype=float)
        wins = pnls[pnls > 0]
        losses = pnls[pnls < 0]
        gross_win = float(wins.sum())
        gross_loss = float(-losses.sum())
        result.update(
            {
                "hit_ratio": _safe(float((pnls > 0).mean())),
                "expectancy": _safe(float(pnls.mean())),
                "expectancy_pct": _safe(float(returns_pct.mean())),
                "profit_factor": _safe(gross_win / gross_loss) if gross_loss > 0 else None,
                "avg_win": _safe(float(wins.mean())) if wins.size else None,
                "avg_loss": _safe(float(losses.mean())) if losses.size else None,
                "best_trade": _safe(float(pnls.max())),
                "worst_trade": _safe(float(pnls.min())),
                "fees_paid": round(float(sum(t["fees"] for t in trades)), 2),
                "long_trades": sum(1 for t in trades if t["side"] == "long"),
                "short_trades": sum(1 for t in trades if t["side"] == "short"),
            }
        )
    else:
        result.update(
            {
                "hit_ratio": None,
                "expectancy": None,
                "expectancy_pct": None,
                "profit_factor": None,
                "avg_win": None,
                "avg_loss": None,
                "best_trade": None,
                "worst_trade": None,
                "fees_paid": 0.0,
                "long_trades": 0,
                "short_trades": 0,
            }
        )
    return result


def buy_and_hold(daily_bars: pd.DataFrame, initial_capital: float = 100_000.0) -> dict:
    """Passive benchmark on the same dates, no costs, fully invested at the first close."""
    if daily_bars.empty or len(daily_bars) < 2:
        return {"available": False}
    closes = daily_bars["close"].astype(float).reset_index(drop=True)
    equity = initial_capital * closes / float(closes.iloc[0])
    points = list(zip(daily_bars["ts"].tolist(), equity.tolist()))
    result = performance(points, [])
    result["available"] = True
    result["note"] = "Buy & hold benchmark: fee-free, 100% invested at the first available close."
    return result


def scaled_buy_hold(daily_bars: pd.DataFrame, exposure: float, initial_capital: float = 100_000.0) -> dict:
    """Matched-risk benchmark: buy & hold scaled to the strategy's average gross exposure.

    Daily passive returns are multiplied by `exposure`, so the benchmark carries only the
    market risk the strategy actually held. It is an approximation: exposure is measured
    over bars, the scaling is applied per day, and no financing cost is charged on cash.
    """
    if daily_bars.empty or len(daily_bars) < 2 or exposure <= 0:
        return {"available": False}
    closes = daily_bars["close"].astype(float).reset_index(drop=True)
    returns = closes.pct_change().fillna(0.0)
    equity = initial_capital * (1.0 + float(exposure) * returns).cumprod()
    points = list(zip(daily_bars["ts"].tolist(), equity.tolist()))
    result = performance(points, [])
    result["available"] = True
    result["exposure_used"] = round(float(exposure), 4)
    result["note"] = (
        "Matched-risk benchmark: fee-free buy & hold scaled to the strategy's average bar exposure. "
        "Approximation; cash earns no interest and rebalancing costs are ignored."
    )
    return result
