# Submission: autonomous paper-trading desk on Qoder Cloud Agents

Moomoo x Qoder AI Paper Trading Agent Challenge, 17 to 27 November 2026. Paper account `5829922` (US$100,000).

**Result:** US$100,410.02 at the close (**+0.41%**), flat into the final bell. Sharpe **0.156 daily / 2.47 annualised**
(daily EOD NLV, no risk-free rate). Max drawdown **-0.66%** (EOD) / -0.86% (intraday). SPY -1.4%, QQQ -1.8% and
NVDA -4.1% over the same window.

**Live dashboard (read-only, no login):** https://desk.15-235-140-46.sslip.io

## The idea in one paragraph

LLM agents are good at reading news, coordinating and explaining; they are bad at being reliably cautious with money.
So the agents run the desk, but they never decide alone whether an order is allowed. Five Qoder cloud agents
(research, a skeptic child agent, execution, an after-close advisor, and an A/B control) work around a small server
whose deterministic, fail-closed risk engine (`backend/app/risk.py`) is the only authority that can approve an order.
The execution agent can only place tickets the server has approved, with idempotency keys and leases, and it is denied
every real-money order tool at the Qoder permission level. The desk learns, but only through the owner: the Advisor
proposes lessons with evidence, the owner approves or rejects them, approved lessons go into Qoder memory, and later
runs cite them.

## What is in this folder

| Path | What it is |
|---|---|
| [`STRATEGY.md`](STRATEGY.md) | The three strategies, the market-regime filter, sizing, and the owner-pick path |
| [`RISK_LIMITS.md`](RISK_LIMITS.md) | Every risk check with its number, where it lives, and what it blocked during the competition |
| [`RESULTS.md`](RESULTS.md) | Daily NLV, Sharpe, drawdown, utilisation, P&L per strategy and per trade, benchmarks |
| [`WHAT_WORKED_AND_FAILED.md`](WHAT_WORKED_AND_FAILED.md) | What worked, what failed, and why (with the evidence row for each) |
| [`agents/`](agents) | **The runnable agent package:** each Qoder agent's system prompt, tools/permissions, schedule (Markdown) |
| [`skills/`](skills) | The Qoder skill packages the agents load (`SKILL.md` each) |
| [`data/`](data) | Exports from the desk database: fills, orders, round trips, decision log, daily equity, Qoder sessions, signals, risk events, advisor recommendations, agent notes |
| [`screenshots/`](screenshots) | Dashboard screenshots (demo) |
| [`QODER_DECK_BRIEF.md`](QODER_DECK_BRIEF.md) | The brief given to Qoder to build the presentation deck and demo video |

## Architecture

```
 09:10 ET  Market Research Agent (Qoder) ──Agent tool──► Catalyst Skeptic (Qoder child agent, can only lower confidence)
              │  reads desk/ memory first; POSTs allocator weights, stocks-in-play picks, a research note
              ▼
 VPS desk (FastAPI + SQLite): strategies A / DIP / TREND ──► risk.py (deterministic, fail-closed) ──► approved tickets
              ▼
 :03 / :33  Paper Execution Agent (Qoder) claims a ticket (lease), places it with moomoo sim_trade_input_order,
            reports the fill; the desk reconciles every order against broker history
              ▼
 16:20 ET  memory sync: brief, stats, scout outcomes, lessons, nightly "dream" (what-if replay) ─► Qoder memory store
 16:30 ET  Desk Advisor (Qoder) reads it all ─► up to 3 evidence-backed recommendations ─► owner approves / rejects
              ▼
 approved lessons ─► desk/lessons.md in Qoder memory ─► cited by the next morning's agents
 hourly    Qoder ledger: every session's status and credits ─► dashboard "Qoder Loop" page
```

Qoder usage over the competition: **161 agent sessions, 2,948 credits** (`data/qoder_sessions.csv`), 5 agents,
5 skills, 2 memory stores, a multi-agent coordinator, 7 cron deployments (archived after the close).

## How to run it

The agent package is the Markdown in `agents/` plus `skills/`; the server the agents call is this repository.

1. **Desk server.** Python 3.12. `cd backend && pip install -r requirements.txt && python -m pytest tests -q`
   (356 tests). Production runs natively under systemd behind Caddy: `deploy/native/README.md`, units in
   `deploy/native/systemd/`, environment from `deploy/native/desk.env.example`. Put your own **paper** account id in
   `config/trading.json`. The moomoo CLI on the server is quote-only; orders go only through the Qoder agent.
2. **Qoder vault.** Create a vault with `DESK_BASIC_USER`, `DESK_BASIC_PASSWORD`, `INTEL_AGENT_TOKEN`,
   `EXECUTION_AGENT_TOKEN` (environment-variable credentials). Never paste values into a prompt.
3. **Skills.** Zip each folder in `skills/` and upload it (`POST /api/v1/cloud/skills`).
4. **Memory.** Create `desk-facts` and `agent-notes` memory stores; put their ids in `config/trading.json`
   (`qoder_memory`); enable `trading-desk-memory-sync.timer`.
5. **Agents.** Create each agent from `qoder/agents/<name>.json` (the JSON twin of `agents/NN-<name>.md`; drop
   `_source`, substitute your skill ids and the Skeptic's agent id). Create the Skeptic first.
6. **Deployments.** One cron deployment per schedule in each agent file, with your vault. Cron gotcha: restricting
   both day-of-month and day-of-week fires when **either** matches; use explicit dates. Archive when finished.
7. **Ledger.** Enable `trading-desk-qoder-ledger.timer` (token via systemd `LoadCredential`).

Full deploy notes: [`../qoder/README.md`](../qoder/README.md). Engineering journal: [`../docs/IMPLEMENTATION_LOG.md`](../docs/IMPLEMENTATION_LOG.md).

## Honesty notes

- Paper trading only. Every number here is from the broker-verified read-only sync or the desk database; nothing is
  estimated or back-filled. The paper API reports no per-fill fee; NLV includes fees, so closed-trade P&L (+$451)
  exceeds the NLV change (+$410) by the fees and rounding.
- One trade (ANT, -$818) was a discretionary owner pick, not a system decision. It is labelled `OWNER` everywhere.
- The desk was built with AI coding agents (Claude Code) and runs autonomously on Qoder Cloud Agents.
