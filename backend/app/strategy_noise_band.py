from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, time
from typing import Any

import numpy as np
import pandas as pd

from . import costs, market_calendar, metrics

STRATEGY_KEY = "A"
STRATEGY_NAME = "ETF Noise-Band Momentum"
ENGINE_VERSION = 2

DEFAULT_PARAMS = {
    "lookback_sessions": 14,
    "mode": "long_short",          # long_short | long_only
    "sizing": "notional",          # notional | vol_target
    "vol_target": 0.02,
    "max_leverage": 1.0,
    "initial_capital": 100_000.0,
    "cost_model": costs.DEFAULT_COST_MODEL,
    "slippage_per_share": None,    # None keeps the cost model's labelled slippage assumption
    "allow_same_bar_reversal": True,
    # Trend-day filter (owner decision 2026-11-18): new entries only when the symbol's daily ADX, known before
    # the open, is above this level. None disables it (the original paper rules). Exits are never filtered.
    "trend_filter_adx": None,
    "trend_adx_period": 14,
}


@dataclass
class Params:
    lookback_sessions: int = 14
    mode: str = "long_short"
    sizing: str = "notional"
    vol_target: float = 0.02
    max_leverage: float = 1.0
    initial_capital: float = 100_000.0
    cost_model: str = costs.DEFAULT_COST_MODEL
    slippage_per_share: float | None = None
    allow_same_bar_reversal: bool = True
    trend_filter_adx: float | None = None
    trend_adx_period: int = 14

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Params":
        merged = {**DEFAULT_PARAMS, **(data or {})}
        return cls(**{k: merged[k] for k in DEFAULT_PARAMS})

    def to_dict(self) -> dict:
        return asdict(self)

    def costs(self) -> costs.CostModel:
        return costs.with_slippage(costs.get(self.cost_model), self.slippage_per_share)


def live_symbols() -> tuple[str, ...]:
    """Symbols Strategy A trades live: `strategy_a.symbols` from config, else the whole universe. Never outside it."""
    from .config import settings

    configured = (settings.raw.get("strategy_a") or {}).get("symbols")
    if not configured:
        return tuple(settings.universe)
    return tuple(symbol for symbol in configured if symbol in settings.universe)


def live_params() -> Params:
    """Parameters for live proposals and signals: defaults plus `strategy_a` from config/trading.json."""
    from .config import settings

    return Params.from_dict(settings.raw.get("strategy_a"))


def _session_frame(bars: pd.DataFrame) -> pd.DataFrame:
    frame = bars.copy()
    session_ts = pd.to_datetime(frame["ts"], unit="s", utc=True).dt.tz_convert("America/New_York")
    frame["session"] = session_ts.dt.date
    frame["tod"] = session_ts.dt.strftime("%H:%M")
    return frame


def _final_bar_tod(session: date) -> str:
    noon = datetime.combine(session, time(12, 0), tzinfo=market_calendar.NY)
    return market_calendar.session_for(noon).rth_close.strftime("%H:%M")


def intraday_vwap(bars: pd.DataFrame) -> pd.DataFrame:
    """Cumulative session VWAP from the finest available bars (typical price x volume).

    The paper computes VWAP from 1-minute market-hours trades; feeding 1-minute bars
    here reproduces that without changing the 30-minute signal cadence.
    """
    frame = _session_frame(bars)
    typical = (frame["high"] + frame["low"] + frame["close"]) / 3.0
    pv = typical * frame["volume"]
    cum_pv = pv.groupby(frame["session"]).cumsum()
    cum_vol = frame["volume"].groupby(frame["session"]).cumsum()
    frame["vwap_fine"] = np.where(cum_vol > 0, cum_pv / cum_vol.replace(0, np.nan), np.nan)
    return frame[["ts", "session", "vwap_fine"]].sort_values("ts")


def _align_vwap(frame: pd.DataFrame, fine: pd.DataFrame) -> pd.Series:
    left = frame[["ts", "session"]].sort_values("ts")
    merged = pd.merge_asof(left, fine, on="ts", by="session", direction="backward")
    return pd.Series(merged["vwap_fine"].to_numpy(), index=left.index).sort_index()


def prior_session_adx(frame: pd.DataFrame, period: int = 14) -> pd.Series:
    """Wilder ADX of each session's daily high/low/close, shifted one session: the value is known before the open.

    Built from the same complete sessions as the bands. NaN until 2 x period sessions of history exist, so the
    filter fails closed (no entries) while it warms up.
    """
    daily = frame.groupby("session", sort=True).agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
    up = daily["high"].diff()
    down = -daily["low"].diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=daily.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=daily.index)
    prev_close = daily["close"].shift(1)
    true_range = pd.concat(
        [daily["high"] - daily["low"], (daily["high"] - prev_close).abs(), (daily["low"] - prev_close).abs()], axis=1
    ).max(axis=1)
    alpha = 1.0 / period
    atr = true_range.ewm(alpha=alpha, adjust=False).mean()
    plus_di = 100 * plus_dm.ewm(alpha=alpha, adjust=False).mean() / atr.replace(0, np.nan)
    minus_di = 100 * minus_dm.ewm(alpha=alpha, adjust=False).mean() / atr.replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    adx = dx.ewm(alpha=alpha, adjust=False).mean()
    adx.iloc[: 2 * period] = np.nan
    return adx.shift(1)


def entries_allowed(adx_prev: float | None, params: Params) -> bool:
    """Trend-day gate for new entries. Disabled -> always True; enabled -> needs a known ADX above the threshold."""
    if params.trend_filter_adx is None:
        return True
    if adx_prev is None or pd.isna(adx_prev):
        return False
    return float(adx_prev) > float(params.trend_filter_adx)


def build_features(bars: pd.DataFrame, params: Params, vwap_bars: pd.DataFrame | None = None) -> pd.DataFrame:
    """Adds noise bands, VWAP and session context to 30-minute regular-hours bars.

    Definitions follow Zarattini, Aziz & Barbon (2025):
      move(t-i, HH:MM) = |Close(t-i,HH:MM) / Open(t-i,09:30) - 1|
      sigma(t,HH:MM)   = mean of move over the previous `lookback` sessions
      Upper = max(Open_t, Close_{t-1,16:00}) * (1 + sigma)
      Lower = min(Open_t, Close_{t-1,16:00}) * (1 - sigma)
    """
    if bars.empty:
        return bars.copy()

    frame = _session_frame(bars)

    # moomoo history has occasional partial sessions (half days, data gaps). Bands and
    # session-open sizing assume a full 09:30-16:00 session, so keep only complete ones,
    # retaining the newest session in case it is still in progress.
    counts = frame.groupby("session")["ts"].size()
    expected = int(counts.mode().iloc[0])
    last_session = frame["session"].max()
    keep = counts[counts == expected].index
    # A short newest session is kept only if it began at the open (still in progress);
    # a session starting mid-day is a data gap and is dropped like other partials.
    starts_at_open = frame.loc[frame["session"] == last_session, "tod"].min() == "10:00"
    if int(counts.loc[last_session]) != expected and starts_at_open:
        keep = keep.append(pd.Index([last_session]))
    dropped = int((~frame["session"].isin(keep)).sum())
    frame = frame[frame["session"].isin(keep)].copy()
    partial_sessions = int(len(counts) - len(keep))

    grouped = frame.groupby("session", sort=True)
    frame["session_open"] = grouped["open"].transform("first")
    frame["session_close"] = grouped["close"].transform("last")
    # The final bar is the one labelled at the calendar's 16:00 close (13:00 on early
    # closes). Counting bars instead would mark the newest bar of a session that is
    # still in progress as final and force an intraday exit signal on every run.
    final_tods = {session: _final_bar_tod(session) for session in frame["session"].unique()}
    frame["is_last_bar"] = [tod == final_tods[session] for session, tod in zip(frame["session"], frame["tod"])]

    prev_close = grouped["session_close"].last().shift(1)
    frame["prev_session_close"] = frame["session"].map(prev_close)

    frame["abs_move"] = (frame["close"] / frame["session_open"] - 1).abs()

    pivot = frame.pivot_table(index="session", columns="tod", values="abs_move", aggfunc="mean")
    sigma_table = pivot.shift(1).rolling(params.lookback_sessions, min_periods=params.lookback_sessions).mean()
    sigma_long = sigma_table.stack().rename("sigma").reset_index()
    frame = frame.merge(sigma_long, on=["session", "tod"], how="left")

    upper_base = np.maximum(frame["session_open"], frame["prev_session_close"].fillna(frame["session_open"]))
    lower_base = np.minimum(frame["session_open"], frame["prev_session_close"].fillna(frame["session_open"]))
    frame["band_upper"] = upper_base * (1 + frame["sigma"])
    frame["band_lower"] = lower_base * (1 - frame["sigma"])

    typical = (frame["high"] + frame["low"] + frame["close"]) / 3.0
    pv = typical * frame["volume"]
    cum_pv = pv.groupby(frame["session"]).cumsum()
    cum_vol = frame["volume"].groupby(frame["session"]).cumsum()
    vwap = np.where(cum_vol > 0, cum_pv / cum_vol.replace(0, np.nan), np.nan)
    frame["vwap"] = pd.Series(vwap, index=frame.index).ffill()
    missing_vwap = frame["vwap"].isna()
    if missing_vwap.any():
        fallback = frame.groupby("session")["close"].transform("mean")
        frame.loc[missing_vwap, "vwap"] = fallback[missing_vwap]

    frame["adx_prev"] = frame["session"].map(prior_session_adx(frame, params.trend_adx_period))

    daily_ret = grouped["session_close"].last().pct_change()
    daily_vol = daily_ret.shift(1).rolling(params.lookback_sessions, min_periods=params.lookback_sessions).std(ddof=1)
    frame["session_vol"] = frame["session"].map(daily_vol)

    vwap_source = "30m typical price"
    if vwap_bars is not None and not vwap_bars.empty:
        fine = intraday_vwap(vwap_bars)
        aligned = _align_vwap(frame, fine)
        frame["vwap"] = aligned.combine_first(frame["vwap"])
        vwap_source = f"{_bars_label(vwap_bars)} typical price"

    # DataFrame.merge drops attrs, so attach the diagnostics last.
    frame.attrs["partial_sessions"] = partial_sessions
    frame.attrs["partial_bars_dropped"] = dropped
    frame.attrs["vwap_source"] = vwap_source
    return frame


def _bars_label(bars: pd.DataFrame) -> str:
    if len(bars) < 2:
        return "unknown"
    step = int(np.median(np.diff(np.sort(bars["ts"].to_numpy()))))
    return {60: "1m", 300: "5m", 900: "15m", 1800: "30m"}.get(step, f"{step}s")


def _size_for_day(params: Params, equity_prev: float, session_open: float, session_vol: float | None) -> float:
    if session_open <= 0 or equity_prev <= 0:
        return 0.0
    multiplier = 1.0
    if params.sizing == "vol_target" and session_vol and session_vol > 0:
        multiplier = min(params.max_leverage, params.vol_target / float(session_vol))
    multiplier = min(multiplier, params.max_leverage)
    return float(np.floor(equity_prev * multiplier / session_open))


def decide_bar(
    *,
    close: float,
    band_upper: float,
    band_lower: float,
    vwap: float,
    is_last_bar: bool,
    position: float,
    qty_for_day: float,
    mode: str,
    allow_same_bar_reversal: bool,
    allow_entries: bool = True,
) -> list[dict]:
    """Every rule the backtest applies on one 30-minute bar, in evaluation order.

    The backtest loop and the live proposal builder both call this function so a proposal cannot drift
    from the tested rules: forced close on the last bar, trailing stop at max(band, VWAP) for longs and
    min(band, VWAP) for shorts, optional same-bar reversal, then a fresh entry when flat.
    `allow_entries=False` (trend filter) drops entries and reversals but never an exit.
    """
    actions = _rule_actions(
        close=close, band_upper=band_upper, band_lower=band_lower, vwap=vwap, is_last_bar=is_last_bar,
        position=position, qty_for_day=qty_for_day, mode=mode, allow_same_bar_reversal=allow_same_bar_reversal,
    )
    if allow_entries:
        return actions
    return [action for action in actions if action["action"].startswith("exit")]


def _rule_actions(
    *,
    close: float,
    band_upper: float,
    band_lower: float,
    vwap: float,
    is_last_bar: bool,
    position: float,
    qty_for_day: float,
    mode: str,
    allow_same_bar_reversal: bool,
) -> list[dict]:
    if is_last_bar:
        if position > 0:
            return [{"action": "exit_long", "reason": "session_close"}]
        if position < 0:
            return [{"action": "exit_short", "reason": "session_close"}]
        return []
    if position > 0:
        if close < max(band_upper, vwap):
            actions = [{"action": "exit_long", "reason": "trailing_stop"}]
            if allow_same_bar_reversal and mode == "long_short" and close < band_lower:
                actions.append({"action": "enter_short", "reason": "cross_below_lower_band", "qty": qty_for_day})
            return actions
        return []
    if position < 0:
        if close > min(band_lower, vwap):
            actions = [{"action": "exit_short", "reason": "trailing_stop"}]
            if allow_same_bar_reversal and mode == "long_short" and close > band_upper:
                actions.append({"action": "enter_long", "reason": "cross_above_upper_band", "qty": qty_for_day})
            return actions
        return []
    if close > band_upper:
        return [{"action": "enter_long", "reason": "cross_above_upper_band", "qty": qty_for_day}]
    if close < band_lower and mode == "long_short":
        return [{"action": "enter_short", "reason": "cross_below_lower_band", "qty": qty_for_day}]
    return []


def run_backtest(
    bars: pd.DataFrame,
    params: Params,
    vwap_bars: pd.DataFrame | None = None,
    start_ts: int | None = None,
) -> dict:
    full_frame = build_features(bars, params, vwap_bars=vwap_bars)
    total_sessions = int(full_frame["session"].nunique()) if not full_frame.empty else 0
    frame = full_frame[full_frame["sigma"].notna()]
    if start_ts is not None:
        frame = frame[frame["ts"] >= start_ts]
    frame = frame.reset_index(drop=True)
    if frame.empty:
        return {"signals": [], "trades": [], "equity": [], "diagnostics": {"reason": "insufficient history for bands"}}

    cash = params.initial_capital
    position = 0.0
    side: str | None = None
    entry_price = 0.0
    entry_ts = 0
    entry_fees = 0.0
    day_start_equity: dict = {}
    day_qty: dict = {}
    trades: list[dict] = []
    signals: list[dict] = []
    equity_points: list[tuple[int, float]] = []
    position_bars = 0

    cost = params.costs()

    def fees_for(qty: float, price: float, is_buy: bool) -> float:
        return cost.fees(qty, price, is_buy)

    def fill(price: float, is_buy: bool) -> float:
        return cost.fill_price(price, is_buy)

    for row in frame.itertuples(index=False):
        session = row.session
        if session not in day_start_equity:
            day_start_equity[session] = cash + position * row.session_open
            day_qty[session] = _size_for_day(params, day_start_equity[session], row.session_open, row.session_vol)

        upper, lower, vwap = row.band_upper, row.band_lower, row.vwap
        close = row.close

        def close_position(ts: int, price: float, reason: str) -> None:
            nonlocal cash, position, side, entry_price, entry_ts, entry_fees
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
                    "exit_ts": ts,
                    "exit_price": round(price, 4),
                    "pnl": round(pnl, 2),
                    "return_pct": ret,
                    "fees": round(entry_fees + exit_fee, 4),
                    "exit_reason": reason,
                }
            )
            signals.append(
                {
                    "bar_ts": ts,
                    "action": f"exit_{side}",
                    "reason": reason,
                    "price": round(price, 4),
                    "band_upper": round(upper, 4),
                    "band_lower": round(lower, 4),
                    "vwap": round(vwap, 4),
                    "sigma": round(row.sigma, 6),
                }
            )
            position = 0.0
            side = None
            entry_price = 0.0
            entry_fees = 0.0

        def open_position(new_side: str, ts: int, price: float, reason: str) -> None:
            nonlocal cash, position, side, entry_price, entry_ts, entry_fees
            qty = day_qty.get(session, 0.0)
            if qty <= 0:
                return
            price_filled = fill(price, new_side == "long")
            fee = fees_for(qty, price_filled, new_side == "long")
            if new_side == "long":
                cash -= qty * price_filled + fee
            else:
                cash += qty * price_filled - fee
            position = qty if new_side == "long" else -qty
            side = new_side
            entry_price = price_filled
            entry_ts = ts
            entry_fees = fee
            signals.append(
                {
                    "bar_ts": ts,
                    "action": f"enter_{new_side}",
                    "reason": reason,
                    "price": round(price_filled, 4),
                    "band_upper": round(upper, 4),
                    "band_lower": round(lower, 4),
                    "vwap": round(vwap, 4),
                    "sigma": round(row.sigma, 6),
                }
            )

        # Forced exit at the session close, trailing stops and entries all come from decide_bar so the
        # live proposal path cannot diverge from these tested rules.
        for action in decide_bar(
            close=close,
            band_upper=upper,
            band_lower=lower,
            vwap=vwap,
            is_last_bar=bool(row.is_last_bar),
            position=position,
            qty_for_day=day_qty.get(session, 0.0),
            mode=params.mode,
            allow_same_bar_reversal=params.allow_same_bar_reversal,
            allow_entries=entries_allowed(row.adx_prev, params),
        ):
            if action["action"] in {"exit_long", "exit_short"}:
                close_position(row.ts, close, action["reason"])
            elif action["action"] == "enter_long":
                open_position("long", row.ts, close, action["reason"])
            else:
                open_position("short", row.ts, close, action["reason"])

        if position != 0:
            position_bars += 1
        equity = cash + (position * close if position != 0 else 0.0)
        equity_points.append((int(row.ts), float(equity)))

    # Flush any position left open because the last bar belonged to an incomplete session.
    if side is not None and position != 0:
        last = frame.iloc[-1]
        close_position(int(last.ts), float(last.close), "session_close")

    perf = metrics.performance(equity_points, trades)
    total_bars = len(frame)
    perf["exposure"] = round(position_bars / total_bars, 4) if total_bars else None
    perf["signals"] = len(signals)
    diagnostics = {
        "bars_used": total_bars,
        "sessions": int(frame["session"].nunique()),
        "first_bar": int(frame["ts"].iloc[0]),
        "last_bar": int(frame["ts"].iloc[-1]),
        "warmup_sessions_dropped": max(total_sessions - int(frame["session"].nunique()), 0),
        "partial_sessions": full_frame.attrs.get("partial_sessions", 0),
        "partial_bars_dropped": full_frame.attrs.get("partial_bars_dropped", 0),
        "vwap_source": full_frame.attrs.get("vwap_source", "30m typical price"),
        "engine_version": ENGINE_VERSION,
        "params": params.to_dict(),
        "cost_model": params.costs().to_dict(),
        "methodology": (
            "Zarattini, Aziz & Barbon (2025) intraday momentum: 14-session time-of-day volatility bands, "
            "overnight-gap-adjusted boundaries, semi-hourly evaluation, trailing stop at max(band, VWAP) for longs "
            "and min(band, VWAP) for shorts, flat at the session close."
        ),
        "approximations": [
            f"VWAP is built from {full_frame.attrs.get('vwap_source', '30m typical price')} (typical price x volume), not tick data.",
            f"Signals fill at the evaluation bar close plus ${params.costs().slippage_per_share:.4f}/share slippage "
            "(research assumption, not a broker fee); no queue simulation.",
            f"Fees: {params.costs().label}. SEC fee is charged on sells at "
            f"{params.costs().sec_fee_rate} x notional (min ${params.costs().sec_fee_min:.2f}).",
        ],
    }
    return {"signals": signals, "trades": trades, "equity": equity_points, "metrics": perf, "diagnostics": diagnostics}


def latest_snapshot(bars: pd.DataFrame, params: Params, symbol: str, as_of: datetime | None = None) -> dict:
    """Current band state and most recent bar decision, for live/shadow monitoring.

    ``as_of`` drops bars timestamped after it (60 s clock tolerance). moomoo emits a
    zero-volume placeholder for the next 30-minute slot while that slot has not
    opened; without the cutoff it would become the "latest" bar.
    """
    if as_of is not None and not bars.empty:
        bars = bars[bars["ts"] <= int(as_of.timestamp()) + 60]
    frame = build_features(bars, params)
    frame = frame[frame["sigma"].notna()]
    if frame.empty:
        return {"symbol": symbol, "status": "warming_up", "required_sessions": params.lookback_sessions}
    last = frame.iloc[-1]
    close = float(last["close"])
    upper, lower = float(last["band_upper"]), float(last["band_lower"])
    location = "above_band" if close > upper else "below_band" if close < lower else "inside_band"
    # The methodology is flat at the session close, so a completed session implies no position.
    implied = "flat" if bool(last["is_last_bar"]) else (
        "long" if location == "above_band" else "short" if location == "below_band" and params.mode == "long_short" else "flat"
    )
    return {
        "symbol": symbol,
        "status": "ready",
        "ts": int(last["ts"]),
        "session": str(last["session"]),
        "tod": last["tod"],
        "close": close,
        "band_upper": round(upper, 4),
        "band_lower": round(lower, 4),
        "vwap": round(float(last["vwap"]), 4),
        "sigma": round(float(last["sigma"]), 6),
        "location": location,
        "long_stop": round(max(upper, float(last["vwap"])), 4),
        "short_stop": round(min(lower, float(last["vwap"])), 4),
        "implied_signal": implied,
        "is_last_bar": bool(last["is_last_bar"]),
        "adx_prev": None if pd.isna(last["adx_prev"]) else round(float(last["adx_prev"]), 2),
        "entries_allowed": entries_allowed(last["adx_prev"], params),
    }
