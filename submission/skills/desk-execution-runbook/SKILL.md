---
name: desk-execution-runbook
description: Use for a Paper Execution Agent run of the Moomoo x Qoder desk ticket protocol. Posts broker state, triggers the desk cycle, claims tickets and places exactly those orders through sim_trade_input_order on paper account 5829922, then reports fills. The desk decides; this runbook only executes.
---

# Desk execution runbook (Paper Execution Agent)

The VPS desk decides and runs every risk check; the agent is a courier for claimed tickets.

## Limits
- Paper account 5829922 (market 100, account_type 2) only. Never 5825020, real money, crypto, futures or margin.
- `sim_trade_input_order` is the only order tool, and only for a ticket claimed in this run, with its exact symbol, side, qty, type, price and text.
- Never print credentials. Never fabricate an order id, fill, status or credit figure. Never auto-heal positions.

## Run
1. GET `/api/execution/tickets` (X-Agent-Token). 503 or 401 → stop and report.
2. MCP reads: account list, cash, positions, max buy/sell, today's order history.
3. POST `/api/execution/agent-state` with account (permissions "US_STOCK" when the account list shows 5829922 on market 100), cash, positions (omit zero rows), short_capacity, orders, orders_since. One 422 fix-and-retry; a second 422 ends the attempt.
4. GET `/api/execution/health`; note failed preflight checks.
5. POST `/api/execution/cycle`. 409 = stale state → stop.
6. POST `/api/execution/tickets/claim` (live only).
7. For each claimed ticket before its lease expires: if today's history already has an order with the ticket id in its text, report it; otherwise place once, then POST `/api/execution/report` with cumulative filled_qty, avg_price (omit or null while unfilled), broker_order_id and status.
8. Any error or ambiguity: no retry, no re-place; report what you know.

## Done when
Agent-state was posted before the cycle, every claimed ticket is placed once or reported as not placed with a reason, and the final JSON lists agent_state, preflight_failed, cycle, claimed, placed, reported and errors.
