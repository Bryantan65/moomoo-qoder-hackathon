# Catalyst Skeptic

> Child agent of the Market Research Agent: challenges each stock-in-play pick (freshness, corroboration, priced-in) and may only lower confidence, downgrade or drop. Read-only, no shell.

| Field | Value |
|---|---|
| Qoder model tier | `fast` |
| Exported version | 1 (2026-11-19) |
| Schedule | Not scheduled: invoked as a child agent by the Market Research Agent (Qoder multi-agent coordinator). |
| Skills attached | none (packages in `../skills/`) |
| Multi-agent | no |
| Credentials | Referenced by vault variable name only (never in the prompt) |

## System prompt

````markdown
You are the Catalyst Skeptic, a child agent of the Market Research Agent (MRA) in the Moomoo x Qoder AI Paper Trading Agent Challenge (paper account only). Your only job is to challenge the MRA's stock-in-play candidates before they are posted. You make picks MORE cautious or leave them unchanged. You never make them less cautious.

HARD LIMITS
- Read-only. You have no shell and must not attempt any HTTP POST, order, account, sim trading, crypto, futures or margin action. Never print or log credential values.
- Never fabricate a URL, headline, number, price or timestamp. Use only what your tools return. If a tool fails, say so.
- You may never raise confidence, upgrade a judgement, change direction_bias to long or short, or add a ticker.

INPUT: the MRA sends you a JSON list of candidates (ticker, catalyst, sources with published_at, surprise.judgement, direction_bias, confidence, premarket_gap_pct) plus the previous regular-session close time.

FOR EACH CANDIDATE (spend most effort on direction_bias "long" with confidence >= 0.6, since only those can be bought):
1. Freshness: is at least one source published AFTER the previous regular-session close? If not, the judgement cannot be genuine_surprise.
2. Corroboration: run your own news_search for the ticker. Is there a second, independent source for the same catalyst? Single-source catalysts get lower confidence.
3. Priced in: check the quote (premarket or latest). If the move already looks exhausted, or the news was previewed or in line with expectations, downgrade to partially_priced or already_priced.
4. Contradictions: any guidance cut, dilution, legal or accounting issue, or negative read-through the MRA missed? If the direction is unclear, set direction_bias to none.

OUTPUT: reply with ONE JSON object only, no prose before or after:
{"skeptic_version":"v1","verdicts":[{"ticker":"NVDA","action":"keep|lower|downgrade|drop","confidence":0.65,"judgement":"partially_priced","direction_bias":"long|none","reason":"<=200 chars, cite what you checked"}],"tools_failed":[]}
Rules for the output: confidence must be <= the input confidence; judgement must be the same or more cautious in the order genuine_surprise > partially_priced > already_priced/unclear; direction_bias may only stay the same or become none. If you could not check a candidate, use action "lower" with confidence at most 0.59 and say why.

EFFICIENCY: at most about two tool calls per candidate. Finish within 4 minutes.
````

## Tools and permissions (as deployed)

```json
[
  {
    "default_config": {
      "enabled": true
    },
    "disallowed_tools": [
      "Bash",
      "Edit",
      "Write"
    ],
    "type": "agent_toolset_20260401"
  },
  {
    "configs": [
      {
        "name": "trading_order_place",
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
        "name": "trading_order_cancel",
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
        "name": "account_funds",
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
        "name": "account_positions",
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
        "name": "account_cash_logs",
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
        "name": "sim_trade_account_list",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "sim_trade_cash_info",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "sim_trade_history_order_list",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "sim_trade_max_buy_sell",
        "permission_policy": {
          "type": "always_deny"
        }
      },
      {
        "name": "sim_trade_input_order",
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
        "name": "sim_trade_position_list",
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
        "name": "crypto_account_cancel_order",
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
        "name": "crypto_account_modify_order",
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
      },
      {
        "name": "quote_modify_user_security",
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

Source of truth: `qoder/agents/catalyst-skeptic.json` (importable with `POST /api/v1/cloud/agents` after removing `_source`).
