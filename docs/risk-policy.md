# Risk policy

File: `backend/app/risk.py`. Deterministic, fail-closed, independent of any LLM. Every order intent must pass it; the
execution engine, the dashboard simulator and `/api/risk/check-order` call the same function and log the result.
`DECISIONS.md` is the single source of truth; this page documents the implementation.

## Hard limits

| Rule | Limit | Behaviour |
| --- | --- | --- |
| Symbol weight | < 40% of equity | Deny |
| Execution symbol budget (engine) | < 38% of equity | Deny (2% buffer under the cap) |
| Gross exposure | ≤ 100% | Deny |
| Leverage | ≤ 1.0× | Deny |
| Daily loss | −2% of day-start equity | Deny new intents; exposure-reducing exits allowed |
| Drawdown | −8% | Halve new size (`size_reduction = 0.5`) |
| Drawdown | −15% | Halt new entries (`size_reduction = 0`) |
| Intraday data age | 900 s | Deny |
| Daily data age | 96 h | Deny (watchdog/reporting) |
| Order count | < 200/day | Deny; an unknown count fails closed |
| Open positions | ≤ 100 | Deny a new symbol; add-ons allowed |
| EOD entry block | 5 min before the regular close | Deny buys; exits allowed |
| Forced flat | regular close | Backtests flatten every session; EOD flatten window 15:55–16:05 ET |

## Session handling

The gate is session-aware through `backend/app/market_calendar.py` (NYSE calendar; see `DECISIONS.md` §2).

- `market_open` fails when the phase is `closed`, on weekends/holidays, on early-close days after the extended close, and
  for any year outside the verified calendar (`calendar_known=false`). An unknown year is a critical denial.
- `extended_hours_entry` denies new exposure in premarket/after-hours unless a strategy declares extended-hours trading.
  Strategy A never does, so its entries are regular-session only.
- The EOD entry block runs from the session `entry_cutoff` (15:55 ET, 12:55 ET on early-close days) to the extended close.
- Kill switch, daily loss and drawdown halt block only exposure-**increasing** orders. They must never trap an exit.

## Evaluation order

1. Kill switch (persisted in `system_state`, survives restarts)
2. Market open (session-aware)
3. Data freshness (missing timestamp is critical)
4. Equity positive
5. Daily loss limit
6. Drawdown halt
7. Execution gate (live mode denied while routing is disabled)
8. Order quantity/price validity
9. Duplicate idempotency key against open paper orders
10. Mode allowlist (`paper`, `shadow`, `backtest`; `live` denied)
11. Extended-hours entry (session-aware)
12. Order rate limit (competition cap, unknown count fails closed)
13. Post-trade symbol weight
14. Post-trade open-position count
15. Post-trade gross exposure and implied leverage
16. EOD entry block

Any failed check denies the intent. Failures are appended to `risk_events`; the full evaluation is appended to
`decisions` with kind `pretrade_check`.

## Execution gate

`risk.py` is the approval authority; `backend/app/execution.py` adds transport and bookkeeping checks on top of it. A
ticket can only become dispatchable when **all** of the following hold:

- `execution.allow_order_submission = true` in `config/trading.json` (currently **false**)
- `execution.mode` is not `dry_run` (currently **dry_run**)
- `delivery_enabled` is true (currently **false**) — with it false, approved intents are recorded as `blocked_disabled`
  and nothing is emitted
- the agent has reported verified account state for 5829922 (`/api/execution/agent-state`, token-authenticated)
- the user has given explicit written approval for this specific activation

The system never calls the moomoo API to place an order. `McpTicketBroker.submit()` always raises; when delivery is
enabled the engine emits a ticket payload that a separate, user-supervised execution agent must carry out via the
`sim_trade_*` tools and report back. A ticket is a request, not a submission.

## Authorization boundaries

Two shared-secret boundaries, both compared with `secrets.compare_digest` and both fail-closed when unset:

| Boundary | Header / env | Covers | On missing config |
| --- | --- | --- | --- |
| Agent facts | `X-Agent-Token` / `EXECUTION_AGENT_TOKEN` | `POST /api/execution/agent-state`, `/api/execution/report` | 503 |
| Operator controls | `X-Control-Token` / `CONTROL_TOKEN` | `POST /api/execution/submit`, `/reconcile`, `/flatten`, `/heartbeat`, `/api/risk/kill-switch` | 503 |

- Unset configuration fails closed: a deployment cannot silently expose the order gate or kill switch to anyone who
  reaches the API. A missing or wrong token is 401.
- `/api/execution/evaluate` stays unauthenticated on purpose: it records an intent and an evaluation, performs no
  delivery, and is the dashboard's read-only simulator.
- The dashboard keeps the operator token in `sessionStorage` only and sends it from the top-bar control chip; it is
  never embedded in the bundle or written to logs.

## Fill-report safety

Only tickets that were legitimately approved and dispatched accept a broker report. `record_report` rejects any ticket
outside `REPORTABLE_STATUSES` (`pending`, `unknown`, `submitted`, `partially_filled`, `filled`) with a `ValueError`, so a
report naming a `blocked`, `blocked_disabled`, `failed` or `rejected` ticket changes nothing — no ledger movement and no
fill row. Cumulative reports are delta-applied and capped at the ticket quantity; a fill never exceeds the order.

## End-of-day and reconciliation

- Backtests flatten at each session's last bar. Simulated results never carry a position overnight.
- `ExecutionEngine.flatten_eod` liquidates the broker-reported book, caps each order at the open quantity (floor), and
  records a critical `flatten_overshoot` event if a fill would ever flip a side. Outside regular hours it uses limit
  orders, because market orders do not exist there.
- Reconciliation (`ExecutionEngine.reconcile`) compares the broker-reported book with the engine ledger, resolves
  `unknown` orders by broker order id or ticket text (never resubmitting), applies only the fill delta, and persists
  every run to `reconciliation_runs`. It reports mismatches; it never auto-heals a position.
- Current status is exposed honestly on `/api/execution` and `/api/risk`; with zero paper orders it reads `not_run` and
  empty tables render as empty states with the reason.

## LLM constraints

- Research, news and coordinator agents may propose and explain. They cannot approve, size above limits, or bypass checks.
- Sentiment is context only; it can never directly trigger or veto a trade. Price/volume rules trigger signals.
- The Risk Auditor's advisory output is logged; the deterministic engine remains authoritative.

## Change control

Do not relax a limit to make a test pass or to fit a narrative. Limits change only through a reviewed configuration
change with a recorded rationale in `docs/IMPLEMENTATION_LOG.md` and `DECISIONS.md`.
