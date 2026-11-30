# Strategy

Three rule-based sleeves share the account, each with a fixed weight of the gross budget. The rules are deterministic
and run on the server; the LLM agents research, allocate within clamped bounds, execute approved tickets and review,
but never invent a trade. Sentiment never triggers a trade.

| Sleeve | Weight | Universe | Holding | Source |
|---|---|---|---|---|
| **A: Noise-band momentum** | 25% | QQQ (SPY/IWM on day 1 only) | Intraday, flat by the close | Zarattini, Aziz & Barbon (2025), *Beat the Market* |
| **DIP: RSI(2) dip** | 33% | SPY, IWM, DIA, XLK, XLF, XLE, XLV, XLY, XLP, XLI, XLU, SMH | Overnight, days | Connors RSI(2) |
| **TREND: SMA(200) trend** | 32% | TLT, IEF, GLD, SLV, USO, UUP, EFA, EEM, VNQ, HYG | Overnight, days to weeks | Faber SMA(200) |
| SIP: stocks in play | 10% | Names nominated by the research agent | Intraday | Agent scout + server confirmation |

Symbols are disjoint between sleeves, so two sleeves never fight over one position.

## A: Noise-band momentum (intraday, `backend/app/strategy_noise_band.py`)

For each 30-minute bar, σ is the average absolute move from the open at that time of day over the **previous 14
sessions** (the current session never enters its own σ). The band is `max(open, prior close) × (1+σ)` and
`min(open, prior close) × (1−σ)`.

- Enter long on a close above the upper band, short on a close below the lower band.
- Trailing stop at VWAP or the band, whichever is tighter. Always flat at the session's last bar.
- Trend filter: trade only when ADX > 20. QQQ only from 18 Nov: a 10-year backtest showed the edge on QQQ and
  losses on SPY/IWM/DIA (owner decision, logged in `config/trading.json`).
- Sizing: `floor(prior-day equity × weight / session open)`; never leverage.

## DIP: RSI(2) dip-buying (overnight, `backend/app/daily_strategies.py`)

- Enter when RSI(2) < 10 **and** close > SMA(200) (buy weakness only inside an uptrend).
- Exit when close > SMA(5). One decision per session at the 15:30 ET bar.
- **Market-regime filter** (`backend/app/regime.py`, added 20 Nov): an index is risk-off when close < SMA(50) and
  SMA(20) < SMA(50). If most of SPY/QQQ/IWM are risk-off (or data is missing) DIP takes **no new entries or
  top-ups**; exits are unchanged. Backtest 2001-2026: Sharpe 0.58 → 0.60 and 2022 -2.3% → +0.2%. Hedges and selling
  holdings in risk-off were tested and rejected because they lowered Sharpe (`docs/market-regime.md`).

## TREND: SMA(200) trend (overnight)

- Hold while close > SMA(200); exit on a close below. Equal split of the sleeve budget.

## Sizing shared by DIP and TREND

- Equal split of the sleeve budget, at most **15% of start-of-day equity per name**; held names topped up only when
  below 75% of target.
- Below US$98,000 start-of-day equity, size reverts to 1/N slots (automatic de-risking).

## SIP: stocks in play (10%)

The Market Research Agent nominates up to 2 names pre-open with a bias, a confidence score and a judgement
(`genuine_surprise`, `partially_priced`, …); the Catalyst Skeptic child agent can only lower confidence or drop a pick.
The server then requires confidence ≥ 0.60, relative volume ≥ 1.5 and price confirmation on a completed bar before an
intraday long with a stop at the first-bar low. **No SIP trade fired during the competition**: no pick passed all
gates. Scout picks were still scored after the fact (`data/agent_notes.md`, dashboard Advisor page).

## Calendar rules

- Pre-holiday and final-day flatten: DIP and TREND exit everything and take no entries on 25 Nov (before
  Thanksgiving) and 27 Nov (final half-day, closes 13:00 ET).
- Strategy A entries only in regular hours; the close window (15:42/15:47/15:52 ET, 12:42-12:52 on 27 Nov) flattens
  anything intraday.

## Owner picks (discretionary, labelled `OWNER`)

The owner could add one discretionary trade through config, still subject to every risk check. One was used: ANT
(the Anthropic IPO), US$7,000 cap, bought 19 Nov at $100.83, sold 23 Nov at $88.97 (**-$818**). It was resized from
$10k to $7k because the risk engine's 2% daily-loss limit would otherwise have been exceeded by a stop at $83.

## No-lookahead guarantees

Features use completed bars and prior sessions only; sizing uses prior-day equity. Every strategy change shipped with a
test proving this (`backend/tests/test_backtests.py`, `test_proposals.py`, `test_sleeves.py`, `test_regime.py`).
