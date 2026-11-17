# Paper Execution Agent — build, dry-run switch and operating notes

Status 2026-11-18 (go-live). This is the Qoder Cloud Agents half of the ticket path in
[`docs/auto-execution.md`](auto-execution.md). Since the owner-approved go-live (DECISIONS.md, PR #8) the agent runs in
live-request mode on a recurring schedule, `sim_trade_input_order` is allowed at tool level, and every other order,
account and crypto tool stays denied. The VPS keeps the go-live config (`mode=paper`, `allow_order_submission=true`,
`automation_enabled=true`, `require_human_approval=false`) behind `assert-safe-flags` and the approval file.

Agent: `agent_00vrpgifuhi4gd5os2ff` (Paper Execution Agent, v6), environment `env_00vobm0gl883md6x7prg`, vault
`vault_00voc9wsk8uf5ol42nt9`. Version 6 pins the exact agent-state schema in the prompt; v5 enabled
`sim_trade_input_order` and kept `sim_trade_cancel_order`, `sim_trade_modify_order`, `trading_order_*`,
`trading_margin_ratio`, every `account_*` and every `crypto_*` tool at `always_deny`.

## Recurring schedule

Four Qoder Cloud deployments run with the owner's PC off (cloud-side cron, `America/New_York`, `EXECUTION_DRY_RUN=0`):

| Deployment | Cron | Fires |
| --- | --- | --- |
| `dep_00vsoskb46hvkwcqj5kz` | `3,33 10-15 1-25,28-31 * 1-5` | :03/:33, 10:03–15:33 |
| `dep_00vsp45l6jchsxk0e6zq` | `42,47,52 15 1-25,28-31 * 1-5` | 15:42/47/52 |
| `dep_00vsp4e5zzcao7kcv0il` | `3,33 10-12 27 11 *` | 2026-11-27 only, 10:03–12:33 |
| `dep_00vsp4moqiakg7gco669` | `42,47,52 12 27 11 *` | 2026-11-27 only, 12:42/47/52 |

The deployment API has no `max_concurrent_runs`, `max_attempts`, start/stop window or holiday calendar; concurrency is
handled by the atomic claim and the 240 s lease, and 2026-11-26 plus the 27 November early close are excluded with
day-of-month. Scheduled runs fire three minutes after a 30-minute bar close, inside the 900 s `data_freshness` limit.

## The dry-run switch

`EXECUTION_DRY_RUN` is read at the start of every run.

| Value | Meaning |
| --- | --- |
| unset, empty, `1`, `true`, anything else | **dry-run** (default). No order tool may be called. |
| exactly `0`, `false` or `off` | live-request mode. Only `sim_trade_input_order` is permitted, and only for a ticket claimed in the same run; every other order tool stays denied. |

Dry-run stops before `sim_trade_input_order` and does not claim at all, even when the open list is empty: a claim
moves the ticket to `dispatching` and a lapsed lease is recorded as `unknown` (still exposure, never re-sent), so the
dry-run reads `GET /api/execution/tickets` instead and lists what a live run would claim. The run output always states
`dry_run` and `orders_placed`; the latter must be `0` while dry-run is on.

## Credentials

- `DESK_BASE_URL` — default `https://desk.15-235-140-46.sslip.io`.
- Dashboard basic auth — injected into the session as environment-variable credentials from the Qoder vault. The agent
  may list variable **names** to find the pair; it never prints, echoes or logs the values. Since 2026-11-17 the vault
  holds a dedicated user, `qoder-agent`, whose Caddy access is scoped to `/healthz` and `/api/execution/*`; the operator's
  own `desk` user keeps the rest of the site. A valid `qoder-agent` pair returns `401` on `/` and `/api/health`, which is
  the scoping working, not a bad password.
- `EXECUTION_AGENT_TOKEN` — sent as `X-Agent-Token`. The reachability check in PR #5 point 5 uses the literal `test`.
  Without a real token the server answers `503 Agent reporting is disabled`, which is the expected result today.

No credential is written to the repository, the transcript or a report file.

Caveat observed 2026-11-17: a vault `environment_variable` credential is not hidden from the control plane. Creating a
session returns the injected pair in cleartext in the session record's `environment_variables`, so the agent password is
readable by anyone who can read session records. The mitigation in place is scope, not secrecy: the session pair belongs
to `qoder-agent`, which Caddy admits only on `/api/execution/*`. Rotate it whenever a session record has been shared
outside that trust boundary. The Qoder console's Add-credential dialog offers only Static Bearer and MCP OAuth; the pair
was created through `POST /api/v1/cloud/vaults/{vault_id}/credentials` with `{"auth":{"type":"environment_variable",
"secret_name": ..., "secret_value": ...}}`.

## Reachability check (PR #5 point 5)

From a Qoder Cloud run, over HTTPS through Caddy:

1. `GET /healthz` (no basic auth) → `200`.
2. `GET /api/execution/tickets` with `X-Agent-Token: test` → `503` `{"detail":"Agent reporting is disabled: set
   EXECUTION_AGENT_TOKEN on the server"}` when the server has no agent token. The status proves the request passed
   Caddy's basic-auth login and reached FastAPI, because Caddy answers `401` without credentials and FastAPI answers
   `503` only from `require_agent_token`.

A deployment that predates the `auto-execution` branch has no `/api/execution/tickets` route and answers `404`; that is
reported as-is rather than treated as success.

## Agent protocol (one run)

0. Reachability: `GET /healthz`, then `GET /api/execution/tickets` with the agent token. Record status and latency.
1. MCP reads (paper tools only): `sim_trade_account_list`, `sim_trade_cash_info`, `sim_trade_position_list`,
   `sim_trade_max_buy_sell` (`order_type=3`) for SPY/QQQ/IWM, `sim_trade_history_order_list` from 00:00 ET today.
2. `POST /api/execution/agent-state` with `account`, `cash`, `positions`, `short_capacity`, `orders`, `orders_since`.
   Only account `5829922` (market 100, type 2). Missing fields are reported as `unreported`, never invented.
3. `POST /api/execution/cycle`. `409` means stale broker state: stop and report stale.
4. `POST /api/execution/tickets/claim` with `{"agent_id": "<run id>", "limit": 10}`. Exits come first. Dry-run never
   claims while the open list is non-empty.
5. Per claimed ticket, before `lease_expires_at`: if today's history already contains an order whose text contains
   the ticket id, report that order instead of placing. Otherwise place `sim_order` once via `sim_trade_input_order`,
   keeping `text` exactly (it carries the ticket id). Then `POST /api/execution/report` with cumulative `filled_qty`,
   `avg_price`, `broker_order_id`, `status`. Dry-run records `would_place` and reports nothing.
6. On any error or timeout: do not retry. Post state again next run; the VPS resolves through order history.
7. Never place anything not in a claimed ticket. Never touch 5825020, a real-money account or crypto.

## Cost measurement

Three manual dry-run sessions on 2026-11-18, same prompt, vault attached, environment
`env_00vobm0gl883md6x7prg` (fast model). Per-run credits come from the session `usage` record, not from an estimate.
The projection uses the measured mean and the remaining competition trading days; the suggested cadence in
`docs/auto-execution.md` is 12 scheduled runs plus three flatten-window runs ≈ 15 per day.

### Reachability — what was observed

| Probe | From | Status | Latency |
| --- | --- | --- | --- |
| `GET /healthz` (no credentials) | Windows workstation, 2026-11-18 | `200`, body `ok` | 32 ms |
| `GET /api/execution/tickets` (no credentials) | Windows workstation | `401`, empty body, Caddy `Basic realm="restricted"` | 34 ms |
| `GET /api/health` (no credentials) | Windows workstation | `401` | 29 ms |
| `GET /healthz` (no credentials) | Qoder Cloud session `sess_00vsltmnkp0qp0jt9w0h`, 2026-11-17 18:40 UTC | `200`, body `ok` | 57 ms |
| `GET /healthz` (basic auth from vault) | same cloud session | `200`, body `ok` | 52 ms |
| `GET /api/execution/tickets` (basic auth + `X-Agent-Token: test`) | same cloud session | `404`, body `{"detail":"Not Found"}` | 58 ms |
| `GET /healthz` (no credentials) | Qoder Cloud session `sess_00vsmx89rg2kgwue5kq4`, 2026-11-17 18:53 UTC, user `qoder-agent` after rotation | `200`, body `ok` | 70 ms |
| `GET /api/execution/tickets` (`qoder-agent` + `X-Agent-Token: test`) | same session | `404`, body `{"detail":"Not Found"}` | 62 ms |
| `GET /api/health` (`qoder-agent`) | same session | `401`, empty body | 55 ms |
| `GET /` (`qoder-agent`) | same session | `401`, empty body | 52 ms |
| `GET /api/execution/tickets` (live run `sess_00vsp5b5h7sapdabb1pn`, 19:18 UTC) | Qoder Cloud, `def225b` deployed | `200`, `{"open":[],"window":{...}}` | 78 ms |
| `POST /api/execution/agent-state` | same run | `200`, `{"stored":true}` | 86 ms |
| `POST /api/execution/cycle` | same run | `200`, `detail.status: ok`, 2 blocked proposals | 425 ms |
| `POST /api/execution/tickets/claim` | same run | `200`, `claimed: []` | 74 ms |
| `GET /api/execution/health` | same run | `401`, Caddy `Basic realm="restricted"` | 58 ms |

All cloud calls returned curl exit 0 with empty stderr, so the workspace environment's empty `allowed_hosts` does not
block egress to the desk. The `qoder-agent` credential reaches agent-state, cycle, report, tickets and tickets/claim,
and is refused on the rest of the site, including `/api/execution/health`.

The 18:40/18:53 UTC probes hit a deployment that predated the ticket routes and answered `404`; `origin/main` now
carries the `auto-execution` build (`def225b`) and the same route answers `200`. The `503` in PR #5 point 5 remains the
expected answer only where `EXECUTION_AGENT_TOKEN` is unset on the server, which is no longer the deployed state.

### Credits per run

Three manual dry-run sessions on 2026-11-18, agent v4, environment `env_00vobm0gl883md6x7prg`, fast model, vault
attached, `EXECUTION_DRY_RUN=1`. Credits are the session `usage` records, not estimates.

| Run | Session | Scope | Model credits | Sandbox credits | Total | Active |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `sess_00vskx4oeat4x3rvnl4v` | credential presence check, early exit | 0.61 | 0.01 | **0.62** | 3.1 s |
| 2 | `sess_00vskyiwfaps1i3chury` | presence check + 6 MCP reads | 11.57 | 0.06 | **11.64** | 22.3 s |
| 3 | `sess_00vsl2tzmw16oe0mmc7m` | presence check + 6 MCP reads | 10.21 | 0.05 | **10.27** | 18.6 s |

Mean of all three runs: **7.51 credits**. Mean of the two full-scope runs: **10.96 credits** (10.27–11.64).

The dry runs deliberately skipped every desk POST, so they are a floor. Two live runs measured on the same day
(`EXECUTION_DRY_RUN=0`, agent v5/v6):

| Run | Session | Scope | Model credits | Sandbox credits | Total | Active |
| --- | --- | --- | --- | --- | --- | --- |
| 4 | `sess_00vsnxj1g58u8oy5f09n` | pre-fix: 4 × 422 agent-state retries, 6 MCP reads, cycle, claim | 31.28 | 0.19 | **31.47** | 63.5 s |
| 5 | `sess_00vsp5b5h7sapdabb1pn` | clean: 1 state post, 6 MCP reads, health probe, cycle, claim | 32.03 | 0.22 | **32.25** | 73.9 s |

A live run costs about **32 credits**, roughly three times the dry-run floor: the extra model turns (schema-shaped JSON,
one desk round-trip per step) dominate, not the sandbox. Per-run credits from the scheduled fires are recorded in the
PR discussion for the go-live session.

### Projection

Remaining competition trading days from 2026-11-18 inclusive: 18, 19, 20, 23, 24, 25 and 27 November (27 is a 13:00 ET
early close; 26 November is Thanksgiving and 28 November is a Saturday). That is 7 days, or 6 if the first scheduled day
is 2026-11-19.

The approved cadence (12 + 3 runs/day) at the measured live-run cost:

| Runs/day | Credits/day | 7 days | 6 days |
| --- | --- | --- | --- |
| 15 × 32.25 | 484 | 3,387 | 2,903 |
| 15 × 31.47 (low) | 472 | 3,304 | 2,832 |

That is roughly three times the approved ≈165 credits/day (≈1,150 total). The schedule is live as approved; the owner
will set the cadence on 2026-11-18 after the first scheduled runs report actual usage.


## Operating notes

- The schedule exists and is active (four deployments above). Pause or archive a deployment to stop spend; the VPS
  `desk-halt` stops everything immediately.
- Scheduled runs fire at :03/:33, three minutes after the 30-minute bar close, so the 900 s `data_freshness` check
  passes. A manual run between bar closes can be denied for staleness even when the signal is valid — that is the check
  working, not a bug.
- Go-live requirements are met on the VPS (`def225b`, real `EXECUTION_AGENT_TOKEN`, root-owned approval file, guard
  reports "GO-LIVE flags verified"); see `docs/auto-execution.md` § Go-live sequence.
- Rollback: `desk-halt`, wait until flat, then remove the approval file, restore the safe flags, clear the agent token
  and pause the deployments. The agent never flattens by guessing; it reports broker facts.
