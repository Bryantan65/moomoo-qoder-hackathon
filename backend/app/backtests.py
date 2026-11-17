from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from . import market_data, metrics, strategy_noise_band as strat
from .db import session

ENGINE_VERSION = strat.ENGINE_VERSION


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _daily_window(daily: pd.DataFrame, first_ts: int | None, last_ts: int | None) -> pd.DataFrame:
    if daily is None or daily.empty:
        return daily
    if first_ts is None or last_ts is None:
        return daily
    return daily[(daily["ts"] >= first_ts) & (daily["ts"] <= last_ts)]


def _attach_benchmarks(perf: dict, daily: pd.DataFrame, first_ts: int | None, last_ts: int | None, capital: float) -> None:
    window = _daily_window(daily, first_ts, last_ts)
    buy_hold = metrics.buy_and_hold(window, capital) if window is not None else {"available": False}
    matched = metrics.scaled_buy_hold(window, perf.get("exposure") or 0.0, capital) if window is not None else {"available": False}
    perf["buy_hold"] = buy_hold
    perf["benchmarks"] = {
        "buy_hold": buy_hold,
        "cash": {
            "available": True,
            "total_return": 0.0,
            "note": "Cash over the same window: no return and no market risk. Excess return is the strategy's total return.",
        },
        "matched_risk": matched,
    }
    total = perf.get("total_return")
    if buy_hold.get("available") and total is not None:
        perf["excess_vs_buy_hold"] = _safe_diff(total, buy_hold.get("total_return"))
    if matched.get("available") and total is not None:
        perf["excess_vs_matched_risk"] = _safe_diff(total, matched.get("total_return"))


def _safe_diff(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    return a - b


def _persist(
    run_id: str,
    strategy: str,
    symbol: str,
    params: strat.Params,
    result: dict,
    diagnostics: dict,
    config_extra: dict[str, Any] | None = None,
    trade_symbol: str | None = None,
    signals_symbol: str | None = None,
) -> None:
    with session() as conn:
        conn.execute(
            """
            INSERT INTO backtest_runs(id, strategy, symbol, config_json, metrics_json, diagnostics,
                                      data_from, data_to, bars_used, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                run_id,
                strategy,
                symbol,
                json.dumps({**params.to_dict(), **(config_extra or {})}),
                json.dumps(result["metrics"]),
                json.dumps(diagnostics),
                result["diagnostics"]["first_bar"],
                result["diagnostics"]["last_bar"],
                result["diagnostics"]["bars_used"],
                _now(),
            ),
        )
        conn.executemany(
            """
            INSERT INTO backtest_trades(run_id, symbol, side, qty, entry_ts, entry_price,
                                        exit_ts, exit_price, pnl, return_pct, fees, exit_reason)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            [
                (
                    run_id,
                    t.get("symbol", trade_symbol or symbol),
                    t["side"],
                    t["qty"],
                    t["entry_ts"],
                    t["entry_price"],
                    t["exit_ts"],
                    t["exit_price"],
                    t["pnl"],
                    t["return_pct"],
                    t["fees"],
                    t["exit_reason"],
                )
                for t in result["trades"]
            ],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO backtest_equity(run_id, ts, equity) VALUES (?,?,?)",
            [(run_id, ts, equity) for ts, equity in result["equity"]],
        )
        conn.executemany(
            """
            INSERT OR IGNORE INTO signals(strategy, symbol, bar_ts, action, reason, price,
                                          band_upper, band_lower, vwap, sigma, meta_json, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            [
                (
                    strategy,
                    signals_symbol or symbol,
                    s["bar_ts"],
                    s["action"],
                    s["reason"],
                    s["price"],
                    s["band_upper"],
                    s["band_lower"],
                    s["vwap"],
                    s["sigma"],
                    json.dumps({"run_id": run_id, "source": "backtest"}),
                    _now(),
                )
                for s in result["signals"]
            ],
        )


def attach_benchmarks(perf: dict, daily: pd.DataFrame, first_ts: int | None, last_ts: int | None, capital: float) -> None:
    _attach_benchmarks(perf, daily, first_ts, last_ts, capital)


def save_run(
    strategy: str,
    symbol: str,
    params: strat.Params,
    result: dict,
    diagnostics: dict,
    config_extra: dict[str, Any] | None = None,
) -> str:
    run_id = f"bt_{strategy.lower()}_{symbol.lower()}_{params.mode}_{uuid.uuid4().hex[:8]}"
    _persist(run_id, strategy, symbol, params, result, diagnostics, config_extra=config_extra)
    return run_id


def run_single(
    symbol: str,
    params: strat.Params,
    label: str | None = None,
    strategy: str = strat.STRATEGY_KEY,
    vwap_bars: pd.DataFrame | None = None,
    start_ts: int | None = None,
    config_extra: dict[str, Any] | None = None,
    extra_diag: dict[str, Any] | None = None,
) -> dict:
    bars = market_data.load_bars(symbol, "30m")
    if bars.empty:
        raise ValueError(f"no 30m bars for {symbol}; run the importer first")
    daily = market_data.load_bars(symbol, "1d")

    result = strat.run_backtest(bars, params, vwap_bars=vwap_bars, start_ts=start_ts)
    run_id = f"bt_{strategy.lower()}_{symbol.lower()}_{params.mode}_{uuid.uuid4().hex[:8]}"
    perf = result["metrics"]
    diagnostics = dict(result["diagnostics"])
    _attach_benchmarks(
        perf,
        daily,
        diagnostics.get("first_bar"),
        diagnostics.get("last_bar"),
        params.initial_capital,
    )
    diagnostics["label"] = label or f"{symbol} {params.mode}"
    diagnostics["engine_version"] = ENGINE_VERSION
    if extra_diag:
        diagnostics.update(extra_diag)
    _persist(run_id, strategy, symbol, params, result, diagnostics, config_extra=config_extra)
    return {
        "run_id": run_id,
        "symbol": symbol,
        "strategy": strategy,
        "params": params.to_dict(),
        "metrics": perf,
        "diagnostics": diagnostics,
    }


def run_matrix(
    symbols: list[str],
    modes: list[str],
    overrides: dict[str, Any] | None = None,
    strategy: str = strat.STRATEGY_KEY,
) -> list[dict]:
    runs = []
    for mode in modes:
        for symbol in symbols:
            params = strat.Params.from_dict({**(overrides or {}), "mode": mode})
            runs.append(run_single(symbol, params, strategy=strategy))
    return runs


def run_portfolio(symbols: list[str], params: strat.Params, label: str | None = None) -> dict:
    """Equal-capital portfolio: each symbol runs independently at capital/N, equity is summed per bar."""
    if not symbols:
        raise ValueError("no symbols for portfolio")
    share = params.initial_capital / len(symbols)
    per_symbol: dict[str, dict] = {}
    equity_frames: dict[str, pd.Series] = {}
    daily_frames: dict[str, pd.DataFrame] = {}
    trades: list[dict] = []
    exposures: list[float] = []

    for symbol in symbols:
        bars = market_data.load_bars(symbol, "30m")
        if bars.empty:
            raise ValueError(f"no 30m bars for {symbol}; run the importer first")
        sub_params = strat.Params.from_dict({**params.to_dict(), "initial_capital": share})
        result = strat.run_backtest(bars, sub_params)
        if not result["trades"] and "reason" in result["diagnostics"]:
            raise ValueError(f"{symbol}: {result['diagnostics']['reason']}")
        per_symbol[symbol] = {
            "metrics": result["metrics"],
            "diagnostics": result["diagnostics"],
            "params": sub_params.to_dict(),
        }
        equities = [{"ts": ts, "equity": equity} for ts, equity in result["equity"]]
        series = pd.Series({e["ts"]: e["equity"] for e in equities}).sort_index()
        equity_frames[symbol] = series
        for trade in result["trades"]:
            trades.append({**trade, "symbol": symbol})
        if result["metrics"].get("exposure") is not None:
            exposures.append(result["metrics"]["exposure"])
        daily_frames[symbol] = market_data.load_bars(symbol, "1d")

    combined = pd.concat(equity_frames.values(), axis=1).ffill().dropna()
    portfolio_equity = combined.sum(axis=1)
    equity_points = [(int(ts), float(value)) for ts, value in portfolio_equity.items()]

    perf = metrics.performance(equity_points, trades)
    perf["exposure"] = round(sum(exposures) / len(exposures), 4) if exposures else None

    window_start = int(portfolio_equity.index.min())
    window_end = int(portfolio_equity.index.max())
    daily_closes: dict[str, pd.Series] = {}
    for symbol, frame in daily_frames.items():
        if frame is None or frame.empty:
            continue
        window = _daily_window(frame, window_start, window_end)
        if window is None or window.empty:
            continue
        closes = pd.Series(window["close"].to_numpy(), index=window["ts"].to_numpy()).astype(float)
        daily_closes[symbol] = closes / closes.iloc[0]
    benchmark_points: list[tuple[int, float]] = []
    if daily_closes:
        curves = pd.concat(daily_closes.values(), axis=1).ffill().dropna()
        equal_weight = curves.mean(axis=1)
        benchmark_points = [(int(ts), float(params.initial_capital * value)) for ts, value in equal_weight.items()]
    perf["benchmarks"] = {
        "buy_hold": metrics.performance(benchmark_points, []) | {
            "available": bool(benchmark_points),
            "note": "Equal-weight buy & hold of the portfolio constituents, fee-free, rebalanced daily close.",
        },
        "cash": {"available": True, "total_return": 0.0, "note": "Cash over the same window."},
        "matched_risk": metrics.scaled_buy_hold(
            pd.DataFrame({"ts": [t for t, _ in benchmark_points], "close": [v for _, v in benchmark_points]}),
            perf.get("exposure") or 0.0,
            params.initial_capital,
        )
        if benchmark_points
        else {"available": False},
    }
    bh = perf["benchmarks"]["buy_hold"]
    if bh.get("available") and perf.get("total_return") is not None:
        perf["excess_vs_buy_hold"] = perf["total_return"] - bh["total_return"]
    matched = perf["benchmarks"]["matched_risk"]
    if matched.get("available") and perf.get("total_return") is not None:
        perf["excess_vs_matched_risk"] = perf["total_return"] - matched["total_return"]

    run_id = f"bt_a_portfolio_{params.mode}_{uuid.uuid4().hex[:8]}"
    diagnostics = {
        "label": label or f"Portfolio {params.mode}",
        "components": symbols,
        "per_symbol": per_symbol,
        "first_bar": window_start,
        "last_bar": window_end,
        "bars_used": len(equity_points),
        "params": params.to_dict(),
        "cost_model": params.costs().to_dict(),
        "engine_version": ENGINE_VERSION,
        "methodology": "Equal-capital combination of independent per-symbol runs; no cross-symbol hedging.",
        "approximations": [
            "Portfolio equity is the sum of per-symbol equity; capital is split equally at start and never rebalanced.",
            "Exposure is the mean of per-symbol bar exposures.",
            f"Fees and slippage are charged per symbol with {params.costs().label}.",
        ],
        "vwap_source": "30m typical price",
        "partial_sessions": per_symbol[symbols[0]]["diagnostics"].get("partial_sessions", 0),
        "partial_bars_dropped": per_symbol[symbols[0]]["diagnostics"].get("partial_bars_dropped", 0),
    }

    with session() as conn:
        conn.execute(
            """
            INSERT INTO backtest_runs(id, strategy, symbol, config_json, metrics_json, diagnostics,
                                      data_from, data_to, bars_used, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                run_id,
                strat.STRATEGY_KEY,
                "PORTFOLIO",
                json.dumps({**params.to_dict(), "components": symbols}),
                json.dumps(perf),
                json.dumps(diagnostics),
                window_start,
                window_end,
                len(equity_points),
                _now(),
            ),
        )
        conn.executemany(
            """
            INSERT INTO backtest_trades(run_id, symbol, side, qty, entry_ts, entry_price,
                                        exit_ts, exit_price, pnl, return_pct, fees, exit_reason)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            [
                (
                    run_id,
                    t["symbol"],
                    t["side"],
                    t["qty"],
                    t["entry_ts"],
                    t["entry_price"],
                    t["exit_ts"],
                    t["exit_price"],
                    t["pnl"],
                    t["return_pct"],
                    t["fees"],
                    t["exit_reason"],
                )
                for t in trades
            ],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO backtest_equity(run_id, ts, equity) VALUES (?,?,?)",
            [(run_id, ts, equity) for ts, equity in equity_points],
        )
    return {"run_id": run_id, "symbol": "PORTFOLIO", "strategy": strat.STRATEGY_KEY, "params": params.to_dict(), "metrics": perf, "diagnostics": diagnostics}


def _first_fine_session_start(bars30: pd.DataFrame, bars1: pd.DataFrame) -> int:
    fine = pd.to_datetime(bars1["ts"], unit="s", utc=True).dt.tz_convert("America/New_York")
    sessions = fine.dt.date
    counts = sessions.value_counts()
    full = [day for day, n in counts.items() if n >= 300]
    if not full:
        raise ValueError("no complete 1-minute sessions available")
    first = min(full)
    coarse = pd.to_datetime(bars30["ts"], unit="s", utc=True).dt.tz_convert("America/New_York")
    candidates = bars30[coarse.dt.date == first]
    if candidates.empty:
        raise ValueError("1-minute and 30-minute sessions do not overlap")
    return int(candidates["ts"].min())


def run_vwap_comparison(symbol: str, params: strat.Params) -> dict:
    """Same 30-minute signals, two VWAP feeds: coarse 30m typical price vs exact 1-minute VWAP."""
    bars30 = market_data.load_bars(symbol, "30m")
    bars1 = market_data.load_bars(symbol, "1m")
    if bars30.empty:
        raise ValueError(f"no 30m bars for {symbol}")
    if bars1.empty:
        raise ValueError("no 1-minute bars yet; import timeframe 1m first")
    start_ts = _first_fine_session_start(bars30, bars1)
    coarse = run_single(
        symbol,
        params,
        label=f"{symbol} VWAP from 30m bars",
        vwap_bars=None,
        start_ts=start_ts,
        config_extra={"vwap_feed": "30m"},
        extra_diag={"validation": "vwap_precision", "vwap_feed": "30m"},
    )
    fine = run_single(
        symbol,
        params,
        label=f"{symbol} VWAP from 1m bars",
        vwap_bars=bars1,
        start_ts=start_ts,
        config_extra={"vwap_feed": "1m"},
        extra_diag={"validation": "vwap_precision", "vwap_feed": "1m"},
    )
    cm, fm = coarse["metrics"], fine["metrics"]
    comparison = {
        "window_start": start_ts,
        "window_end": coarse["diagnostics"]["last_bar"],
        "sessions": coarse["diagnostics"]["sessions"],
        "return_30m_vwap": cm.get("total_return"),
        "return_1m_vwap": fm.get("total_return"),
        "return_delta": _safe_diff(fm.get("total_return"), cm.get("total_return")),
        "sharpe_30m_vwap": cm.get("sharpe"),
        "sharpe_1m_vwap": fm.get("sharpe"),
        "trades_30m_vwap": cm.get("trades"),
        "trades_1m_vwap": fm.get("trades"),
        "note": (
            "Signal cadence is identical (semi-hourly); only the VWAP used for the trailing stop differs. "
            "Small samples of 1-minute data make this a precision check, not a performance verdict."
        ),
    }
    return {"symbol": symbol, "params": params.to_dict(), "comparison": comparison, "runs": [coarse, fine]}


def _decorate(row: dict) -> dict:
    diag = row.get("diagnostics") or {}
    if diag.get("engine_version"):
        version = int(diag["engine_version"])
    else:
        version = 2 if "partial_sessions" in diag else 1
    row["engine_version"] = version
    expected = ENGINE_VERSION if row["strategy"] == strat.STRATEGY_KEY else 1
    row["legacy"] = bool(version < expected)
    row["superseded_reason"] = (
        None
        if not row["legacy"]
        else "Computed before engine v2 (partial-session filter); kept for audit, excluded from summaries."
    )
    row["validation"] = bool((row.get("config") or {}).get("vwap_feed") or diag.get("validation"))
    return row


def list_runs(limit: int = 50, strategy: str | None = None) -> list[dict]:
    query = (
        "SELECT id, strategy, symbol, config_json, metrics_json, diagnostics, data_from, data_to, bars_used, created_at "
        "FROM backtest_runs"
    )
    params: list[Any] = []
    if strategy:
        query += " WHERE strategy=?"
        params.append(strategy)
    query += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    with session() as conn:
        rows = conn.execute(query, params).fetchall()
    out = []
    for row in rows:
        out.append(
            _decorate(
                {
                    "id": row["id"],
                    "strategy": row["strategy"],
                    "symbol": row["symbol"],
                    "config": json.loads(row["config_json"]),
                    "metrics": json.loads(row["metrics_json"]),
                    "diagnostics": json.loads(row["diagnostics"]),
                    "data_from": row["data_from"],
                    "data_to": row["data_to"],
                    "bars_used": row["bars_used"],
                    "created_at": row["created_at"],
                }
            )
        )
    return out


def get_run(run_id: str) -> dict | None:
    with session() as conn:
        row = conn.execute("SELECT * FROM backtest_runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            return None
        trades = conn.execute(
            "SELECT * FROM backtest_trades WHERE run_id=? ORDER BY entry_ts", (run_id,)
        ).fetchall()
        equity = conn.execute(
            "SELECT ts, equity FROM backtest_equity WHERE run_id=? ORDER BY ts", (run_id,)
        ).fetchall()
    run = _decorate(
        {
            "id": row["id"],
            "strategy": row["strategy"],
            "symbol": row["symbol"],
            "config": json.loads(row["config_json"]),
            "metrics": json.loads(row["metrics_json"]),
            "diagnostics": json.loads(row["diagnostics"]),
            "created_at": row["created_at"],
            "trades": [dict(t) for t in trades],
            "equity": [{"ts": e["ts"], "equity": e["equity"]} for e in equity],
        }
    )
    return run
