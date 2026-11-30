# Brief for Qoder: build the presentation deck and the demo video

Paste this whole file into Qoder. Every number below is final and verified; do not invent or round differently.
Source files for detail are in this folder (`RESULTS.md`, `STRATEGY.md`, `RISK_LIMITS.md`,
`WHAT_WORKED_AND_FAILED.md`, `data/`, `screenshots/`).

## Judging (what the deck must serve)

25% Sharpe (daily EOD NLV, no risk-free rate, judged with max drawdown and capital utilisation) · 30% strategy and
risk design · 30% use of Qoder to automate/engineer the trading process · 15% reusability.
Required content: strategy explanation, risk limits, a log of trading decisions, trade fills and results, and a demo
of what worked, what failed and why.

## Deck: 12 slides, 16:9, dark background, one idea per slide, big numbers

1. **Title.** "An AI trading desk that can't overrule its own risk engine." Team name, Moomoo x Qoder AI Paper
   Trading Agent Challenge, 17-27 Nov 2026.
2. **Result.** +0.41% (US$100,410.02), Sharpe 2.47 annualised (0.156 daily), max drawdown -0.66%, while SPY -1.36%,
   QQQ -1.82%, NVDA -4.08%. Small line chart of `data/daily_equity.csv` against SPY rebased to 100k.
3. **The problem.** LLMs are good at reading news, coordinating and explaining; they are not reliably cautious with
   money. So: agents run the desk, a deterministic engine decides what is allowed.
4. **Architecture.** Redraw the diagram in `README.md`: Research Agent + Catalyst Skeptic → desk strategies →
   risk.py → approved tickets → Execution Agent (sim_trade) → reconciliation → memory sync + dream → Desk Advisor →
   owner approval → memory → next run.
5. **Qoder does the work.** 5 agents (table: Execution 142 sessions, Research 11, Advisor 5, Shadow 1, Intelligence 2),
   161 sessions, 2,948 credits, cron deployments, a coordinator with a skeptic child agent, 5 skills, 2 memory stores,
   tool policy that denies real-money order tools. Screenshot: `screenshots/hero-qoder.png`.
6. **Strategies.** A: QQQ noise-band momentum (intraday, long/short). DIP: RSI(2) dips in uptrends (sectors,
   overnight) + market-regime filter. TREND: SMA(200) (oil, dollar, bonds, gold). Weights 25/33/32 (+10% stocks in
   play, never triggered). One line each on why (from `STRATEGY.md`).
7. **Risk limits.** The hard-limits table from `RISK_LIMITS.md` (2% daily loss, 15% drawdown halt, <40% per symbol,
   ≤100% gross, no leverage, 900 s data freshness, end-of-day flatten) + "10 tickets blocked, 0 overruled".
   Screenshot: crop the hard-limits section of `screenshots/07-risk.png` only (see warnings below).
8. **Trades and fills.** P&L by strategy: A +$750.56 (6 trades), DIP +$405.47 (7), TREND +$114.32 (5) = system
   +$1,270.35; OWNER ANT -$818.41. 35 broker fills, 20 round trips. Point to `data/fills.csv`,
   `data/round_trips.csv`, `data/decision_log.csv` (242 decisions). Screenshot: `screenshots/08-execution.png`
   (orders table area).
9. **What worked.** QQQ shorts in the sell-off; DIP bought the dip and sold the bounce; risk engine refused bad data
   even when it hurt; 142 execution sessions, 0 duplicate orders.
10. **What failed, and the fix.** ANT manual override -$818 → owner picks capped and logged. QQQ short stuck overnight
    on 19 Nov (cash + stale data) → fixed in PR #31 + live close-window quotes, limit not relaxed. Day-one bar bug →
    kill switch, fixed same day. Research missed Nvidia CEO news → movers check in v7. Weekend cron credit burn →
    explicit dates.
11. **The learning loop.** The Advisor flagged the overnight QQQ short the same evening (rec #1) → owner approved →
    fixed in PR #31 that night. 8 recommendations: 4 approved, 1 rejected, 3 pending. Later research notes cite
    lessons from memory. Nightly dream: exits replayed as "what if we had held". Screenshot:
    `screenshots/05-qoder.png` (learning-loop section).
12. **Reuse and close.** Everything is exported: agent prompts as Markdown (`agents/`), skills, deploy guide,
    355 tests. "The system made +$1,270; the one human override cost -$818. Trust the process, gate the human."
    Footer: "Built with Claude Code; runs autonomously on Qoder Cloud Agents."

## Screenshot warnings (important)

Some dashboard pages still show labels written before live paper trading began. Do **not** show these areas:
- `07-risk.png`: "DRY RUN", "Routing code NOT IMPLEMENTED", "No paper order can leave this desk" (crop to the
  hard-limits table only).
- `01-overview.png` / `hero-overview.png`: "DRY-RUN EXECUTION", "Order routing DISABLED" (crop to the equity curve
  and account numbers, or skip).
- `04-agents.png`: "No recurring paid deployment has been created", "Execution component: Disabled" (skip).
- `09-journal.png`: "delivery remains disabled" banner (skip).
- `02-strategies.png` and `03-intelligence.png` are mostly empty (skip).
Best images: `hero-qoder.png`, `05-qoder.png`, `08-execution.png`, `06-advisor.png` (per-strategy outcomes table).

## Demo video: 90 seconds, screen captures + narration

| Time | Visual | Narration |
|---|---|---|
| 0:00-0:10 | Title + headline numbers | "Over 8 sessions our agents made 0.41% while the S&P fell 1.4%, with a worst drawdown under 0.7%." |
| 0:10-0:25 | Architecture diagram | "Five Qoder agents run the desk: research with a skeptic, execution, and an after-close advisor. But only a deterministic risk engine can approve an order." |
| 0:25-0:40 | `hero-qoder.png` / `05-qoder.png` | "161 autonomous sessions. Every run and its cost is logged. The execution agent can only place paper orders the server approved." |
| 0:40-0:55 | `08-execution.png`, round-trips table | "Strategy A shorted QQQ into the sell-off for 750 dollars; the dip sleeve bought sector pullbacks and sold the bounce." |
| 0:55-1:15 | What-failed slide | "What failed: one manual pick, ANT, lost 818 dollars, more than the system ever did. And a short got stuck overnight; the advisor flagged it that evening and we fixed it the same night." |
| 1:15-1:30 | Learning loop + close | "Lessons only enter memory with owner approval, and the next runs cite them. Trust the process, gate the human." |

## Honesty rules for the deck

Paper trading only. Do not claim real money, a live account, or results beyond the numbers above. Label the ANT
trade as a discretionary owner pick. Keep "Built with Claude Code; runs autonomously on Qoder Cloud Agents".
