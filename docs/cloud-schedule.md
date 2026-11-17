# Cloud intelligence schedule — prepared, not activated

Status: **not created, not activated, and not requested for activation.** `create_forward_schedule` additionally needs a
forward template and an identity; neither exists in this workspace. This page records the exact payload, the run grid,
the measured cost and the architecture recommendation.

## Why the integration is pull-based

The cloud session environment (`env_00vobm0gl883md6x7prg`) has `allowed_hosts: []`, MCP and package managers disabled.
It cannot reach `127.0.0.1:8000`, a LAN address, or any URL. Therefore:

```
Market Intelligence Agent (cloud session)
        │  final JSON lives in the session's event stream
        ▼
Local pull step (Qoder automation, or any authenticated local caller)
        │  POST http://127.0.0.1:8000/api/agents/intelligence/ingest   (localhost-only)
        ▼
SQLite agent_runs (source=qca-pull) + decisions (kind=cloud_intelligence_run)
        ▼
Agent Operations dashboard (badge "cloud pull")
```

Nothing inbound is opened to the cloud. The ingest endpoint rejects non-loopback clients and stores proposals with
`status=proposed_not_routed`; routing fields (`qty`, `order_type`, `acc_id`, …) are dropped, so a cloud payload can
never become a ticket.

## Schedule grid (`backend/app/cloud_schedule.py`)

One run one minute after each completed 30-minute RTH bar, 18–27 Nov 2026:

| Day type | Bars (RTH) | Runs |
| --- | --- | --- |
| Regular day | 10:00 … 16:00 | 13 (`10:01, 10:31, … 15:31, 16:01`) |
| 2026-11-27 early close | 10:00 … 13:00 | 7 (`10:01 … 12:31, 13:01`) |
| 2026-11-26 Thanksgiving | — | 0 (holiday) |

Total grid: 6 regular days × 13 + 1 early-close day × 7 = **85 runs**. Weekends and the holiday are excluded from
`run_grid()`, and an unknown calendar year fails closed (`calendar_known`).

The close bar (16:00, or 13:00 on a half day) is evaluated at :01; there is deliberately **no** `:31` fire in the
closing hour, because no 30-minute bar closes there. A single `1,31 10-16` cron line cannot express that, so each
segment uses two cron lines. `tests/test_cloud_schedule.py` simulates every cron minute inside each window and asserts
the fires equal the grid exactly — no extra runs, no missed bar.

## Prepared plans (holiday-aware, two segments)

Derived by `prepared_plans()`; the day between two trading days is the Thanksgiving holiday, so the schedule is split
there instead of burning 13 runs on a closed market.

| Plan | Covers | Cron line 1 | Cron line 2 | Window |
| --- | --- | --- | --- | --- |
| `mia-30m-rth-2026-11-18to11-25` | 18–25 Nov | `1,31 10-15 * * 1-5` | `1 16 * * 1-5` | 18 Nov 10:01 ET → 25 Nov 15:32 ET; 16:01 line 18 Nov 16:01 → 25 Nov 16:02 ET |
| `mia-30m-rth-2026-11-27to11-27` | 27 Nov | `1,31 10-12 * * 1-5` | `1 13 * * 1-5` | 27 Nov 10:01 → 12:32 ET; 13:01 → 13:02 ET |

Each plan carries `execution: {max_concurrent_runs: 1, max_attempts: 1, timeout_ms: 600000}`:

- `max_concurrent_runs: 1` — an overlapping trigger is skipped, never queued, so two passes cannot evaluate the same bar.
- `max_attempts: 1` — no automatic retry after a failure; the next tick is the retry. Avoids double charges.
- Timezone is `America/New_York`; the last regular day is 2026-11-27, so nothing fires after the competition.

Payload skeleton (still missing `template_id` and `identity_id`):

```json
{
  "name": "mia-30m-rth-<segment>",
  "description": "Market Intelligence Agent pass after each completed 30m RTH bar. Read-only; no orders.",
  "environment_id": "env_00vobm0gl883md6x7prg",
  "template_id": "<MISSING — no forward template exists>",
  "identity_id": "<MISSING — no identity has been registered>",
  "trigger_policy": {
    "type": "cron",
    "expression": "1,31 10-15 * * 1-5",
    "timezone": "America/New_York",
    "start_at": "2026-11-18T10:01:00-05:00",
    "stop_at": "2026-11-25T15:32:00-05:00"
  },
  "execution": { "max_concurrent_runs": 1, "max_attempts": 1, "timeout_ms": 600000 },
  "initial_events": [
    { "type": "user.message", "content": "<the same event text used for the 2026-11-17 one-off session>" }
  ],
  "idempotency_key": "mia-30m-rth-2026-11b-v1"
}
```

A second schedule entry per segment is required for the closing-hour line (`1 16 * * 1-5` / `1 13 * * 1-5`).

## Cost, measured

| Run | Date | Usage |
| --- | --- | --- |
| Verification `sess_00vrpqj29qy2onank87i` | 2026-11-17 12:41 UTC | 1.11 credits (model only) |
| Pipeline demo `sess_00vrr5fjbmm0wzpauje1` | 2026-11-17 12:56 UTC | **17.51 credits** (6.14 model + MCP tool calls) |

The demo called 3× `quote_cur_kline`, 1× `quote_stock_quote`, 1× `quote_market_state`, 3× `news_search`. Total session
usage is what the platform bills, so **17.51 credits/run** is the planning number.

At that rate the full grid costs:

| Architecture | Cloud runs | Cloud credits | Local cost | Notes |
| --- | --- | --- | --- | --- |
| **Fully cloud** (MIA every 30 min) | 85 | **≈ 1,488** (13 × 17.51 = 228/day) | pull automation: 14 local agent runs/day | Every signal depends on a cloud session succeeding; the poller must run all day |
| **Hybrid** (recommended) | 30 (3/day × 10 days) | **≈ 525** | Python signal pass every 30 min: CPU only, 0 credits | Local `signal_runner` gives deterministic 30-minute signals; cloud adds independent intelligence and auditing |
| Hybrid, leaner | 20 (2/day) | **≈ 350** | same | Open + close cloud passes only |

## Recommendation: hybrid

- **Signals stay local.** `signal_runner.run_once()` already refreshes 30-minute bars, evaluates Strategy A and records
  signals with staleness checks, in Python, every 30 minutes, on the same deterministic code path the backtests use.
  This costs no cloud credits and has no cloud dependency; a cloud outage cannot silence signals.
- **Cloud keeps a real job.** Three MIA passes per day (e.g. 10:15, 13:15, 15:45 ET) run the same read-only analysis
  with live moomoo MCP tools and news, producing an independent view that the local desk ingests. A once-daily
  decision-audit pass by the same cloud agent reviews the day's signals, rejections and risk denials.
- **Why not fully cloud:** ~3× the credits, plus the whole signal path inherits cloud session reliability, the poller,
  and the missing template/identity. The competition wants genuine cloud participation, not maximum cloud minutes.
- **Verification instead of volume:** the hybrid still exercises the full cloud path (session → pull → SQLite →
  dashboard) three times a day, and the sample rate is stated in Agent Operations.

## Activation checklist

1. Create (or reuse) a forward template bound to `agent_00vobltbb75s0ery4rsm`.
2. Register an identity and record its `identity_id`.
3. Approve the credit ceiling (≈525 for the 3/day hybrid).
4. Submit the plan payload(s); `list_forward_schedules` must show them, then `get_forward_schedule_run` must show a real run.
5. The pull step is independent: it ingests whichever sessions the cloud has produced and is idempotent per platform
   event time.

## One-off live validation (approved 2026-11-17)

At 23:06 SGT (10:06 ET, after the first completed 30-minute bar) a one-shot local automation
`e2afa339-d397-4a3f-8d0c-64bc0ba6f58e` (delete-after-run) creates exactly one MIA session on fresh SPY/QQQ/IWM bars,
waits for completion, pulls the newest `agent.message`, POSTs it to the loopback ingest endpoint twice (once to record,
once to prove `duplicate`), and writes `data/tonight-cloud-2026-11-17.json` with the session id, platform event time,
credits and both responses. Approved cost: the measured 17.51-credit profile plus one local agent conversation. No
orders and no account calls.

## Local pull automation — paused

Task `59b4a954-8e0d-4a0d-a7ef-ae43817f2121` ("Cloud intelligence pull (MIA)"), cron `6,36 10-16 * * 1-5`
America/New_York, `outputMode=independent`, Full Access, expires 2026-11-28. It is a **local Qoder agent conversation
per run**, so each run consumes local model credits (measured: 21.4 s for two QCA reads, one `get_session`, one curl).

Per the 2026-11-17 cost review it is **disabled (`pauseReason=manual`, `nextRunAt=null`)**. At 14 runs/day it is not
billable while paused. Re-enabling is a separate decision; the alias `local_pull_automation` in `/api/agents` reports
the paused state.

Prompt used by the automation:

> Pull the newest completed Market Intelligence cloud run into the local trading desk database. Strict scope: read-only
> cloud access plus one localhost HTTP POST. Do not place, modify or cancel orders; do not query any account; do not
> create cloud sessions, schedules or deployments.
>
> 1. Use MCP tools from server `qca` with workspace_id `ws_00vo540rga48xisncfku`.
> 2. `list_sessions` for agent `agent_00vobltbb75s0ery4rsm`; pick the newest `idle`/`completed` session (title "MIA…").
> 3. `list_session_events` with types `["agent.message"]`; take the last agent.message text block, extract the JSON
>    object containing `run_ts` (strip markdown fences). If none, print `no JSON` and stop.
> 4. `get_session` for `usage.total_credits` and the event time; add `session_id`, `credits`, `session_finished_at`.
> 5. Write the JSON to `/tmp/mia-ingest.json` and POST once:
>    `curl -s -X POST http://127.0.0.1:8000/api/agents/intelligence/ingest -H 'Content-Type: application/json' --data-binary @/tmp/mia-ingest.json`.
> 6. Print the response; on `duplicate`, say `duplicate: <run_id>` and stop. If the backend is unreachable, print the
>    curl error and stop. Never retry with altered data.

The ingest endpoint anchors freshness on `session_finished_at` (platform event time), not on the `run_ts` the agent
wrote: the demo run claimed `14:00Z` while the platform event was `12:57:48Z`. A drift greater than 120 s is recorded in
the summary, and `data_age_seconds` is always recomputed from the bar timestamp.

Cloud numbers are verified against the local calculation before a proposal is stored. `_local_band()` rebuilds the
bands for the exact bar timestamp from the local 30m cache, and `_verify_against_strategy()` accepts the proposal only
when all of these hold:

- the local bar exists (otherwise `local_bar_unavailable`, fail-closed);
- the local rule produces the same side (`strategy_disagrees` otherwise);
- the cloud price matches the local close within 0.5% (`price_mismatch`);
- any band/sigma the agent reported matches the local values within 0.5% / 30% (`band_mismatch`).

Accepted proposals carry a `verification` block with the local bands, VWAP and sigma. A cloud agent can therefore
report bands, but it cannot invent the bar, widen a band or disagree with Strategy A and still be stored.
