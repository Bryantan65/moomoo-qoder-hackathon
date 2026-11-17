# Two-agent architecture

Status 2026-11-17. Two operational Qoder Cloud Agents plus the deterministic Python risk engine. Order submission is
disabled; nothing in this document claims a routed order or a recurring cloud schedule.

## Roles

| Role | Surface | Tools | State |
| --- | --- | --- | --- |
| **Market Intelligence Agent** `agent_00vobltbb75s0ery4rsm` (v3) | Qoder Cloud Agent + local `market_intelligence` runner | moomoo MCP read-only (`quote_*`, `sim_trade_*` reads, news); all order, real-account and crypto tools `always_deny` | Cloud verified read-only; local runner active |
| **Paper Execution Agent** `agent_00vrpgifuhi4gd5os2ff` (v1) | Qoder Cloud Agent | moomoo MCP reads for account/position verification; `sim_trade_input_order`, `sim_trade_modify_order`, `sim_trade_cancel_order`, `trading_*`, `crypto_*`, `account_*` all `always_deny` | Configured, order submission **disabled** |
| Risk engine | `backend/app/risk.py` | none (pure Python, fail-closed) | Authoritative approval for any ticket |

Both cloud agents run in environment `env_00vobm0gl883md6x7prg` and receive the moomoo credential through vault
`vault_00voc9wsk8uf5ol42nt9`. The vault-backed MCP access was verified to work without the local CLI token and to survive
past the CLI's 2-hour access-token lifetime.

## Workflow

```
Market Intelligence Agent (cloud, read-only)
        │  fresh 30m bars, quotes, news context, shadow gate state
        ▼
market_intelligence.run_once (local engine role)
        │  Strategy A signal per fresh bar (signal_runner: refresh, stale reject, dedupe)
        │  Strategy B news/sentiment  (context only, never triggers)
        │  Strategy C gate state      (shadow, no trades)
        ▼
decisions(kind=market_intelligence_run) + agent_runs(agent=market-intelligence)
        │  proposals are NOT tickets
        ▼
Python risk engine  backend/app/risk.py  (deterministic, fail-closed, not an LLM)
        │  POST /api/execution/evaluate records an intent + evaluation; sends nothing
        ▼
Approved tickets  ExecutionEngine.submit  (control token required; delivery disabled)
        │  status blocked_disabled today
        ▼
Paper Execution Agent  (order tools denied until written authorization)
        │  sim_trade_input_order → broker id → cumulative fill report
        ▼
Competition paper account 5829922  →  reconciliation  →  database  →  dashboard
```

## What is deployed vs local

- Deployed: the two cloud agents above, the workspace vault, and the existing cloud environment. No forward templates,
  schedules, deployments or recurring sessions exist; the one-off verification session is billed per run.
- Local: the FastAPI backend, SQLite database, Strategy A/B/C modules, risk engine, gated execution engine and this
  runner. The cloud environment has `allowed_hosts: []` and package managers disabled, so a cloud agent cannot reach
  `127.0.0.1:8000`, the local database or the dashboard. Cloud output is collected and persisted by the local runner.

## Market Intelligence runner

`POST /api/agents/intelligence/run` (also `python -m app.signal_runner` for Strategy A only). Body:
`{symbols, as_of, refresh, include_news, include_strategy_c}`.

- Refresh is best effort with a 60 s cooldown and per-symbol error reporting.
- A 30m bar is fresh only within 2700 s (`watchdog.TIMEFRAME_LIMIT_SECONDS["30m"]`). Stale bars are rejected and listed,
  never relabelled.
- Proposals carry `strategy: "A"`, bar timestamp, ET bar time, close, bands, VWAP, sigma, data age and rationale.
- The run id is `mi_<newest bar ts>`; `agent_runs.id` is the primary key, so a repeated or overlapping trigger returns
  `duplicate` and records nothing twice. Strategy A signals are separately idempotent per bar.
- Proposals are never tickets; the module does not import the execution engine and writes no `paper_orders` row.
  A test enforces both properties.

## Verified boundaries

| Check | Evidence |
| --- | --- |
| No order tools in either cloud agent | `get_agent` shows `always_deny` for every order/real-account/crypto tool |
| Deterministic risk authority | `risk.py` only; execution engine calls it; LLM output cannot override |
| No ticket path without control token | `POST /api/execution/submit` → 503 when `CONTROL_TOKEN` is unset |
| Delivery disabled | `delivery_enabled=false`, `allow_order_submission=false` |
| Stale rejection | runner returns `stale` with no proposal; test `test_stale_bar_is_rejected_not_relabelled` |
| Duplicate suppression | `test_run_persists_once_per_bar_and_is_idempotent` |
| No execution side effects | `test_market_intelligence_never_imports_execution` |

## Cloud verification (2026-11-17 12:41Z, session `sess_00vrpqj29qy2onank87i`, 1.11 credits)

- Vault-backed MCP access worked with no local CLI token: 75 tools visible (69 `quote_*` plus `news_search`,
  `sim_trade_account_list`, `sim_trade_cash_info`, `sim_trade_history_order_list`, `sim_trade_max_buy_sell`,
  `sim_trade_position_list`, `trading_margin_ratio`); order and crypto tools were not exposed.
- Quotes resolved to the 2026-11-16 16:00 ET close (SPY 739.95, QQQ 661.75, IWM 272.94) at 12:41Z on 2026-11-17 —
  ~15.7 h old. The agent reported every symbol **stale** and emitted no proposal, matching the local freshness rule.
- `ktype=7` is 15-minute in the moomoo MCP schema and `ktype=8` is 30-minute; the local importer already maps `30m` to 8.
- Account 5829922 was confirmed visible; 5825020 was listed by the API but not queried.
- The cloud agent cannot reach `127.0.0.1:8000` (environment has no allowed hosts), so its proposal JSON is collected and
  persisted by the local runner, which is the only writer to the database and dashboard.

## Scheduling findings

`create_forward_schedule` accepts `cron`, `once`, `interval` and `manual` triggers with an IANA timezone, plus
`max_concurrent_runs` and `max_attempts`, and requires a forward template, an identity and an environment. No forward
template or identity exists in the workspace. Even if one were created, the cloud environment cannot reach the local
backend or database, so a scheduled cloud run would produce a transcript, not a persisted dashboard update. No schedule
has been created; doing so is billable and needs approval.

## Tonight's runbook (2026-11-17, all times SGT = UTC+8)

| Time | Step |
| --- | --- |
| 22:21 | CLI access token expires; `moomoo auth status` tests refresh; token file mtime changes = refresh works |
| 22:25 | `POST /api/data/import` or the runner's refresh pulls fresh 30m bars once the session opens |
| 22:30 | US regular session opens |
| 23:00 | First 30m candle completes |
| 23:05 | `POST /api/agents/intelligence/run` with `refresh=true`; expect `completed`, a fresh bar and 0–3 proposals; results appear on Agent Operations |
| 23:06 | Repeat the call; expect `duplicate` |

If the 22:21 refresh fails, the CLI needs a browser login before 22:30; the runbook must not use cached bars as fresh.
