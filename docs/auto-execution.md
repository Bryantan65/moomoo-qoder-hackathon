# Automated Strategy A paper execution (MCP tickets)

Status: **implemented, disabled.** Every trading permission stays off until a supervised end-to-end Strategy A
test passes and the owner gives a separate written go-live approval. Paper account 5829922 only.

## Why this shape

The workshop rule keeps the VPS moomoo CLI login at **Market Data / Watchlists only** (DECISIONS.md §1), so the
VPS cannot and must not place orders. Orders go only through the Qoder moomoo MCP `sim_trade_*` tools. The VPS
decides (Strategy A + `risk.py` + execution checks) and stores **tickets**; a Qoder Paper Execution Agent claims a
ticket, places it once via MCP, and reports the result.

```
Qoder agent run                         VPS (FastAPI, deterministic)
───────────────                         ──────────────────────────
read broker state via MCP ──POST /agent-state──▶ store facts (+ today's order history)
                          ──POST /cycle──────▶ expire / lapse / reconcile, then
                                               proposals → evaluate → tickets      (flatten window: exits only)
                          ──POST /tickets/claim▶ re-evaluate each, atomic claim, lease
sim_trade_input_order (once per ticket)
                          ──POST /report─────▶ cumulative fills → ledger, status
```

## Ticket lifecycle

| Status | Meaning | Counts as exposure |
| --- | --- | --- |
| `awaiting_approval` | created while `require_human_approval=true`; needs `POST /tickets/{id}/approve` (control token) | yes |
| `approved_pending_dispatch` | claimable until `ticket_expires_at` (10 min) | yes |
| `dispatching` | claimed by one agent run until `lease_expires_at` (4 min) | yes |
| `submitted` / `partially_filled` | reported by the agent | unfilled remainder |
| `unknown` | lease lapsed without a report, or an ambiguous result. **Never re-sent.** | yes, in full |
| `filled`, `rejected`, `failed`, `cancelled` | terminal broker outcomes | no |
| `expired` | unclaimed past TTL: never sent | no |
| `withdrawn` | failed re-evaluation at claim (kill switch, window, budget, stale state) or flatten withdrew a queued entry | no |
| `not_submitted` | an `unknown` proven absent: order history complete from before the claim, reported after lease + 60 s, no order with the ticket id | no |

Idempotency keys: Strategy A `A-{action}-{symbol}-{bar_ts}`; flatten `eod-{date}-{symbol}-s{slot}` (one key per
5-minute slot; `-late` outside the window). A retry always uses a new key; an old key is never re-dispatched.

## Exposure limits (owner starter budgets)

`config/trading.json → execution.limits`: **34% per symbol, 100% gross** (owner 2026-11-18; starter was 10%/30%), measured against equity, worst case over
broker positions plus every unfilled open ticket (buy legs and sell legs separately). Config can only tighten
`EXECUTION_LIMITS`. Exposure-reducing orders are never blocked by a budget. One open ticket per symbol. Strategy A
sizing gets `start-of-day equity × min(budget × N, gross) × 0.95` so a full allocation fits the strict cap; start-of-day
equity is fixed before the session's first decision (prior-day equity, AGENTS.md rule 15). `risk.py` limits
(40% symbol cap, 100% gross, 2% daily loss, 15% drawdown halt, kill switch, data staleness) all still apply.

## Close handling (calendar-anchored)

- Flatten window = `rth_close − 20 min` … `rth_close`: **15:40–16:00 ET** normally, **12:40–13:00 ET** on early
  closes (2026-11-27, 2026-12-24). Never a fixed clock time; no exit is ever scheduled after an early close.
- Inside the window: new exposure is refused (`flatten_window_entries`; `risk.py eod_window` now also blocks short
  entries), queued unclaimed entries are withdrawn, and exit tickets are created per slot.
- **Independent watchdog** `trading-desk-flatten-watch.timer` (every 5 min, 12:00–16:55 ET weekdays): creates exit
  tickets without depending on the signal timer or an agent cycle, and **fails (OnFailure alert)** from 10 min
  before the close while positions remain or broker state is too stale to confirm flat. It cannot place orders:
  exits still need the agent or the owner. That limitation is inherent to the MCP-only order path.

## Agent protocol (what the Qoder Paper Execution Agent does each run)

Auth: HTTPS basic auth (dashboard credentials) **and** `X-Agent-Token`, both from the Qoder secret vault.

1. Via MCP read: account info (5829922, type 2, competition title, `permissions`), funds (`cash`, `total_asset`),
   positions, `sim_trade_max_buy_sell` sell capacity for SPY/QQQ/IWM, and **today's order history**.
2. `POST /api/execution/agent-state` with `account`, `cash`, `positions`, `short_capacity`, `orders`
   (`broker_order_id`, normalized `status` ∈ filled/partially_filled/submitted/cancelled/rejected/failed, `text`,
   `symbol`, `side`, `qty`, `filled_qty`, `avg_price`) and `orders_since` (timezone-aware start of the history).
3. `POST /api/execution/cycle`. A 409 means stale state: stop.
4. `POST /api/execution/tickets/claim` `{"agent_id": "<run id>"}`. Exits come first.
5. For each claimed ticket, **before `lease_expires_at`**: if today's history already has an order whose text
   contains the ticket id, report that order instead of placing. Otherwise place `sim_order` **once** with
   `sim_trade_input_order`, keeping `text` exactly (it carries the ticket id). Then
   `POST /api/execution/report` with cumulative `filled_qty`, `avg_price`, `broker_order_id`, `status`.
6. On any error or timeout: **do not retry**. Post state again next run; the VPS resolves via order history.
7. Never place anything not in a claimed ticket. Never touch account 5825020 or a real-money account.

Suggested cadence (needs Qoder cost measurement and owner budget approval first): :03 and :33 from 10:03 to
15:33 ET, plus close−18/−13/−8 min (15:42/15:47/15:52; 12:42/12:47/12:52 on early closes). About 15 runs per day.

## Rollback

1. **Stop new exposure, keep exits:** `desk-halt "reason"` engages the kill switch. Entries are refused and withdrawn
   at claim; exits and the flatten keep working (`test_kill_switch_rollback_withdraws_entries_at_claim_but_releases_exits`).
2. Wait until flat (dashboard / `journalctl -u trading-desk-flatten-watch`).
3. Only when flat: remove `/etc/trading-desk/go-live.approved`, restore `mode=dry_run`, `allow_order_submission=false`,
   `automation_enabled=false`, `require_human_approval=true`, clear `EXECUTION_AGENT_TOKEN`, restart. Disabling
   delivery while exposed would also block exits.
4. Pause the Qoder schedule.
5. If the agent is down with exposure near the close: the owner flattens manually in moomoo, then the agent (or
   owner) posts state so reconciliation records it.

## Go-live sequence

1. Qoder: confirm Qoder Cloud can reach the authenticated VPS API, and measure credits per execution-agent run.
   Owner approves a budget.
2. Deploy this branch. Install and enable `trading-desk-flatten-watch.timer` (idle while delivery is off).
3. Supervised configuration: `mode=paper`, `allow_order_submission=true`, `automation_enabled=true`,
   **`require_human_approval=true`**, a ≥32-char `EXECUTION_AGENT_TOKEN` (VPS env + Qoder vault), and the root-owned
   approval file (0644) containing the owner's written approval. `assert-safe-flags` refuses any other live shape.
4. Supervised end-to-end test: a real Strategy A ticket → owner approve → agent claim → `sim_trade` → fill → report →
   dashboard, plus one flatten-window exit.
5. Separate written go-live approval → `require_human_approval=false` (fully automatic within the budgets).
