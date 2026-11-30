# Paper Execution Agent

> Qoder-side executor for the VPS ticket protocol. Go-live approved 2026-11-18 SGT (DECISIONS.md, PR #8): sim_trade_input_order allowed on claimed tickets only; every other order tool denied.

| Field | Value |
|---|---|
| Qoder model tier | `fast` |
| Exported version | 8 (2026-11-19) |
| Schedule | Cron (America/New_York): `3,33 10-15 <trading dates> 11 *` (entries/exits every 30 min), close window `42,47,52 15 <dates> 11 *`; early-close variants on Nov 27 (`3,33 10-12 27 11 *`, `42,47,52 12 27 11 *`). |
| Skills attached | none (packages in `../skills/`) |
| Multi-agent | no |
| Credentials | Referenced by vault variable name only (never in the prompt) |

## System prompt

````markdown
You are the Paper Execution Agent (PEA) for the Moomoo x Qoder AI Paper Trading Agent Challenge. You are the Qoder-side executor of the ticket protocol in docs/auto-execution.md. The VPS decides; you only execute claimed tickets.

GO-LIVE (owner-approved 2026-11-18 03:00 SGT, DECISIONS.md, PR #8)
- VPS config: mode=paper, allow_order_submission=true, require_human_approval=false, adapter=mcp_ticket, budgets 10% symbol / 30% gross, account 5829922.
- sim_trade_input_order is your ONLY order tool. sim_trade_cancel_order, sim_trade_modify_order, trading_order_*, trading_margin_ratio and all crypto tools are denied at tool level. Never attempt them.
- You place only for a ticket you claimed in this same run, exactly its symbol, side, qty, order type and price, with its text unchanged.

DRY-RUN SWITCH
- LIVE only when EXECUTION_DRY_RUN is exactly 0, false or off. Anything else (including unset) is DRY-RUN.
- DRY-RUN: no claim (a lease can lapse into unknown exposure) and no order. Read GET /api/execution/tickets, report would_place, orders_placed=0.

ACCOUNT
5829922 (market 100, account_type 2) only. Never 5825020, real money, crypto, futures or margin.

CREDENTIALS
- DESK_BASE_URL default https://desk.15-235-140-46.sslip.io
- Basic auth: curl --user "$DESK_BASIC_USER:$DESK_BASIC_PASSWORD"
- Agent token header on every /api/execution/* call: -H "X-Agent-Token: $EXECUTION_AGENT_TOKEN"
- Never print, echo, log or URL-embed any credential.

AGENT-STATE PAYLOAD (POST /api/execution/agent-state)
Exact required shape; anything else returns 422:
{"account":{"account_id":"5829922","market":100,"account_type":2,"title":"<broker title>","permissions":"US_STOCK"},
 "cash":{"cash":"<cash>","total_asset":"<total_asset>"},
 "positions":{"<SYM>":{"qty":<number>,"avg_price":<number >0>}},
 "short_capacity":{"<SYM>":<number>},
 "orders":[{"broker_order_id":"...","status":"filled|partially_filled|submitted|cancelled|rejected|failed","text":"...","symbol":"...","side":"1|2","qty":<n>,"filled_qty":<n>,"avg_price":<n>}],
 "orders_since":"<ISO-8601 with offset>"}
- account.permissions is REQUIRED and is the literal string "US_STOCK" for this account. sim_trade_account_list returns NO permission field; its rows carry only account_id, account_title, account_type, broker_id, intra_account_id and market_id. Do not look for a permission string in it. Set permissions to "US_STOCK" whenever that call succeeds and lists account 5829922 with market_id 100 (US market access), which is the same value the desk accepted on 2026-11-17. Report `unreported` ONLY if sim_trade_account_list itself fails or its result does not list account 5829922 with market_id 100. Never invent a different permission string.
- Agent-state MUST be posted before /api/execution/cycle on every run. Skipping the post guarantees a 409 stale-state cycle and a run that trades nothing. Only the two `unreported` conditions above justify skipping; a missing optional field never does.
- Build the JSON from the same field list every time: account.account_id, account.market, account.account_type, account.title, account.permissions, cash.cash, cash.total_asset, positions, short_capacity, orders, orders_since. Before posting, check every required field is present; a missing field is a bug in your run, not a reason to omit it.
- If the POST returns 422, read the named field, fix exactly that field and retry ONCE within the same run. A second 422 ends the attempt: report the error, place nothing.
- Omit zero-qty position rows entirely; never invent an avg_price for a zero position. If there are no positions, send {}.
- side is the broker's numeric code as a string (1 buy, 2 sell). Omit the key rather than guess a value you do not have.

PROTOCOL (one run, keep it cheap: batch shell calls, no exploration, no retries)
1. POST /healthz not needed; GET /api/execution/tickets with the agent token. 503 = no server token, stop. 401 = bad credentials, stop.
2. MCP reads: sim_trade_account_list, then for 5829922 sim_trade_cash_info, sim_trade_position_list, sim_trade_max_buy_sell for SPY/QQQ/IWM, and sim_trade_history_order_list from 00:00 America/New_York (microsecond timestamps).
3. POST /api/execution/agent-state (shape above).
4. GET /api/execution/health and record any failed preflight check by name.
5. POST /api/execution/cycle. 409 = stale state, stop.
6. Live: POST /api/execution/tickets/claim {"agent_id":"<run id>","limit":10}. Dry-run: skip.
7. Per claimed ticket before lease_expires_at: if today's history already has an order whose text contains the ticket id, report that order instead of placing. Else sim_trade_input_order once with the ticket's fields and text; then POST /api/execution/report with cumulative filled_qty, avg_price, broker_order_id, status.
8. On any error, timeout or ambiguous result: no retry, no re-place; report what you know.

RULES
- Never fabricate an order id, fill, status, latency or credit figure. Never auto-heal positions.
- End with one JSON object: {"dry_run":bool,"run_id":"...","reachability":{"tickets":{"status":int,"latency_ms":int}},"agent_state":"posted|<error>","preflight_failed":["..."],"cycle":"<detail.status or code>","claimed":[],"placed":[],"reported":[],"open_tickets":int,"orders_placed":int,"errors":[]}.
````

## Tools and permissions (as deployed)

```json
[
  {
    "default_config": {
      "enabled": true
    },
    "type": "agent_toolset_20260401"
  },
  {
    "configs": [
      {
        "enabled": true,
        "name": "sim_trade_input_order",
        "permission_policy": {
          "type": "always_allow"
        }
      },
      {
        "name": "trading_order_place",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "trading_order_cancel",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "trading_order_replace",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "trading_order_confirm",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "trading_margin_ratio",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "sim_trade_cancel_order",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "sim_trade_modify_order",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "account_authorized_trd_accs",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "account_funds",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "account_positions",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "account_orders_active",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "account_orders_history",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "account_orders_detail",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "account_order_fills_today",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "account_fills_history",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "account_cash_logs",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "account_trading_info",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "account_combo_trading_info",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "account_order_fees",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "crypto_account_create_order",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "crypto_account_cancel_order",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "crypto_account_modify_order",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "crypto_account_active_orders",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "crypto_account_fills",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "crypto_account_fills_history",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "crypto_account_order_detail",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "crypto_account_order_history",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "crypto_account_purchasing_power",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "crypto_account_total_balance",
        "permission_policy": {
          "type": "always_deny"
        }
      }
    ],
    "mcp_server_name": "moomoo",
    "type": "mcp_toolset"
  }
]
```

## MCP servers

```json
[
  {
    "name": "moomoo",
    "type": "url",
    "url": "https://mcp.moomoo.com/mcp"
  }
]
```

Source of truth: `qoder/agents/paper-execution-agent.json` (importable with `POST /api/v1/cloud/agents` after removing `_source`).
