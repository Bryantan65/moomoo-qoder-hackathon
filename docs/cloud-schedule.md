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
2. Refresh 30-minute bars with `market_data.import_intraday(symbol, "30m", max_pages=2)`, at most once per 60 s
   (`system_state.signal_runner.last_refresh`). A refresh failure is reported per symbol and the cached bars are still
   evaluated; the payload carries `refresh.status` and the errors.
3. Compute the Strategy A snapshot (bands, VWAP, σ, implied signal) from the stored bars.
4. Record a signal **only when the newest bar is fresh** (age ≤ 900 s). Writes one `signals` row per fresh symbol,
   deduplicated by `strategy, symbol, bar_ts, action, reason`.
5. Write one `decisions` row (`kind='signal_run'`) and one `agent_runs` row with the per-symbol snapshot, freshness and
   the refresh result.

Run outcomes:

| Status | Meaning | `actionable` |
| --- | --- | --- |
| `completed` | At least one fresh bar; signals recorded | true |
| `stale` | Bars exist but none is within the freshness limit; **no signal recorded** | false |
| `failed` | No bar with computable features | false |
| `skipped` | Market closed (weekend/holiday) | false |
| `duplicate` | Same bar as an earlier run; nothing written | false |

Safety and idempotency:

- The module never imports the execution engine and never evaluates or routes an order (`execution: "disabled"` in the
  payload). A completed-but-stale pass therefore cannot be mistaken for an actionable signal: it says `stale`,
  `actionable: false`, `signals_recorded: 0`, and writes no `signals` row.
- The run id is `signal_A_<newest bar ts>`. A repeated trigger for the same bar returns `duplicate` and writes nothing;
  a crashed run older than 20 minutes can be taken over.
- `data/.signal_runner.lock` (O_EXCL) blocks a second local process; a lock older than 15 minutes is treated as stale.
- `--no-refresh` exists for offline/tests; it never upgrades a stale bar to fresh.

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

## Smallest viable deployment (designed 2026-11-17, NOT created)

This is the minimum that could run the signal pass in the cloud with evidence rather than assumption. Nothing below has
been created, enabled or charged.

### Environment

| Requirement | Smallest setting | Why it is needed |
| --- | --- | --- |
| Runtime | Python 3.12, `git`, `bash` | Matches `backend/requirements.txt`; pandas/numpy only are needed for the signal math |
| Package installs | Enabled, or an image that already ships the requirements | The runner imports pandas, numpy and httpx; the existing `moomoo-challenge-cloud` has package managers disabled and no packages installed |
| Outbound hosts | `webapi.moomoo.com` | moomoo CLI Global API: `history_kline` is the bar refresh the runner now performs, and `auth status` gates it |
| Outbound hosts (optional) | `ai-news-search.moomoo.com` | Only if the news/intelligence refresh is added to the job; the signal pass does not call it |
| Outbound hosts (optional) | `pypi.org`, `files.pythonhosted.org` | Only when packages are installed at run time |
| moomoo CLI | Installed binary + headless sign-in, token store on the persistent volume | Without it the refresh step reports `unavailable` and evaluates cached bars; in a fresh cloud filesystem the cache is empty, so there is nothing to evaluate |
| Secrets | Repo token in a Vault; no `CONTROL_TOKEN` and no agent token needed | A signal-only pass writes no orders and touches no protected endpoint |
| Tools | `Bash`, `Read`, `Write` | Runs the module and writes the result artifact; no MCP, no browser |

This is deliberately smaller than "host the whole backend": no FastAPI process, no dashboard, no execution engine, no
MCP tools. The job is one Bash invocation of `python -m app.signal_runner` plus an artifact write.

### Data persistence

`settings.db_path` honours `TRADING_DB_PATH`, so persistence is a deployment choice, not a code change. Options, smallest
first:

1. **Persistent volume mounted at the DB path** — set `TRADING_DB_PATH=/mnt/data/trading.db`. The strongest option, but
   only if the environment actually attaches storage across runs; SQLite WAL needs a real filesystem, not object storage.
2. **Artifact commit, no volume** — the module already returns the full run payload (status, `actionable`,
   `signals_recorded`, `stale`, `refresh`, per-symbol snapshots). Write it to `artifacts/signal_run_<run_id>.json` and
   commit with a Vault-scoped token. This preserves evidence but does **not** update the local dashboard: there is no
   import endpoint today, so the artifact route would need one small, reviewed `POST /api/signals/import` before cloud
   runs could count as live signal data.
3. **Cloud-hosted backend** — largest blast radius (a network-reachable API with an order gate). Not the smallest option
   and not proposed.

Until option 1 is verified or option 2's import endpoint exists, a cloud run can compute but cannot persist into the
competition record. That distinction must be stated in reports, not papered over.

### Scheduling

| Field | Value |
| --- | --- |
| Trigger | `cron` `0,30 4-20 * * 1-5`, `America/New_York` |
| Window | `start_at` 2026-11-17, `stop_at` 2026-11-28 |
| `max_concurrent_runs` / `max_attempts` | 1 / 1 |
| `timeout_ms` / `session_mode` | 600000 / `new_session` |
| Refresh | Default on; a 60 s cooldown in `system_state` prevents a manual re-trigger from hammering the CLI |

Half-hour cadence matches the 30-minute bars plus the ~10 s refresh; every trigger after a new bar is a new run id, and a
repeat trigger for the same bar returns `duplicate` and writes nothing. The CLI's 7-day recurring-task expiry does not
apply to the Forward schedule API, but that has not been exercised; verify before relying on it for a 12-day window.

### Activation checklist (each step needs the previous one)

1. Written approval for a recurring paid run.
2. Create the purpose-built environment with the settings above; keep `moomoo-challenge-cloud` untouched.
3. Manual single run; confirm `completed` with a fresh bar, or `stale` with the age stated. Then run again and confirm
   `duplicate`.
4. Confirm persistence: the row written by run 1 is visible to run 2.
5. Only then create the cron trigger; verify the first two scheduled runs against §"Operational checks".

Platform pricing for scheduled runs has not been quoted anywhere in this repository, so no cost estimate is given.
`DECISIONS.md` §7 requires approval before any paid recurrence.

## Operational checks after activation

- First run: confirm `agent_runs` shows `completed`, a non-empty summary and the expected bar timestamps.
- Confirm a second trigger for the same bar returns `duplicate` and does not duplicate signals.
- Confirm a holiday run records `skipped`.
- Only after three consecutive clean runs on real bars should order delivery be discussed — and even then only with the
  separate written authorization that `DECISIONS.md` §1 requires.
