# Risk limits

`backend/app/risk.py` is the **only** authority on order approval. It is deterministic and fail-closed: missing data
is a denial, not a pass. LLM output can explain a denial; it can never overrule one. Exposure-reducing exits are allowed
through the kill switch and loss limits so the desk can always get flat.

## Hard limits (`risk.LIMITS`, `execution.EXECUTION_LIMITS`, `config/trading.json`)

| Check | Limit | Notes |
|---|---|---|
| Kill switch | off | Engaged once (17 Nov, a day-one bug); exits still allowed while on |
| Daily loss limit | -2% of start-of-day equity | No new entries once breached |
| Drawdown | halve size at -8%, halt entries at -15% | From peak equity |
| Per-symbol weight | < 40% (competition rule); desk budget 38%, configured 34% | Config can only tighten |
| Gross exposure | ≤ 100% of equity | |
| Leverage | ≤ 1.0x | No margin, no futures, no crypto |
| Per-name overnight size | ≤ 15% of start-of-day equity | DIP/TREND |
| Data freshness | Intraday price ≤ 900 s old; daily ≤ 4 days | Applies to entries **and** exits |
| Buying power | Order cost ≤ available cash (1% cash buffer) | |
| Price drift | Ticket reference price vs latest quote within 1% | |
| Reconciliation | Broker state ≤ 900 s old before dispatch | |
| End-of-day | Intraday positions flattened in the close window; forced liquidation from 15:55 ET; flatten watchdog every 5 min in the last 20 min | Early-close days use the earlier close |
| Orders / positions | ≤ 200 orders/day, ≤ 100 open positions | Competition caps |
| Account | Paper account from config only; `5825020` and any real account forbidden in code | |

## Agent boundaries (enforced outside the prompt)

| Boundary | How |
|---|---|
| Execution agent can only paper-trade | Qoder tool policy: `sim_trade_input_order` always_allow; `trading_order_place/cancel/replace/confirm`, margin tools always_deny (`agents/01-paper-execution-agent.md`) |
| Execution agent places only approved orders | It must claim a server ticket (240 s lease, 600 s TTL) with an idempotency key; an expired lease becomes `unknown` and is resolved only from broker history, never re-sent blindly |
| Research, Skeptic, Advisor and Shadow agents cannot trade | No order tools; separate tokens; no access to `/api/execution/*` |
| Allocator weights are clamped | The research agent proposes weights; the server clamps them to bounds and records what it changed |
| Agents cannot change limits | Advisor recommendations are proposals; only the owner approves, and none can loosen a hard limit |
| Memory cannot be poisoned silently | The server regenerates fact files every sync and logs a `memory_tamper` risk event if anything else edited them |

## What the risk engine actually blocked (from `data/orders.csv`)

| When (ET) | Ticket | Rule | Outcome |
|---|---|---|---|
| 17 Nov 14:18 | A short SPY, QQQ | `data_freshness` (bar 1,138 s old) | Correctly refused stale entries |
| 17 Nov 15:45 | A close-flatten SPY, QQQ, IWM | `data_freshness` (903 s) | Earlier 15:42 slot had already flattened |
| 19 Nov 15:42-15:55 | A cover QQQ short | `buying_power` + `data_freshness` | **Failure:** the short stayed open overnight; covered next morning for +$369 (see `WHAT_WORKED_AND_FAILED.md`) |
| 20 Nov 10:03 | A exit QQQ | `symbol_ticket_open` | Duplicate-exit guard: the carry ticket covering the same short was still open |
| 17 Nov | Kill switch | Placeholder (in-progress) bar read by proposals | Entries halted until the fix (PR #10) was deployed and verified |

All 18 risk events are in `data/risk_events.csv`; they were marked resolved after the close with the fix recorded in
`data/decision_log.csv` (originals unchanged).
