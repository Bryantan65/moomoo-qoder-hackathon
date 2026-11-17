# Submission readiness — status report

Date: 2026-11-17 (competition window 17–28 Nov 2026). This report is evidence, not a plan: every line separates what is
implemented and verified from what is prepared but blocked. Nothing here claims a live order, a cloud schedule or an
integration that does not exist.

## 1. Implemented and verified

| Component | State | Evidence |
| --- | --- | --- |
| Strategy A (ETF Noise-Band Momentum) | Backtested on stored 30-min bars, long/short and long-only, formal cost model | `docs/strategy-a.md`, `/api/backtests/matrix`, Strategies tab |
| Strategy B (AI News Hunter) | News/sentiment ingestion with source URLs and precision labels; price/volume confirmation gates; separate shadow ledger | `backend/app/news_hunter.py`, Intelligence tab, `test_news_hunter.py` |
| Strategy C (Enhanced Momentum) | Backtest-only, comparative runs, no tuning; no shadow execution path (stated, not implied) | Strategies tab, `test_enhanced_momentum.py` |
| Risk gate | Deterministic, fail-closed; kill switch, daily loss, drawdown, concentration, gross exposure, staleness, session rules | `backend/app/risk.py`, Risk Center, `docs/risk-policy.md` |
| Session calendar | 4:00–20:00 ET phases, 2026 NYSE holidays and early closes, order-type restrictions, Strategy A RTH-only entries | `backend/app/market_calendar.py`, `test_market_calendar.py` |
| Paper execution engine | Preflight, idempotency, tickets, agent-state trust boundary, cumulative fill reports (reportable-status guard), reconciliation, EOD flatten | `backend/app/execution.py`, `test_execution.py` (34), `test_execution_api.py` (14), `test_control_token.py` (6) |
| Strategy A proposals | Replays the tested bar rules via `strategy_noise_band.decide_bar`: entry, trailing stop, same-bar reversal, session-close flatten, ledger position, stale-bar refusal | `backend/app/execution.py`, `test_proposals.py` (5) |
| Signal-only scheduled pass | Best-effort bar refresh (60 s cooldown), idempotent per-bar runs, fresh-only signal recording, `stale` outcome with `actionable: false`, closed-market skip, lock file, no execution imports | `backend/app/signal_runner.py`, `test_signal_runner.py` (9), `docs/cloud-schedule.md` |
| Dashboard | 7 pages against real persisted data; simulated vs paper clearly separated; empty states name the reason | browser-verified 2026-11-17 |
| Rule ledger | `DECISIONS.md` — confirmed rules with sources, labelled assumptions, open organizer questions | `DECISIONS.md` |

Local verification of the signal pass on real bars (premarket, 2026-11-17 05:15 ET): run `signal_A_1794862800`,
`3/3 symbols evaluated; 3 new signal(s); stale: SPY, QQQ, IWM`; an immediate re-run returned `duplicate`. No order was
evaluated or sent by that path.

## 2. Latest commit

`git log -1 --oneline` on `main` (private repo `Bryantan65/moomoo-qoder-hackathon`). Every claim above is covered by the
tests listed in §3 at that commit.

## 3. Test results (2026-11-17)

- `python -m pytest tests -q` → **135 passed**.
- `npx tsc -b` → clean.
- Execution coverage: 54 tests (34 engine, 14 API, 6 control-token), including short entry/cover, timeout-then-report
  dedupe, duplicate report after reconciliation, kill-switch exits, after-hours limit-only flatten that cannot flip,
  reports refused for blocked/disabled/failed tickets, and 401/503 boundaries on every operator endpoint.
- Strategy parity: 5 tests replay `decide_bar` through the backtest and through `ExecutionEngine.proposals` (entry sizing,
  session-close exit, stale-bar refusal).
- Strategy lookahead rule: features use prior sessions only; sizing uses prior-day equity (`test_backtests.py`).

## 4. Cloud schedule status

- **No schedule, template or forward environment exists.** Read-only QCA calls on 2026-11-17 returned empty lists.
- One classic cloud environment exists (`moomoo-challenge-cloud`, `env_00vobm0gl883md6x7prg`) but with networking
  `limited`: `allowed_hosts: []`, MCP servers disabled, package managers disabled. It cannot install
  `requirements.txt` or reach any network service, so it cannot run the backend as-is.
- The prepared signal-only configuration (cron `0,30 4-20 * * 1-5` America/New_York, `max_concurrent_runs=1`,
  `max_attempts=1`, 10-minute timeout, Bash/Read/Write tools only, no MCP) is documented in `docs/cloud-schedule.md`.
- **Smallest viable deployment** (designed, not created): a purpose-built environment with Python 3.12, package installs
  enabled (or an image shipping `requirements.txt`), network access limited to `webapi.moomoo.com`, the moomoo CLI with a
  headless sign-in on a persistent volume, and `TRADING_DB_PATH` pointed at that volume. Without a persistent volume the
  only alternative is a committed JSON artifact — which cannot update the dashboard until a small
  `POST /api/signals/import` endpoint exists. Details and the activation checklist: `docs/cloud-schedule.md`.
- Creating it requires explicit user approval and a working environment. Neither exists yet. Nothing recurring has been
  started or charged.

## 5. MCP ticket bridge — operational?

Backend side: **yes, mock-verified.** The engine emits dispatch tickets when delivery is enabled, refuses to submit to
MCP from the FastAPI process, ingests agent-reported account state and cumulative fills (`/api/execution/agent-state`,
`/api/execution/report` with an agent token), reconciles unknown/working orders without resubmission, and flattens at
the close with limit orders outside regular hours. Broker reports are accepted only for tickets in a reportable state
(approved/dispatched); a report naming a blocked, delivery-disabled, failed or rejected ticket is refused. Every
operator endpoint (`submit`, `reconcile`, `flatten`, `heartbeat`, kill switch) now requires `X-Control-Token` and fails
closed when the server has no `CONTROL_TOKEN`.

End-to-end (a cloud agent turning a ticket into a `sim_trade_*` call): **no, and by design not yet.** Delivery is
hard-disabled (`allow_order_submission=false`, `automation_enabled=false`, `delivery_enabled=false`), no execution agent
is deployed, and the MCP connector is tied to the user's real margin account — the workshop rule is market-data use
only until the user re-scopes it. Shorting capability was verified read-only on the competition account
(`sim_trade_max_buy_sell`: 225 SPY shares).

## 6. Could a separately authorized one-share practice test run?

Not on a clean separate paper account. Read-only `sim_trade_account_list` on 2026-11-17 returns eight simulated
accounts: the competition account `5829922` (account_type 2, US$100k), the legacy US margin paper account `5825020`
(US$1M, forbidden by `AGENTS.md` and `DECISIONS.md` unless the user explicitly requests it), and HK/SG/JP/KR/futures
accounts that cannot trade US ETFs. So a one-share lifecycle test requires **new written authorization**, with two
options:

1. Explicitly authorize `5825020` for a single, supervised one-share buy-and-sell lifecycle test (no competition
   ranking impact), or
2. Authorize the test on the competition account `5829922` once the competition has started.

Either way the order count would be two (buy one share, sell one share), placed manually with the user watching, and
recorded through the ticket → report → reconciliation path.

## 7. Remaining blockers

- **CLI logged out** (re-checked 2026-11-17: `token.status = not logged_in`, `quote:false trade:false`): blocks the
  bar refresh, the 1-minute bar import and therefore the 1-minute VWAP validation, the CLI-backed funds snapshot, and the
  `moomoo-unusual-*` skills. The signal pass therefore reports `refresh: unavailable` and evaluates cached bars; any bar
  older than 15 minutes yields `stale`, `actionable: false` and no recorded signal. Strategy B news/sentiment is
  unaffected (public HTTP endpoints). Re-login (quote scope only) is a user decision, not requested.
- **Cloud environment networking** is disabled (see §4) — a configured environment is a precondition for any cloud run.
- **No order authorization**: order submission, autonomous execution and delivery remain off; nothing is queued or sent.
- **Paper API behaviour is undocumented** for extended hours, fee treatment on simulated fills, and short borrow (Q1–Q3
  in `DECISIONS.md` §8).
- **Persistence of `data/trading.db` in the cloud** is unverified; a cloud run may compute without persisting — that
  would be stated, not hidden.

## 8. Outstanding questions (need a user or organizer decision)

| # | Question | Blocks |
| --- | --- | --- |
| 1 | Approve creating the signal-only cloud schedule (paid) after a working environment exists? | §4 |
| 2 | Reconfigure the cloud environment (network + package installs) or keep cloud runs off? | §4 |
| 3 | Re-login the moomoo CLI with quote scope only, to import 1-minute bars? | 1-minute VWAP validation |
| 4 | Explicitly authorize a supervised one-share buy + one-share sell lifecycle test, and choose the account (`5825020` or, after the start, `5829922`) | §6 |
| 5 | Organizer: paper fees on simulated fills, extended-hours rules, short borrow, starting equity/ranking metric (Q1–Q6) | Reporting accuracy |
| 6 | Organizer: does the competition paper account charge the $0.99/order paper-competition platform fee or retail SEC fees? (Q7) | Which cost model is authoritative; ~0.9 pp portfolio difference |

## 9. Reusable submission evidence

- Rule ledger with sources and labelled assumptions: `DECISIONS.md`.
- Session, cost model and results: `docs/strategy-a.md`; change history: `docs/IMPLEMENTATION_LOG.md`.
- Scheduling audit and prepared configuration: `docs/cloud-schedule.md`; risk policy: `docs/risk-policy.md`.
- Screenshots: `.shots/*.png`, `data/exec-page.png` (refresh before submission).
- Reproduce: `python -m pytest tests -q`, `npx tsc -b`, `POST /api/signals/run`, `GET /api/journal`.
