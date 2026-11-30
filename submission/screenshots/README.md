# Dashboard screenshots

Recaptured 2026-11-30 12:34 UTC (Mon Nov 30, 7:34am ET), logged out from the public read-only dashboard, after the competition ended and the account was flat. Each page was
rendered from the production backend's read-only API, at 1440×900 viewport and 2× pixel density, using the dashboard's own
dark theme (it has no light mode). `NN-*.png` files are full-page captures; `hero-*.png` files show only the first screen.

| File | What it shows |
|---|---|
| `hero-overview.png` | Overview, first screen. Paper equity **$100,410.02**, cumulative P&L **+$410.02 (+0.41%)**, drawdown from peak −0.07%, 0 open risk alerts. Broker-verified equity curve Nov 17–26. Desk state: cash $100,410, positions $0. Top-bar chips: paper only, competition 5829922, kill switch off. |
| `01-overview.png` | The full Overview page. Adds the data coverage table (1d and 30m bars for SPY, QQQ and IWM), cards for strategies A, B and C, and the recent decisions log (Friday's signal runs, the owner's risk-events-resolved entry). |
| `02-strategies.png` | Strategies page (backtest workbench). **Mostly empty**: "No strategy results yet" and "No SPY bars ingested". The Methodology card (Zarattini, Aziz & Barbon 2025; 14-session lookback; band/VWAP trailing stop; costs) is filled in. |
| `03-intelligence.png` | Market Intelligence: the Strategy B news-hunter shadow page. **All empty** (0 news items, empty watchlist, no shadow run). The Guardrails card is filled in: news never triggers a trade, research has no execution, authority is the deterministic risk gate. |
| `04-agents.png` | Agent Operations. Cards for the Market Intelligence agent, Paper Execution agent and Risk Engine. Shows Qoder resource ids (vault, agents, environment) and a recorded agent-runs table: Qoder sessions with credits, plus local signal-runner passes. Ends with the separation-of-duties panel. |
| `05-qoder.png` | Qoder Loop, full page. **161 Qoder sessions, 2,948 credits, 2 lessons.** Agents by run count and cost, latest sessions, the learning loop (advisor recommendations #5 and #3, owner-approved, become lessons 2 and 1), agent runs citing memory (Nov 20 to Nov 27), the owner decisions table (8 recommendations: approved, rejected and pending), and the nightly dream (exit what-ifs, one entry blocked by the regime filter, scout picks by confidence band). |
| `hero-qoder.png` | Qoder Loop, first screen: the session, credit and lesson counts, the agents table and latest sessions. |
| `06-advisor.png` | Advisor (very tall). Three pending advisor recommendations with evidence, risk and expected effect. Decision history with the owner's notes. Allowlisted adjustable settings, approved lessons, per-strategy outcomes from desk memory (A +$738.66, DIP +$394.52, TREND +$106.31, OWNER −$820.40, total +$419.00 over 19 round trips), the scout-pick outcomes table, and the memory brief. |
| `07-risk.png` | Risk Center. Hard limits: under 40% per symbol, 100% gross exposure, 1.0× leverage, −2% daily loss, −8% size reduction, −15% halt, 15 min intraday staleness, 96 h daily staleness, 15:55 ET end-of-day liquidation, 200 orders/day, 100 open positions. Also the kill switch (released), data watchdog OK, an order intent simulator, and the risk events list (19 recorded). |
| `08-execution.png` | Execution Desk. Trading gate armed for paper, with every account and permission check passing. Broker reconciliation matches (cash drift $0). Paper orders table (44 recorded) and fills table (34 reported) with broker ids, plus recent execution decisions. Ledger positions: flat. |
| `09-journal.png` | Trade Journal: the append-only decisions log (signal runs, broker reconciliations, approved tickets, the owner's risk resolution), plus the Provenance, Immutability and Separation panels. |

## Notes before using these in the deck

- The pre-competition "dry-run / routing disabled" labels were corrected in PR #37 and these captures show the corrected
  text (Execution gate "paper armed", routing "Qoder Paper Execution Agent · approved tickets only").
- **Empty pages:** `02-strategies.png` (no backtest runs stored) and `03-intelligence.png` (Strategy B was never run).
  Best left out of the deck.
- `07-risk.png`: the risk events list shows the Nov 19 flatten-watch events labelled CRITICAL; they are the overnight
  QQQ short described in `WHAT_WORKED_AND_FAILED.md` (failure 2) and were resolved, as the journal records. The data
  watchdog shows STALE because markets are closed after the competition.
- `08-execution.png`: "Scheduler & watchdog: LATE" is expected: the schedulers were disabled after the final close.
- **Sensitive data:** no tokens, passwords or email addresses are visible. Qoder resource and session ids are
  identifiers, not credentials. The paper account id 5829922 appears throughout.
