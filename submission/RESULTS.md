# Results

Source: broker-verified read-only sync of paper account `5829922` (`data/daily_equity.csv`) and broker fills
(`data/fills.csv`). Start US$100,000.00 on 17 Nov 2026.

## Headline

| Metric | Value |
|---|---|
| Final NLV (27 Nov close, all cash) | **US$100,410.02** |
| Return | **+0.41%** |
| Sharpe, daily EOD NLV, no risk-free rate | **0.156** per day · **2.47** annualised (×√252) |
| Max drawdown | **-0.66%** on EOD NLV · -0.86% on intraday snapshots |
| Capital utilisation | **~35%** average gross deployed during regular hours · 90% peak |
| Fills / completed round trips | 35 / 20 (44 desk tickets: 33 filled, 10 blocked by risk checks, 1 failed) |
| Qoder | 161 agent sessions · 2,948 credits |

## Daily EOD NLV

| Session | EOD NLV | Day | Cumulative | Gross deployed at close |
|---|---|---|---|---|
| Mon 17 Nov | 99,905.32 | -0.09% | -0.09% | $0 |
| Tue 18 Nov | 99,888.58 | -0.02% | -0.11% | $16,691 |
| Wed 19 Nov | 99,545.14 | -0.34% | -0.45% | $90,130 |
| Thu 20 Nov | 99,617.68 | +0.07% | -0.38% | $64,582 |
| Mon 23 Nov | 99,340.29 | -0.28% | -0.66% | $58,167 |
| Tue 24 Nov | 99,920.00 | +0.58% | -0.08% | $34,893 |
| Wed 25 Nov | 100,410.02 | +0.49% | +0.41% | $0 (pre-holiday flatten) |
| Fri 27 Nov | 100,410.02 | 0.00% | +0.41% | $0 (no setups on the half-day) |

Thanksgiving (26 Nov) is excluded: the market was closed.

## P&L by strategy (closed round trips, `data/round_trips.csv`)

| Strategy | Round trips | Winners | P&L |
|---|---|---|---|
| A: QQQ noise-band (intraday shorts) | 6 | 3 | **+$750.56** |
| DIP: RSI(2) sector dips | 7 | 4 | **+$405.47** |
| TREND: SMA(200) | 5 | 2 | **+$114.32** |
| **System total** | **18** | **9** | **+$1,270.35** |
| OWNER: discretionary ANT pick | 1 | 0 | **-$818.41** |
| Day-one connectivity smoke test (1 SPY) | 1 | 0 | -$0.84 |
| **All closed trades** | 20 | 9 | **+$451.10** |

The paper API reports no per-fill fee; NLV includes fees ($0.99 platform fee per order plus sell-side TAF), so NLV
rose $410.02 against $451.10 of closed-trade P&L.

Biggest winners: A short QQQ 19→20 Nov (+$368.94) and 20 Nov (+$416.73); DIP XLV (+$269.81 across two lots).
Biggest losers: OWNER ANT (-$818.41); TREND VNQ (-$50.31); A short QQQ on day one (-$40.77).

## Against the market (17 Nov open → 27 Nov close, buy and hold)

| | Return | Sharpe (ann.) | Max drawdown |
|---|---|---|---|
| **This desk** | **+0.41%** | **2.47** | **-0.66%** |
| SPY | -1.36% | -0.93 | -6.58% |
| QQQ | -1.82% | -0.71 | -8.23% |
| NVDA | -4.08% | 0.21 | -19.99% |

## Qoder agent activity (`data/qoder_sessions.csv`)

| Agent | Sessions | Credits |
|---|---|---|
| Paper Execution Agent | 142 | 1,843 |
| Market Research Agent (+ Catalyst Skeptic child) | 11 | 793 |
| Market Research shadow (A/B, no memory) | 1 | 231 |
| Desk Advisor | 5 | 62 |
| Market Intelligence Agent (early prototype) | 2 | 19 |
| **Total** | **161** | **2,948** |

## Where every decision is logged

- `data/decision_log.csv`: 242 rows, chronological: signal runs, every ticket and its outcome, risk denials,
  allocator proposals, stocks-in-play picks, Advisor recommendations and owner decisions.
- `data/strategy_a_signals.csv`: every Strategy A bar evaluation (282) with band, VWAP and action.
- `data/agent_notes.md`: what each agent wrote after each run, including where it applied a lesson from memory.
- `data/advisor_recommendations.csv`: the Advisor's 8 recommendations and the owner's approve/reject decisions.
