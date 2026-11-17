# Scheduled signal-only runs

Status: **implemented and verified locally; no cloud schedule has been created.** Creating a Qoder Cloud Agents
schedule (or any recurring paid run) requires explicit user approval — see `DECISIONS.md` §7.

## Audit (2026-11-17, read-only)

| Resource | Result |
| --- | --- |
| Forward schedules | none (`list_forward_schedules` → empty) |
| Forward templates | none |
| Forward environments | none |
| Cloud environments | 1 — `moomoo-challenge-cloud` (`env_00vobm0gl883md6x7prg`, created 2026-11-16): networking `limited`, `allowed_hosts: []`, `allow_mcp_servers: false`, `allow_package_managers: false`, no packages configured |
| Agents | 1 — `Market Research Agent` (`agent_00vobltbb75s0ery4rsm`, v2): moomoo MCP read-only, every order/account tool `always_deny` |
| Vaults | not inspected for this document; a repo token must live in a Vault, never in a template field |
| Cloud runs | none recorded |

## What the platform supports (from the QCA Forward Schedule API schema)

- Trigger types: `cron`, `once`, `interval`, `manual`, with an IANA `timezone` plus optional `start_at` / `stop_at`.
- `execution`: `session_mode`, `max_concurrent_runs`, `max_attempts` (1–2), `timeout_ms`.
- A trigger that would exceed `max_concurrent_runs` is recorded as **skipped** (`concurrency_limit_reached`) — runs do
  not stack.
- Templates bind an environment, model, tools, skills, MCP servers, vaults and (if needed) GitHub repositories. Creating a
  template does not start anything.
- The Qoder **CLI** scheduled-task reference documents 5-field cron in local time with **no 60-minute minimum**, jitter
  ≤10% of the interval (cap 15 min), 7-day auto-expiry for recurring tasks and a single-process file lock. The earlier
  "cloud cannot do 30 minutes" claim was incorrect and has been removed from the README.

## The job itself: `backend/app/signal_runner.py`

`python -m app.signal_runner` (or `POST /api/signals/run`) performs one pass:

1. Resolve the exchange session (`market_calendar`). A weekend/holiday records a `skipped` run and stops.
2. Take the newest 30-minute bar per symbol in the configured universe and compute the Strategy A snapshot (bands, VWAP,
   σ, implied signal) from stored bars only.
3. Write one `signals` row per symbol (deduplicated by `strategy, symbol, bar_ts, action, reason`).
4. Write one `decisions` row (`kind='signal_run'`) and one `agent_runs` row with the per-symbol snapshot and freshness.

Safety and idempotency:

- The module never imports the execution engine and never evaluates or routes an order (`execution: "disabled"` in the
  payload).
- The run id is `signal_A_<newest bar ts>`. A repeated trigger for the same bar returns `duplicate` and writes nothing;
  a crashed run older than 20 minutes can be taken over.
- `data/.signal_runner.lock` (O_EXCL) blocks a second local process; a lock older than 15 minutes is treated as stale.
- A stale bar is reported (`fresh: false`, `bar_age_seconds`), never hidden. Missing bars produce `status: failed`, not a
  fabricated signal.

Verified locally 2026-11-17 05:15 ET (premarket): run `signal_A_1794862800`, `3/3 symbols evaluated; 3 new signal(s);
stale: SPY, QQQ, IWM` (last bars 2026-11-16 16:00 ET — correct for premarket). The immediate re-run returned `duplicate`.

## Prepared configuration (NOT created)

| Field | Value | Why |
| --- | --- | --- |
| Trigger | `cron` `0,30 4-20 * * 1-5`, `America/New_York` | Half-hour grid across the 4:00–20:00 ET paper window |
| `start_at` / `stop_at` | 2026-11-17 / 2026-11-28 | Competition window only |
| `execution.max_concurrent_runs` | 1 | No overlapping passes |
| `execution.max_attempts` | 1 | A retry is a duplicate by design, but keep it explicit |
| `execution.timeout_ms` | 600000 | One pass reads cached bars; 10 min is generous |
| `execution.session_mode` | `new_session` | No state carried between passes |
| Tools | `Bash`, `Read`, `Write` only | Runs the runner and writes the log; no browser, no MCP |
| MCP servers | none | Signal computation must not depend on a live quote call |
| Repository | private repo mounted read-only where supported; token from a Vault | The runner ships with the code |
| Initial event | "Run `python -m app.signal_runner` once in backend/. Report the JSON status, the run id, per-symbol implied signals and any stale flags. Do not evaluate or route orders." | Signal-only |

Open preconditions before creation:

1. User approval for a cloud schedule (any paid run).
2. A cloud environment that can actually run the job. The existing `moomoo-challenge-cloud` environment has package
   managers and all network hosts disabled, so it cannot `pip install -r requirements.txt` and cannot reach anything.
   Either reconfigure its networking/packages or create a purpose-built environment with Python 3.12 and the
   repository mounted; both are separate, reviewable changes.
3. An identity and a Vault holding the repository token — never placed in a template field.
4. Confirmation that the cloud filesystem persists `data/trading.db` between runs, or that the run posts its result to
   the local API instead. If neither holds, the cloud run can compute but not persist — that must be stated, not papered
   over.

## Operational checks after activation

- First run: confirm `agent_runs` shows `completed`, a non-empty summary and the expected bar timestamps.
- Confirm a second trigger for the same bar returns `duplicate` and does not duplicate signals.
- Confirm a holiday run records `skipped`.
- Only after three consecutive clean runs on real bars should order delivery be discussed — and even then only with the
  separate written authorization that `DECISIONS.md` §1 requires.
