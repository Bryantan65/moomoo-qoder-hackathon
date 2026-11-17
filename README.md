# Moomoo × Qoder AI Trading Intelligence Platform

Working name: **Regime-Aware AI Trading Desk** — an AI-assisted, paper-only trading intelligence platform for the
Moomoo × Qoder AI Trading Agent Challenge (17–28 Nov 2026).

> Competition paper account **5829922** (US, type 2, US$100,000) only.
> The legacy US$1,000,000 standard paper account (5825020) and any real-money account are never used.

## Status (2026-11-17)

| Area | State | Evidence |
| --- | --- | --- |
| Config + paper-only guard | Implemented, tested | `backend/tests/test_api.py`, `config/trading.json` |
| Read-only moomoo CLI wrapper | Implemented, tested | `backend/tests/test_strategy_and_data.py::test_guard_blocks_order_verbs` |
| SQLite persistence (WAL) | Implemented, initialized | `data/trading.db`, `backend/app/db.py` |
| Bar importer (1d, 30m) | Implemented; real data imported | 370 daily + 3,700 30m bars per symbol (2025-09-11 → 2026-11-16) |
| Strategy A noise-band backtester | Implemented (engine v2); real runs persisted | SPY/QQQ/IWM × long_short/long_only, 264 traded sessions |
| Strategy A validation | Benchmarks + portfolio + legacy marking done; 1m VWAP blocked | `docs/strategy-a.md` §Validation |
| Strategy B AI News Hunter | Implemented, shadow only; live skill feeds (no OAuth) | `backend/app/news_hunter.py`, `test_news_hunter.py`, Intelligence page |
| Strategy C enhanced momentum | Implemented, shadow research | `backend/app/enhanced_momentum.py`, `test_enhanced_momentum.py` |
| Risk engine (deterministic, fail-closed) | Implemented; exercised live; competition caps wired | Denial trace recorded in `/api/risk` |
| Dashboard (7 pages, dark) | Implemented; running & browser-verified | `.shots/*.png`, `data/exec-page.png` |
| Paper execution engine | Implemented, gated off by default, mock-tested | `backend/app/execution.py`, `test_execution.py` (31), `test_execution_api.py` (13) |
| Paper order routing | Deliberately gated: tickets only; nothing sent | `delivery_enabled=false`, no orders submitted |
| Session calendar (4:00–20:00 ET, holidays, early closes) | Implemented, tested | `backend/app/market_calendar.py`, `test_market_calendar.py` (16) |
| Cloud agents | Two roles configured: Market Intelligence Agent (read-only) and Paper Execution Agent (order tools denied). Cloud output is pulled locally into `agent_runs` (`source=qca-pull`); the pull automation is **paused** and the 30-minute cloud schedule stays **prepared, disabled** pending a cost decision | `docs/two-agent-architecture.md`, `docs/cloud-schedule.md`, Agent Operations page |
| Signal-only scheduled job | Implemented, verified locally (idempotent); schedule not created | `backend/app/signal_runner.py`, `test_signal_runner.py`, `docs/cloud-schedule.md` |
| Decisions / rule source of truth | Written | `DECISIONS.md` |
| Submission readiness report | Written (status, blockers, open questions, evidence) | `docs/submission-readiness.md` |

**Real results snapshot** (no leverage, moomoo retail fees + $0.001/share slippage assumption, buy & hold fee-free over
the same window; re-run 2026-11-17 on the current cache): QQQ long_short +8.25% (Sharpe 0.98) leads Strategy A, IWM
+7.86% (0.92), SPY +0.95% (0.18). The equal-capital portfolio returns **+5.62%** (Sharpe 0.88, max DD −3.63%, $514 fees,
27% average exposure) against buy & hold **+10.56%** and matched risk **+3.11%**. Every backtest trails buy & hold on
this sample — reported as measured, not tuned. Charging the paper-competition schedule instead ($0.99/order) raises fees
to $1,467 and lowers the portfolio to +4.68% (Sharpe 0.74) — see `DECISIONS.md` §5. Full table:
`docs/IMPLEMENTATION_LOG.md`, methodology: `docs/strategy-a.md`.

**Blocked:** the CLI is logged out (`token.status = not logged_in`, `permissions quote:false trade:false`). That blocks the
account funds snapshot (HTTP 403), 1-minute bar import (and therefore the 1-minute VWAP validation), unusual-activity
skills, and any order-lifecycle test. Strategy B news and community sentiment do **not** need it: they read the official
skills' public HTTP endpoints (`ai-news-search.moomoo.com/news_search` and `/stock_feed`) with no OAuth scope, so the
live feed and the Intelligence page work today. Re-login (quote scope only) remains a user decision and has not been
requested.
Structural account checks (5829922, visible, competition, not 5825020) pass. Short selling is **confirmed read-only** through
the MCP connector (`sim_trade_max_buy_sell`: `max_sell_short_qty` 225 for US.SPY); the CLI-backed funds path is still blocked
by the logged-out token. The paper execution engine exists, is covered by 54 execution/auth tests inside a **135-test** suite, and
delivery is hard-disabled: no order has been submitted. Session rules (4:00–20:00 ET, holidays, early closes, order-type
restrictions) are enforced by the risk gate from the NYSE calendar; every rule and every assumption is listed in
`DECISIONS.md`. The CLI-backed `moomoo-unusual-*` skills are not installed and stay uninstalled; any install must name each
read-only skill explicitly (never `*`, never trading/crypto).

## Architecture

```
frontend/  React 18 + Vite + TypeScript, dark trading desk UI (port 5173, proxies /api)
backend/   FastAPI + pandas + SQLite (WAL), port 8000
  app/config.py               config/trading.json + .env, single source of truth
  app/moomoo.py               official CLI wrapper, structural read-only guard
  app/market_data.py          moomoo history-kline parser, paging, upsert, coverage
  app/strategy_noise_band.py  Strategy A features + event-driven backtest
  app/backtests.py            run matrix, persist runs/trades/equity/signals
  app/metrics.py              performance + buy & hold benchmark
  app/risk.py                 deterministic pre-trade gate, kill switch, events
  app/market_calendar.py      NYSE sessions: premarket/RTH/after-hours, holidays, early closes
  app/execution.py            gated paper engine: preflight, idempotency, tickets, reconcile, EOD flatten
  app/watchdog.py             data-freshness watchdog, session-aware
  app/signal_runner.py        idempotent signal-only scheduled pass (no order path)
  app/accounts.py             paper-account discovery, funds snapshot, verification
  app/db.py                   schema, init, session
  app/main.py                 REST API
config/trading.json           account + execution gate (dry-run)
reference/beat-the-market.*   source paper used for the Strategy A rules
DECISIONS.md                  confirmed rules, assumptions, evidence, open questions
docs/                         strategy, risk, implementation log
```

Data flow: `moomoo CLI (OAuth) → market_data → SQLite → strategy/backtest → API → dashboard`.
No component other than the guarded CLI wrapper may call moomoo; order-writing verbs are blocked by an allow/deny guard.

## Run locally

```bash
# backend
cd backend
pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# frontend (second terminal)
cd frontend
npm install
npm run dev            # http://localhost:5173

# tests
cd backend
python -m pytest tests -q
```

Market data (requires an approved OAuth login):

```bash
npm install -g github:MoomooOpen/moomoo-cli --install-links=true
moomoo auth login
curl -X POST http://127.0.0.1:8000/api/data/import
```

## Safety invariants

1. Paper only. Account 5829922 is verified before use; 5825020 is explicitly rejected as legacy practice.
2. Order submission requires **all** of: `allow_order_submission=true`, a non-dry-run mode, `delivery_enabled=true`, a
   token-authenticated agent that has reported verified 5829922 state, and explicit written approval. All five are false or
   absent in this build, and the ticket broker itself never calls an order endpoint.
3. The LLM has no risk authority. `app/risk.py` denies on stale data, loss limits, concentration, leverage, duplicates,
   unknown equity, closed market, kill switch, or non-paper modes.
4. Research/news agents are read-only. News sentiment never triggers a trade.
5. Backtest output is labelled simulation and stored separately from paper fills.
6. Credentials stay server-side in the Qoder OAuth vault / CLI token store; the UI never receives them.
7. No recurring paid cloud deployment without explicit approval.
8. No fabricated data: empty tables render as empty states with the reason.

## API surface

`GET /api/health` · `GET /api/config` · `GET /api/overview` · `GET /api/account` · `POST /api/account/verify` ·
`POST /api/data/import` · `GET /api/data/coverage` · `GET /api/strategies` · `GET /api/strategies/A?symbol=` · `GET /api/strategies/{key}/signals` · `POST /api/signals/run` ·
`GET /api/backtests` · `POST /api/backtests/run` · `GET /api/backtests/{id}` · `GET /api/risk` ·
`POST /api/risk/kill-switch` · `POST /api/risk/check-order` · `GET /api/journal` · `GET /api/agents` ·
`POST /api/agents/intelligence/run` · `POST /api/agents/intelligence/ingest` (loopback only) ·
`GET /api/intelligence`

`POST /api/risk/check-order` evaluates an intent and logs the decision; it never sends an order.

`POST /api/execution/agent-state` and `POST /api/execution/report` are the agent trust boundary. Both require the
`X-Agent-Token` header matching the server-side `EXECUTION_AGENT_TOKEN`; when no token is configured they return 503
(fail closed). Report `filled_qty` is cumulative per ticket: repeated reports never add shares twice, and a report naming
a ticket that was blocked, delivery-disabled, failed or rejected is refused.

`POST /api/execution/{submit,reconcile,flatten,heartbeat}` and `POST /api/risk/kill-switch` are operator controls. Each
requires `X-Control-Token` matching the server-side `CONTROL_TOKEN`; unset means 503, missing or wrong means 401. The
dashboard stores the token in `sessionStorage` only (top-bar control chip). `POST /api/execution/evaluate` stays open:
it records an intent and an evaluation and delivers nothing.

`POST /api/signals/run` refreshes 30-minute bars (60 s cooldown) and records signals only for fresh bars. A run that is
`stale` records nothing and reports `actionable: false`; see `docs/cloud-schedule.md`.

## Open decisions

- Exact three-ticker requirement is unresolved with organizers; SPY/QQQ/IWM are tested independently, not assumed.
- 30-minute VWAP approximates the paper's 1-minute VWAP until finer data is imported.
- Same-bar reversal is a configurable deviation; the published paper evaluates stops without reversal.
- Fees: the backtester applies the evidenced moomoo retail schedule ($0 commission, SEC fee on sells) plus a labelled
  slippage assumption, and also ships a selectable paper-competition model ($0.99/order platform fee, TAF on sells,
  capped at $8.30). Which schedule the competition paper fills actually charge is unconfirmed (questions Q2/Q7); the
  sensitivity is ~0.9 pp of portfolio return per `DECISIONS.md` §5.
- Cloud cadence: the observed 60-minute minimum claim is **not** a Qoder limit — the CLI scheduled-task reference documents
  5-field cron with no minimum. No schedule has been created; a signal-only run needs approval first, and the existing
  cloud environment has networking and package managers disabled (see `docs/submission-readiness.md` §4).
- Extended-hours behaviour of the paper API itself (order types accepted, forced liquidation) is modelled from the NYSE
  calendar and needs organizer confirmation (Q1/Q5).

Open questions and their status live in `DECISIONS.md` §8.
