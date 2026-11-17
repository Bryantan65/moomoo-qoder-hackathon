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
| Costs | $0.0035/share commission on entry and exit + $0.001/share slippage each way |
| Fill | Evaluation-bar close, adjusted by slippage |

VWAP is cumulative within the session from typical price × volume. The dashboard shows bands, VWAP, σ and the implied
signal from the newest stored bar.

## Variants under test

- `long_short` — the paper's original long/short structure.
- `long_only` — ETF long bias; isolates whether shorts add or subtract value.
- Per-symbol runs for **SPY, QQQ and IWM independently**. No symbol is assumed superior; conclusions require the actual runs.
- Volatility-target sizing exists in the code (`sizing = "vol_target"`) but the 4×-leverage variant from the paper is
  excluded because this desk does not use leverage.

## First real results (2025-09-11 → 2026-11-16, 264 traded sessions)

No leverage, paper costs, buy & hold fee-free over the same window. Full table and interpretation live in
`docs/IMPLEMENTATION_LOG.md`; the dashboard reads the same persisted runs.

| Symbol | Mode | Total | Sharpe | Max DD | Trades | Buy & hold |
| --- | --- | --- | --- | --- | --- | --- |
| SPY | long_short | +1.65% | 0.29 | −4.53% | 260 | +10.57% |
| QQQ | long_short | +6.23% | 0.73 | −5.53% | 268 | +9.25% |
| IWM | long_short | +5.33% | 0.64 | −10.51% | 266 | +11.85% |
| SPY | long_only | −1.48% | −0.42 | −2.26% | 119 | +10.57% |
| QQQ | long_only | −0.27% | −0.03 | −4.76% | 122 | +9.25% |
| IWM | long_only | −0.81% | −0.13 | −6.44% | 125 | +11.85% |

Every run trails buy & hold on this sample. QQQ long_short is the strongest variant. Treat this as a measured result,
not a final verdict: the published paper uses a 2016–2023 sample with leverage, and this desk uses none.

## Validation (2026-11-17, engine v2)

Benchmarks are attached to every v2 run over the identical-date daily window: **buy & hold** (fee-free),
**cash** (0%, no risk), and **matched risk** (buy & hold scaled to the strategy's mean bar exposure).

| Run | Total | Sharpe | Max DD | Buy & hold | Matched risk |
| --- | --- | --- | --- | --- | --- |
| SPY long_short | +1.65% | 0.29 | −4.53% | +10.57% | +3.13% |
| QQQ long_short | +6.23% | 0.73 | −5.53% | +9.25% | +2.97% |
| IWM long_short | +5.33% | 0.64 | −10.51% | +11.85% | +3.68% |
| **Portfolio (equal ⅓ capital)** | **+4.40%** | **0.68** | **−4.18%** | **+10.56%** | **+3.20%** |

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
- Commission $0.0035/share and slippage $0.001/share follow the paper; moomoo's actual paper fills may differ.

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
