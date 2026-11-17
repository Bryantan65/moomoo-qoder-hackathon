# Paper Execution Agent — build, dry-run switch and operating notes

Status 2026-11-18. This is the Qoder Cloud Agents half of the ticket path in
[`docs/auto-execution.md`](auto-execution.md). It places nothing today: the agent-level dry-run switch is on, the MCP
order tools are denied at tool level, and the VPS keeps `allow_order_submission=false`, `automation_enabled=false` and
`require_human_approval=true`.

Agent: `agent_00vrpgifuhi4gd5os2ff` (Paper Execution Agent, v4), environment `env_00vobm0gl883md6x7prg`, vault
`vault_00voc9wsk8uf5ol42nt9`. Version 4 adds the dry-run protocol below and extends the always-deny list to every
`trading_*` order tool and `trading_margin_ratio` in the moomoo toolset.

## The dry-run switch

`EXECUTION_DRY_RUN` is read at the start of every run.

| Value | Meaning |
| --- | --- |
| unset, empty, `1`, `true`, anything else | **dry-run** (default). No order tool may be called. |
| exactly `0`, `false` or `off` | live-request mode. Tool-level policy still denies every order tool until the owner changes it. |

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

All cloud calls returned curl exit 0 with empty stderr, so the workspace environment's empty `allowed_hosts` does not
block egress to the desk. The last two rows are the scoping working: the same credential that reaches `/api/execution/*`
is refused on the rest of the site.

What the probes prove: the desk is reachable over HTTPS from a Qoder Cloud session, and an authenticated request
passes Caddy and reaches FastAPI — the `404` carries FastAPI's JSON error shape, whereas Caddy answers `401` with an
empty body when credentials are missing. What they do not prove: the `503` in PR #5 point 5, because the deployed
build has no `/api/execution/tickets` route.

That `404` is the deployment gap, not a credential problem. `origin/main` (the deployed branch) registers
`/api/execution/agent-state` and `/api/execution/report` only; `/api/execution/tickets` exists only on
`origin/auto-execution`, and no deployment of that branch is recorded in `IMPLEMENTATION_LOG.md` Session 22. To get the
`503` in PR #5 point 5, the deployed app must run the `auto-execution` build with `EXECUTION_AGENT_TOKEN` unset.

### Credits per run

Three manual dry-run sessions on 2026-11-18, agent v4, environment `env_00vobm0gl883md6x7prg`, fast model, vault
attached, `EXECUTION_DRY_RUN=1`. Credits are the session `usage` records, not estimates.

| Run | Session | Scope | Model credits | Sandbox credits | Total | Active |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `sess_00vskx4oeat4x3rvnl4v` | credential presence check, early exit | 0.61 | 0.01 | **0.62** | 3.1 s |
| 2 | `sess_00vskyiwfaps1i3chury` | presence check + 6 MCP reads | 11.57 | 0.06 | **11.64** | 22.3 s |
| 3 | `sess_00vsl2tzmw16oe0mmc7m` | presence check + 6 MCP reads | 10.21 | 0.05 | **10.27** | 18.6 s |

Mean of all three runs: **7.51 credits**. Mean of the two full-scope runs: **10.96 credits** (10.27–11.64).

The runs deliberately skipped every desk POST (no credentials, and dry-run posts nothing), so a live-path run will cost
more than 10.96; that figure is a floor, not a forecast. It is also roughly ten times a Market Intelligence run (1.11
credits) because the PEA carries a long system prompt and pays for six MCP results in context.

### Projection

Remaining competition trading days from 2026-11-18 inclusive: 18, 19, 20, 23, 24, 25 and 27 November (27 is a 13:00 ET
early close; 26 November is Thanksgiving and 28 November is a Saturday). That is 7 days, or 6 if the first scheduled day
is 2026-11-19.

At the documented cadence of 12 runs plus 3 flatten-window runs per day, using the full-scope mean:

| Runs/day | Credits/day | 7 days | 6 days |
| --- | --- | --- | --- |
| 15 × 10.96 | 164 | 1,151 | 986 |
| 15 × 10.27 (low) | 154 | 1,078 | 924 |
| 15 × 11.64 (high) | 175 | 1,222 | 1,047 |

No schedule was created. At these rates a paid schedule is a material spend and needs the owner's written approval
before it is enabled (DECISIONS.md §7).


## Operating notes

- Nothing here creates a schedule. A recurring paid schedule needs explicit owner approval (DECISIONS.md §7).
- Go-live still requires the VPS to run the `auto-execution` build, a real `EXECUTION_AGENT_TOKEN`, the supervised
  approval file and the owner's separate written approval; see `docs/auto-execution.md` § Go-live sequence.
- Rollback: `desk-halt`, wait until flat, then remove the approval file, restore the safe flags, clear the agent token
  and pause the schedule. The agent never flattens by guessing; it reports broker facts.
