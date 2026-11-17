from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
import pandas as pd

from . import backtests, market_data, metrics
from . import strategy_noise_band as strat

STRATEGY_KEY = "C"
STRATEGY_NAME = "Enhanced Momentum"
ENGINE_VERSION = 1


@dataclass
class Gates:
    min_rel_volume: float = 1.5
    min_vol_rank: float = 0.60
    long_breadth: float = 0.66
    short_breadth: float = 0.34
    rel_volume_sessions: int = 20
    vol_rank_sessions: int = 60

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Gates":
        data = data or {}
        fields = {key: data[key] for key in cls.__dataclass_fields__ if key in data}
        return cls(**fields)

    def to_dict(self) -> dict:
        return asdict(self)


def relative_volume(frame: pd.DataFrame, sessions: int = 20) -> pd.Series:
    """Cumulative session volume over the median of the same bar index in prior sessions only."""
    cumulative = (
        frame.groupby(["session", "bar_index"])["volume"].sum().groupby(level=0).cumsum().reset_index(name="cum_volume")
    )
    pivot = cumulative.pivot(index="session", columns="bar_index", values="cum_volume")
    prior = pivot.shift(1).rolling(sessions, min_periods=10).median()
    ratio = pivot / prior.replace(0, np.nan)
    long = ratio.stack().rename("rel_volume").reset_index()
    return frame.merge(long, on=["session", "bar_index"], how="left")["rel_volume"]


def volatility_rank(frame: pd.DataFrame, sessions: int = 60) -> pd.Series:
    """Percentile of the current session's realised volatility inside the prior `sessions` sessions."""
    session_vol = frame.groupby("session")["session_vol"].first().sort_index()
    ranks: dict[Any, float] = {}
    values = session_vol.to_numpy(dtype=float)
    index = session_vol.index.tolist()
    for position, value in enumerate(values):
        prior = values[max(0, position - sessions) : position]
        prior = prior[~np.isnan(prior)]
        ranks[index[position]] = float((prior < value).mean()) if len(prior) >= 20 and not np.isnan(value) else np.nan
    return frame["session"].map(ranks)


def add_regime_features(bars: pd.DataFrame, params: strat.Params, gates: Gates) -> pd.DataFrame:
    base = strat.build_features(bars, params)
    if base.empty:
        return base
    attrs = dict(base.attrs)
    frame = base.copy()
    frame["rel_volume"] = relative_volume(frame, gates.rel_volume_sessions)
    frame["vol_rank"] = volatility_rank(frame, gates.vol_rank_sessions)
    frame.attrs.update(attrs)
    return frame


def breadth_series(frames: dict[str, pd.DataFrame]) -> pd.Series:
    """Share of the tracked universe trading above its session VWAP at each bar (ETF breadth proxy)."""
    columns = {}
    for symbol, frame in frames.items():
        usable = frame[frame["sigma"].notna()]
        if usable.empty:
            continue
        above = (usable["close"] > usable["vwap"]).astype(float)
        columns[symbol] = pd.Series(above.to_numpy(), index=usable["ts"].astype("int64").to_numpy())
    if not columns:
        return pd.Series(dtype=float, name="breadth")
    combined = pd.concat(columns, axis=1)
    return combined.mean(axis=1).rename("breadth")


def _gate_reason(row, gates: Gates, side: str) -> tuple[bool, str]:
    rel = row.rel_volume if pd.notna(row.rel_volume) else None
    rank = row.vol_rank if pd.notna(row.vol_rank) else None
    breadth = getattr(row, "breadth", np.nan)
    breadth = None if pd.isna(breadth) else float(breadth)
    if rel is None or rel < gates.min_rel_volume:
        return False, f"relative volume {0 if rel is None else rel:.2f} < {gates.min_rel_volume}"
    if rank is None or rank < gates.min_vol_rank:
        return False, f"volatility rank {0 if rank is None else rank:.2f} < {gates.min_vol_rank}"
    if breadth is None:
        return False, "breadth unavailable"
    if side == "long" and breadth < gates.long_breadth:
        return False, f"breadth {breadth:.2f} < {gates.long_breadth} for a long"
    if side == "short" and breadth > gates.short_breadth:
        return False, f"breadth {breadth:.2f} > {gates.short_breadth} for a short"
    return True, "gates passed"


def run_backtest(
    symbol: str,
    frame: pd.DataFrame,
    params: strat.Params,
    gates: Gates,
) -> dict:
    full = frame
    work = full[full["sigma"].notna()].reset_index(drop=True)
    if work.empty:
        return {"signals": [], "trades": [], "equity": [], "metrics": metrics.performance([], []), "diagnostics": {"reason": "insufficient history"}}

    cash = params.initial_capital
    position = 0.0
    side: str | None = None
    entry_price = 0.0
    entry_ts = 0
    entry_fees = 0.0
    trades: list[dict] = []
    signals: list[dict] = []
    equity_points: list[tuple[int, float]] = []
    day_equity: dict = {}
    day_qty: dict = {}
    position_bars = 0

    cost = params.costs()

    def fees_for(qty: float, price: float, is_buy: bool) -> float:
        return cost.fees(qty, price, is_buy)

    def fill(price: float, is_buy: bool) -> float:
        return cost.fill_price(price, is_buy)

    def close_position(row, price: float, reason: str) -> None:
        nonlocal cash, position, side, entry_price, entry_fees
        if side is None or position == 0:
            return
        qty = abs(position)
        if side == "long":
            cash += qty * fill(price, False)
        else:
            cash -= qty * fill(price, True)
        exit_fee = fees_for(qty, price, side == "short")
        cash -= exit_fee
        if side == "long":
            pnl = (price - entry_price) * qty - entry_fees - exit_fee
            ret = (price / entry_price - 1) if entry_price else 0.0
        else:
            pnl = (entry_price - price) * qty - entry_fees - exit_fee
            ret = (entry_price / price - 1) if price else 0.0
        trades.append(
            {
                "side": side,
                "qty": qty,
                "entry_ts": entry_ts,
                "entry_price": round(entry_price, 4),
                "exit_ts": int(row.ts),
                "exit_price": round(price, 4),
                "pnl": round(pnl, 2),
                "return_pct": ret,
                "fees": round(entry_fees + exit_fee, 4),
                "exit_reason": reason,
            }
        )
        signals.append(
            {
                "bar_ts": int(row.ts),
                "action": f"exit_{side}",
                "reason": reason,
                "price": round(price, 4),
                "band_upper": round(row.band_upper, 4),
                "band_lower": round(row.band_lower, 4),
                "vwap": round(row.vwap, 4),
                "sigma": round(row.sigma, 6),
            }
        )
        position = 0.0
        side = None
        entry_price = 0.0
        entry_fees = 0.0

    def open_position(row, new_side: str, price: float, reason: str) -> None:
        nonlocal cash, position, side, entry_price, entry_ts, entry_fees
        qty = day_qty.get(row.session, 0.0)
        if qty <= 0:
            return
        price_filled = fill(price, new_side == "long")
        fee = fees_for(qty, price_filled, new_side == "long")
        cash += (-qty * price_filled - fee) if new_side == "long" else (qty * price_filled - fee)
        position = qty if new_side == "long" else -qty
        side = new_side
        entry_price = price_filled
        entry_ts = int(row.ts)
        entry_fees = fee
        signals.append(
            {
                "bar_ts": int(row.ts),
                "action": f"enter_{new_side}",
                "reason": reason,
                "price": round(price_filled, 4),
                "band_upper": round(row.band_upper, 4),
                "band_lower": round(row.band_lower, 4),
                "vwap": round(row.vwap, 4),
                "sigma": round(row.sigma, 6),
            }
        )

    for row in work.itertuples(index=False):
        if row.session not in day_equity:
            day_equity[row.session] = cash + position * row.session_open
            day_qty[row.session] = strat._size_for_day(params, day_equity[row.session], row.session_open, row.session_vol)

        upper, lower = row.band_upper, row.band_lower
        close = row.close

        if row.is_last_bar:
            if side in ("long", "short"):
                close_position(row, close, "session_close")
        else:
            if side == "long" and close < max(upper, row.vwap):
                close_position(row, close, "trailing_stop")
            elif side == "short" and close > min(lower, row.vwap):
                close_position(row, close, "trailing_stop")

            if side is None:
                wanted = "long" if close > upper else "short" if close < lower and params.mode == "long_short" else None
                if wanted is not None:
                    passed, why = _gate_reason(row, gates, wanted)
                    if passed:
                        open_position(row, wanted, close, f"cross_{'above_upper' if wanted == 'long' else 'below_lower'}_band")
                        signals[-1]["gates"] = why

        if position != 0:
            position_bars += 1
        equity_points.append((int(row.ts), float(cash + (position * close if position else 0.0))))

    if side is not None and position != 0:
        last = work.iloc[-1]
        close_position(last, float(last.close), "session_close")

    perf = metrics.performance(equity_points, trades)
    total_bars = len(work)
    perf["exposure"] = round(position_bars / total_bars, 4) if total_bars else None
    perf["signals"] = len(signals)
    diagnostics = {
        "bars_used": total_bars,
        "sessions": int(work["session"].nunique()),
        "first_bar": int(work["ts"].iloc[0]),
        "last_bar": int(work["ts"].iloc[-1]),
        "partial_sessions": full.attrs.get("partial_sessions", 0),
        "partial_bars_dropped": full.attrs.get("partial_bars_dropped", 0),
        "vwap_source": full.attrs.get("vwap_source", "30m typical price"),
        "engine_version": ENGINE_VERSION,
        "params": params.to_dict(),
        "cost_model": params.costs().to_dict(),
        "gates": gates.to_dict(),
        "methodology": (
            "Strategy A noise bands plus three confirmation gates: time-of-day relative volume, a high-volatility "
            "session regime, and ETF breadth aligned with the trade direction. Exits are unchanged from Strategy A."
        ),
        "approximations": [
            "Breadth is computed across the imported ETF universe (SPY/QQQ/IWM by default), not the whole market.",
            "Relative volume compares the cumulative session volume with the same bar index in the prior 20 sessions.",
            "Volatility rank uses the prior 60 sessions only; no current-session information enters the rank.",
        ],
    }
    return {"signals": signals, "trades": trades, "equity": equity_points, "metrics": perf, "diagnostics": diagnostics}


def run_matrix(symbols: list[str], params: strat.Params | None = None, gates: Gates | None = None) -> list[dict]:
    params = params or strat.Params()
    gates = gates or Gates()
    frames: dict[str, pd.DataFrame] = {}
    missing: list[str] = []
    for symbol in symbols:
        bars = market_data.load_bars(symbol, "30m")
        if bars.empty:
            missing.append(symbol)
            continue
        frames[symbol] = add_regime_features(bars, params, gates)
    if not frames:
        raise ValueError("no 30m bars imported for the requested symbols")
    breadth = breadth_series(frames)
    results = []
    for symbol, frame in frames.items():
        prepared = frame.copy()
        prepared["breadth"] = prepared["ts"].map(breadth)
        result = run_backtest(symbol, prepared, params, gates)
        daily = market_data.load_bars(symbol, "1d")
        diagnostics = result["diagnostics"]
        backtests.attach_benchmarks(
            result["metrics"],
            daily,
            diagnostics.get("first_bar"),
            diagnostics.get("last_bar"),
            params.initial_capital,
        )
        diagnostics["label"] = f"{symbol} {params.mode} · enhanced"
        diagnostics["breadth_symbols"] = list(frames)
        run_id = backtests.save_run(
            STRATEGY_KEY,
            symbol,
            params,
            result,
            diagnostics,
            config_extra={"gates": gates.to_dict(), "breadth_symbols": list(frames)},
        )
        results.append(
            {
                "run_id": run_id,
                "symbol": symbol,
                "strategy": STRATEGY_KEY,
                "params": params.to_dict(),
                "gates": gates.to_dict(),
                "metrics": result["metrics"],
                "diagnostics": diagnostics,
                "missing_symbols": missing,
            }
        )
    return results
