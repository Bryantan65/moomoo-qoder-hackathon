# What worked, what failed, and why

Each item names the evidence so it can be checked in `data/`, the dashboard screenshots, or the engineering journal
(`docs/IMPLEMENTATION_LOG.md`).

## What worked

**1. Making money in a falling market with a tiny drawdown.** +0.41% while SPY fell 1.4%, QQQ 1.8% and NVDA 4.1%;
worst EOD drawdown -0.66% against -6.6% for SPY. *Why:* three uncorrelated sleeves, A was allowed to go short, DIP
stopped buying when the regime turned risk-off, and every position was sized from prior-day equity with hard caps.
*Evidence:* `RESULTS.md`, `data/daily_equity.csv`.

**2. Strategy A's QQQ shorts.** +$750.56 over 6 trades: the 19-20 Nov sell-off paid +$368.94 and +$416.73. *Why:* the
noise band only fires on moves larger than the stock's usual intraday noise, and the 10-year backtest had already shown
the edge was on QQQ, so the desk dropped SPY/IWM after day one. *Evidence:* `data/round_trips.csv`,
`data/strategy_a_signals.csv`.

**3. DIP bought the dip and sold the bounce.** XLV, XLP and XLF bought 18-19 Nov, sold 24 Nov: +$405.47. *Why:* RSI(2)
below 10 inside an uptrend, exit on the first close above SMA(5).

**4. The risk engine refused to trade on bad data, including against the desk's own interest.** 10 tickets were
blocked (stale data, buying power, duplicate exits) and none of them was overruled by an agent. *Evidence:*
`RISK_LIMITS.md`, `data/orders.csv`.

**5. Agents could not misbehave with money.** 142 execution-agent sessions placed 33 orders, every one a server-approved
ticket with an idempotency key; zero duplicate orders, zero orders outside a ticket. Real-money order tools are denied
by Qoder tool policy, not by prompt wording. *Evidence:* `agents/01-paper-execution-agent.md`, reconciliation rows in
the decision log.

**6. The learning loop closed, with the owner in control.** On 19 Nov the Desk Advisor flagged, the same evening, that
a QQQ short had been carried overnight at 25.5% of equity (recommendation #1). The owner approved, and it was fixed in
PR #31 the same night. The Advisor also caught that scout scoring was returning no bars (#2, fixed in PR #32). Of 8
recommendations: 4 approved, 1 rejected (#4: cut position size, rejected because capital utilisation is scored), 3 left
pending after trading ended. Approved lessons went into Qoder memory, and later research notes cite them ("Memory
applied: gap-up earnings longs faded … kept confidence conservative"). *Evidence:* `data/advisor_recommendations.csv`,
`data/agent_notes.md`, dashboard Qoder Loop page.

**7. Qoder as the operating system of the desk.** 161 autonomous sessions on cron deployments, a coordinator agent with
a skeptic child agent, 5 skills, 2 memory stores, a nightly "dream" (what-if replay of exits and blocked entries fed to
the Advisor), and a ledger of every session's cost on the dashboard.

## What failed, and what we changed

**1. The one human override lost more than the system ever did.** The owner bought ANT (the Anthropic IPO) on 19 Nov
at $100.83 against the research agent's caution; it fell to $88.97 and was sold on 23 Nov for **-$818**, more than the
whole system's worst drawdown. *Why it happened:* IPO excitement, a manual pick outside the tested strategies.
*What we changed:* owner picks go through config with a hard notional cap sized so the stop could not breach the 2%
daily-loss limit, and an explicit owner exit order (`sell_from`) path so even the exit is logged and executed by the
desk (PR #34). *Lesson for the pitch:* the system made +$1,270; the human cost -$818. Trust the process, gate the human.

**2. A short was held overnight by accident (19 Nov).** The 15:42 close-flatten cover for the QQQ short was blocked:
DIP and TREND had just spent the cash at 15:33, so the buy-to-cover failed `buying_power`, and the 15:45-15:55 retries
failed `data_freshness` because the newest completed 30-minute bar was over 900 s old. *Outcome:* covered the next
morning at a +$369 profit, which was luck, not design. *Fix:* buy-to-cover exempt from the cash check and carry-over
handling (PR #31); the flatten watchdog fetches live last-trade quotes for the close window (Session 38). The 900 s
freshness limit was **not** relaxed. Every close flatten after the fix filled on time.

**3. Day-one placeholder-bar bug (17 Nov).** Proposals read the in-progress 30-minute bar. The kill switch was engaged
within minutes; the fix (completed bars only) shipped and was verified the same day (PR #10). This is why every
strategy change since has a no-lookahead test.

**4. The research agent missed news on a mover (Nvidia CEO reinstatement, 23 Nov).** The scout searched sector news but
not each big pre-market mover's own headlines. *Fix:* research agent v7 adds a movers check: every large pre-market
mover gets its own news search before picks are made.

**5. Weekend credit burn.** A cron of `1-25 * 1-5` fires when **either** day-of-month or day-of-week matches, so
agents ran on the weekend. *Fix:* explicit trading dates in every schedule; the A/B shadow arm (~230 credits/run) was
paused. Documented in `../qoder/README.md` as a reusable gotcha.

**6. Stocks-in-play never traded.** No pick passed confidence ≥ 0.60 + relative volume + price confirmation, and the
picks that came closest (gap-up earnings longs) reversed. The gates did their job; the sleeve's 10% sat idle, which
cost capital utilisation. The Advisor's last lesson (#8) suggests the `partially_priced` judgement was the productive
signal (5 of 6 right), to be tested before changing anything.

**7. Low average utilisation (~35%).** The intraday sleeve is flat most of the day and the overnight sleeves fill only
on signals. We chose not to loosen sizing to raise utilisation (recommendation #4 was to cut size; the owner kept it,
and no limit was raised either).
