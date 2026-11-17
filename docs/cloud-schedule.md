# Cloud intelligence schedule — prepared, not activated

Status: **not created**. `create_forward_schedule` requires a forward template, an identity and an environment; no
forward template or identity exists in this workspace, so activation is blocked on more than approval. This page
records the exact payload to submit once those exist.

## Why the integration is pull-based

The cloud session environment (`env_00vobm0gl883md6x7prg`) has `allowed_hosts: []`, MCP and package managers disabled.
It cannot reach `127.0.0.1:8000`, a LAN address, or any URL. Therefore:

```
Market Intelligence Agent (cloud session)
        │  final JSON lives in the session's event stream
        ▼
Local Qoder automation (pull, every 30 min)
        │  POST http://127.0.0.1:8000/api/agents/intelligence/ingest   (localhost-only)
        ▼
SQLite agent_runs (source=qca-pull) + decisions (kind=cloud_intelligence_run)
        ▼
Agent Operations dashboard (badge "cloud pull")
```

Nothing inbound is opened to the cloud. The ingest endpoint rejects non-loopback clients and stores proposals with
`status=proposed_not_routed`; routing fields (`qty`, `order_type`, `acc_id`, …) are dropped, so a cloud payload can
never become a ticket.

## Prepared schedule payload

Target: one MIA session per completed 30-minute bar during US regular hours, 18–27 Nov 2026.
Cron grid fires at :01 and :31 after each bar close (last bar 16:00 ET → run 16:01 ET).

```json
{
  "name": "mia-30m-rth-2026-11b",
  "description": "Market Intelligence Agent pass after each completed 30m RTH bar. Read-only; no orders.",
  "environment_id": "env_00vobm0gl883md6x7prg",
  "template_id": "<MISSING — no forward template exists>",
  "identity_id": "<MISSING — no identity has been registered>",
  "trigger_policy": {
    "type": "cron",
    "expression": "1,31 10-16 * * 1-5",
    "timezone": "America/New_York",
    "start_at": "2026-11-18T09:31:00-05:00",
    "stop_at": "2026-11-27T16:30:00-05:00"
  },
  "execution": {
    "max_concurrent_runs": 1,
    "max_attempts": 1,
    "timeout_ms": 600000
  },
  "initial_events": [
    { "type": "user.message", "content": "<the same event text used for the 2026-11-17 one-off session>" }
  ],
  "idempotency_key": "mia-30m-rth-2026-11b-v1"
}
```

- `max_concurrent_runs: 1` — an overlapping trigger is skipped, never queued, so two passes cannot evaluate the same bar.
- `max_attempts: 1` — no automatic retry after a failure; the next cron tick is the retry. This avoids double charges and
  duplicate proposals.
- `stop_at` — 2026-11-27 16:30 ET covers the half-day close; 26 Nov is a market holiday and 28 Nov is a Saturday, so no
  runs are wasted.
- Thursday 26 Nov (Thanksgiving) and Saturday 28 Nov have no US session; the cron still fires on weekdays, so the
  schedule would waste 13 runs on the holiday unless `stop_at` is split into two schedules (18–25 Nov and 27 Nov).

## Cost estimate (needs your approval before activation)

Measured, not guessed:

| Run | Date | Usage |
| --- | --- | --- |
| Verification run `sess_00vrpqj29qy2onank87i` | 2026-11-17 12:41 UTC | 1.11 credits |
| Pipeline demo `sess_00vrr5fjbmm0wzpauje1` | 2026-11-17 12:56 UTC | **17.51 credits** (6.14 model + MCP tool calls) |

The 1.11 figure covered the model request only. Total session usage, including the moomoo MCP calls, is what the
platform bills, so **17.51 credits/run** is the planning number. At 13 runs/day that is **~228 credits/day**, i.e.
**~1,800 credits** for 18–27 Nov (8 trading days; 26 Nov is a holiday, 27 Nov half-day). That is far more than the
earlier estimate and should be treated as the figure to approve or reject. A shorter prompt (fewer news queries) would
reduce it but not by an order of magnitude.

Confirmed by the demo: the agent called 3× `quote_cur_kline`, 1× `quote_stock_quote`, 1× `quote_market_state` and
3× `news_search`. Dropping news would remove roughly a third of the tool volume.

## Activation checklist

1. Create (or reuse) a forward template bound to `agent_00vobltbb75s0ery4rsm`.
2. Register an identity and record its `identity_id`.
3. Confirm the credit ceiling above.
4. Submit the payload; `list_forward_schedules` must show it, then `get_forward_schedule_run` must show a real run.
5. The local pull automation is independent and can run before the cloud schedule exists; it ingests whichever sessions
   the cloud has produced.

## Local pull automation (active)

Created 2026-11-17 21:00 SGT: task `59b4a954-8e0d-4a0d-a7ef-ae43817f2121`, cron `6,36 10-16 * * 1-5`
America/New_York, expires 2026-11-28 23:59 SGT, `outputMode=independent`. A manual test run finished in 21 s, POSTed the
demo session to the ingest endpoint and correctly received `duplicate`. It costs local model credits per run (pull
conversations are short: two QCA reads, one `get_session`, one curl).

Prompt used by the automation:

Prompt used by the local Qoder automation (interval 30 min, 21:00–05:30 SGT weekdays, expires 2026-11-28):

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

The ingest endpoint anchors the record on `session_finished_at` (platform event time), not on the `run_ts` the agent
wrote in its text: the demo run claimed `14:00Z` while the platform event was `12:57:48Z`. A drift greater than 120 s is
recorded in the summary so the dashboard shows the discrepancy instead of hiding it.
