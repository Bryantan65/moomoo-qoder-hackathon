# Strategy A — ETF Noise-Band Momentum

Implementation: `backend/app/strategy_noise_band.py`. Source: Zarattini, Aziz & Barbon (2025), *Beat the Market*
(`reference/beat-the-market.pdf`, extracted text in `reference/beat-the-market.txt`).

## Published methodology (as implemented)

For each 30-minute bar at time-of-day `HH:MM` of session `t`:

```
move(t-i, HH:MM) = | Close(t-i, HH:MM) / Open(t-i, 09:30) - 1 |
sigma(t, HH:MM)  = mean( move(t-1..t-14, HH:MM) )            # previous 14 sessions only
Upper(t)         = max( Open(t), Close(t-1, 16:00) ) * (1 + sigma)
Lower(t)         = min( Open(t), Close(t-1, 16:00) ) * (1 - sigma)
```

- Sessions are US regular hours in `America/New_York` (09:30–16:00). Bars are 30-minute bars, 13 per session.
- The band base is gap-adjusted: the prior session's 16:00 close replaces the open for the max/min when the market gapped.
- σ is recomputed per time-of-day from the **previous** 14 sessions. The current session never enters its own σ.

## Data contract (moomoo `history-kline`, `--extended-time 0`)

- The API stamps every bar with `time_key` (ms epoch) plus a `date` int. The parser prefers `time_key`.
- 30-minute bars are **bar-end** labelled in `America/New_York`: 10:00, 10:30 … 15:30, 16:00, 13 per session. The
  10:00 bar's open is the 09:30 open; the 16:00 bar's close is the official close.
- Daily bars are stamped 00:00 New York by the API and are re-labelled to 16:00 by the importer.
- Only full 13-bar sessions enter σ and trading. half-days and gap days (e.g. 2026-03-04, which only carries
  13:30–16:00) are dropped and counted in `diagnostics.partial_sessions`. A newest session that started at the open is
  kept so an in-progress day can still be scored live.
- Buying power is never assumed: sizing uses `floor(equity_at_session_open / session_open)`.

## Trading rules

| Event | Rule |
| --- | --- |
| Entry long | Close > Upper band, at an evaluation bar that is not the session's last bar |
| Entry short | Close < Lower band when `mode = long_short` |
| Long trailing stop | Close < max(Upper, VWAP) |
| Short trailing stop | Close > min(Lower, VWAP) |
| Forced exit | The session's last bar always flattens the position at its close |
| Reversal | Optional, same bar, only in `long_short` (`allow_same_bar_reversal`, default true) |
| Sizing | `floor(equity_previous_day / session_open)` shares; ≤100% notional, no leverage |
| Costs | Parameterized cost model; default = moomoo US retail fees + $0.001/share slippage assumption (see below) |
| Fill | Evaluation-bar close, adjusted by slippage |

### Cost model

`backend/app/costs.py` holds the fee model; every run stores the resolved model in `diagnostics.cost_model`.

| Model | Composition | Status |
| --- | --- | --- |
| `moomoo_us_retail_2026_10` (default) | $0 commission, $0 platform fee, SEC fee 0.0000206 × notional on sells (min $0.01), TAF $0.00/share sells, CAT $0.000003/share, + $0.001/share slippage | Broker fees confirmed against the moomoo US fee schedule (updated 2026-10-01); slippage is an assumption |
| `moomoo_paper_competition_2026_11` | $0.99 platform fee per order, $0 commission, TAF 0.000166/share on sells (capped $8.30), no SEC fee, no CAT, + $0.001/share slippage | Selectable per run (`params.cost_model`); the schedule published for moomoo's US paper competitions. The Qoder event post has no fee table, so this is the closest evidenced rule — `DECISIONS.md` §5, question Q7 |
| `paper_v2_legacy` | $0.0035/share commission both ways + $0.001/share slippage | Reproduces the pre-parameterisation matrix |

Because the SEC fee is ad valorem, the evidenced schedule costs **more** than the old assumption for expensive ETFs
(≈$0.0152/share on a $740 SPY sell versus $0.0035) and **less** for cheap ones (≈$0.0049/share on a $240 IWM sell).

Charging the paper-competition model instead costs mostly through the flat $0.99 per order: 736 portfolio trades raise
fees from $514 to $1,467 and lower the equal-capital portfolio from +5.62% (Sharpe 0.88) to +4.68% (0.74). Single-symbol
returns move by less than 0.05 pp. Until Q7 is answered, reported net performance uses the retail schedule and the
sensitivity is disclosed rather than blended.

VWAP is cumulative within the session from typical price × volume. The dashboard shows bands, VWAP, σ and the implied
signal from the newest stored bar.

## Variants under test

- `long_short` — the paper's original long/short structure.
- `long_only` — ETF long bias; isolates whether shorts add or subtract value.
- Per-symbol runs for **SPY, QQQ and IWM independently**. No symbol is assumed superior; conclusions require the actual runs.
- Volatility-target sizing exists in the code (`sizing = "vol_target"`) but the 4×-leverage variant from the paper is
  excluded because this desk does not use leverage.

## Results (2025-09-11 → 2026-11-16, 264 traded sessions)

No leverage, moomoo retail fees (default cost model), buy & hold fee-free over the same window. Full table and
interpretation live in `docs/IMPLEMENTATION_LOG.md`; the dashboard reads the same persisted runs. The prior matrix
(`paper_v2_legacy`) is retained in the journal and its returns are given in Delta.

| Symbol | Mode | Total | Sharpe | Max DD | Trades | Fees | Buy & hold | Delta vs legacy |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SPY | long_short | +1.36% | 0.24 | −4.73% | 260 | $536 | +10.57% | −0.29 pp |
| QQQ | long_short | +5.97% | 0.71 | −5.59% | 268 | $560 | +9.25% | −0.26 pp |
| IWM | long_short | +5.47% | 0.66 | −10.45% | 266 | $574 | +11.85% | +0.14 pp |
| SPY | long_only | −1.61% | −0.46 | −2.29% | 119 | $243 | +10.57% | −0.13 pp |
| QQQ | long_only | −0.40% | −0.06 | −4.78% | 122 | $251 | +9.25% | −0.13 pp |
| IWM | long_only | −0.75% | −0.12 | −6.42% | 125 | $259 | +11.85% | +0.06 pp |

Every run trails buy & hold on this sample. QQQ long_short is the strongest variant. Treat this as a measured result,
not a final verdict: the published paper uses a 2016–2023 sample with leverage, and this desk uses none.

## Validation (2026-11-17, engine v2)

Benchmarks are attached to every v2 run over the identical-date daily window: **buy & hold** (fee-free),
**cash** (0%, no risk), and **matched risk** (buy & hold scaled to the strategy's mean bar exposure).

| Run | Total | Sharpe | Max DD | Buy & hold | Matched risk |
| --- | --- | --- | --- | --- | --- |
| SPY long_short | +1.36% | 0.24 | −4.73% | +10.57% | +3.13% |
| QQQ long_short | +5.97% | 0.71 | −5.59% | +9.25% | +2.97% |
| IWM long_short | +5.47% | 0.66 | −10.45% | +11.85% | +3.68% |
| **Portfolio (equal ⅓ capital)** | **+4.26%** | **0.66** | **−4.26%** | **+10.56%** | **+3.20%** |

- Long/short beats long-only consistently on all three symbols; the short leg carries the edge in this sample.
- The portfolio earns about +1.2 points over matched risk but still trails plain buy & hold. That is the honest verdict.
- Parameters were not tuned after seeing these results. Every change since the first matrix is accounting (benchmarks,
  partial-session filter), not signal logic; v1 runs remain in the journal, flagged `legacy` and excluded from summaries.
- **1-minute VWAP precision check: blocked.** The endpoint (`POST /api/validation/vwap`) needs 1-minute bars, which need
  an authenticated `history-kline` call. The CLI is logged out (`token.status = not logged_in`), so the API returns 409
  with the reason. Runs are tagged `validation` and excluded from comparisons when they exist.
- **Short-selling capability: unconfirmed.** Structural account checks pass (5829922 visible, competition, not 5825020),
  but funds/permission reads return HTTP 403 with the quote-only token, and no field exposes a short-locate flag. The
  backtests assume ETF shorts fill at the modelled costs; this is an assumption, not a verified account capability.

## No-lookahead guarantees

1. `sigma_table = pivot.shift(1).rolling(14)` — current session excluded.
2. Sizing uses equity at the start of the session (prior equity), not end-of-day lookahead.
3. Entry requires `not is_last_bar`; last-bar logic only flattens.
4. Tests:
   - `test_sigma_never_uses_current_or_future_sessions` mutates the last session's prices ×1.5 and asserts the σ series is
     unchanged.
   - `test_gap_adjusted_band_formula` recomputes every band from the stored columns.
   - `test_backtest_is_flat_every_session_and_never_levered` asserts no trade crosses a session boundary and sizing stays
     within prior equity.
   - `test_long_only_never_shorts` asserts the mode excludes short trades.

## Known approximations

- VWAP from 30-minute bars, not 1-minute prints. Import 1-minute data and extend `build_features` for an exact match.
- Stops trigger on bar close, not intrabar. A 1-minute replay would tighten execution realism.
- No queue simulation; fills assume the full size at close ± $0.001.
- No borrow fees or short-locate costs; the paper's ETF shorts are assumed available.
- No leverage and no volatility targeting in the competition variant.
- Fees follow the moomoo US retail schedule (see the cost model table); whether paper fills are charged the same is
  unconfirmed (DECISIONS.md Q2). Slippage ($0.001/share) is an assumption and understates impact on a $740 ETF.
- Short borrow is assumed free; no locate or hard-to-borrow fees. This is unconfirmed for the paper account.

## Reproducing a run

```bash
curl -X POST http://127.0.0.1:8000/api/data/import          # requires OAuth
curl -X POST http://127.0.0.1:8000/api/backtests/run \
  -H 'Content-Type: application/json' \
  -d '{"symbols":["SPY","QQQ","IWM"],"modes":["long_short","long_only"]}'
curl http://127.0.0.1:8000/api/backtests
```

Runs persist trades, equity and per-bar signals in SQLite. The dashboard shows metrics against a fee-free buy-and-hold
benchmark over the identical date window.
