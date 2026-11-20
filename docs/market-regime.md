# Market regime detector

Owner request (2026-11-20): "an agent system that constantly reads news and the movement of the market to realise
we are in a bear market", then "if we bought shorts or puts we would have gone on a crazy run", then "go".

## Rule (fixed before the research run, not tuned)

- Index risk-off: close < 50-day average AND 20-day average < 50-day average.
- Market RISK-OFF: a majority of SPY, QQQ, IWM (those with data) are risk-off. No data = UNKNOWN (fails closed).
- Closes: completed prior-session daily closes plus today's newest completed 30m bar. Today's stored daily bar is
  never read: it is imported mid-session (10:01 ET) and corrected the next morning.
- Checked on every execution cycle (`backend/app/regime.py`, `GET /api/regime`, line in the agents' desk brief).

## Effect

While RISK-OFF or UNKNOWN, DIP takes no new entries and no top-ups. Exits are unchanged. TREND and Strategy A are
unchanged. It only reduces new exposure: no shorts, puts or hedges.

## Evidence (`docs/research/regime_backtest.py`, daily closes 2001-03 to 2026-11-19, moomoo forward-adjusted)

DIP replayed on SPY/QQQ/IWM (1/3 each when held), 5bp per unit of turnover, 0.89%/yr fee on inverse-ETF hedges.
RISK-OFF on 22% of days; 208 flips.

| Variant | Ann. | Vol | Sharpe | Max DD | 2001-02 | 2008 | 2022 | 2023-26 |
|---|---|---|---|---|---|---|---|---|
| DIP as live | 2.8% | 5.0% | 0.58 | -13.9% | 1.8% | -0.2% | -2.3% | 24.9% |
| **DIP, no entries in RISK-OFF (built)** | 2.7% | 4.6% | **0.60** | -15.6% | 0.2% | 0.7% | **0.2%** | **26.8%** |
| + 25% SPY hedge in RISK-OFF | 1.9% | 5.7% | 0.36 | -16.7% | 4.6% | 3.3% | 0.6% | 21.8% |
| + 50% SPY hedge in RISK-OFF | 1.0% | 8.4% | 0.17 | -22.3% | 8.6% | 4.6% | 0.8% | 16.8% |
| DIP, sell holdings in RISK-OFF | 2.3% | 4.5% | 0.52 | -17.4% | 0.2% | 0.5% | -0.6% | 24.7% |
| Robustness: SPY < 200-day as the regime, + 25% hedge | 2.2% | 6.0% | 0.40 | -15.9% | 5.3% | 11.5% | -2.5% | 17.7% |
| SPY buy & hold | 8.6% | 19.5% | 0.52 | -56.5% | -28.8% | -47.9% | -18.2% | 96.3% |
| SPY, cash in RISK-OFF | 7.3% | 13.4% | 0.59 | -38.6% | -9.3% | -34.1% | -13.7% | 74.0% |
| SPY, short in RISK-OFF | 4.0% | 19.5% | 0.30 | -52.1% | 6.2% | -30.9% | -12.5% | 48.5% |

Split halves for the built filter: 2001-2013 Sharpe 0.69 → 0.65; 2014-2026 0.52 → 0.59. So it is a modest,
mixed effect, not a big edge. It is kept because it lowers volatility, helped in 2022 and recently, and only ever
reduces exposure.

Not built, with reasons:
- **Shorts / hedges:** lowered Sharpe in every variant and under a second regime definition. They paid off in long
  bears (2001-02, 2008) and cost more in the corrections that snapped back. Even in 2008, shorting SPY in RISK-OFF
  lost 30.9% from the whipsaws.
- **Selling DIP holdings in RISK-OFF:** Sharpe 0.52.
- **Puts:** the order path and risk checks are stock-only. Not buildable and testable before 2026-11-27.

State on 2026-11-19 close: RISK-OFF (SPY, QQQ, IWM all risk-off).
