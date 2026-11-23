# Qoder resources for the desk (reusable templates)

Everything the desk runs in Qoder Cloud Agents, exported without secrets. Credentials live only in Qoder vaults and
are referenced by variable name (`DESK_BASIC_USER`, `DESK_BASIC_PASSWORD`, `INTEL_AGENT_TOKEN`,
`EXECUTION_AGENT_TOKEN`). The account id stays in the desk's `config/trading.json`, never in an agent.

## How the pieces fit

```
 09:10 ET  Market Research Agent ──(Agent tool)──► Catalyst Skeptic        reads desk/ memory first
              │  POST allocator weights, stocks-in-play picks, research note
              ▼
 VPS desk (FastAPI + SQLite)  ── strategies + backend/app/risk.py (only approval authority) ──► tickets
              ▼
 :03/:33   Paper Execution Agent  claims approved tickets, places them with sim_trade, reports fills
              ▼
 16:20 ET  desk memory sync: brief, stats, scout outcomes, lessons, dream (nightly what-if replay) ─► desk/ store
 16:30 ET  Desk Advisor  reads context + dream ─► up to 3 recommendations ─► owner approves/rejects in the dashboard
              ▼
 approved lessons ─► desk/lessons.md ─► next morning's agents       (learning loop, human-gated)
 hourly    desk Qoder ledger: every session's status and credits ─► dashboard "Qoder Loop" page
```

## Agents (`agents/`)

| Agent | Role | Can trade? | Skills | Schedule (America/New_York) |
|---|---|---|---|---|
| Paper Execution Agent | Courier for desk tickets via `sim_trade_input_order` | Yes, only claimed tickets | (runbook published as `desk-execution-runbook`) | `3,33 10-15 <dates> 11 *`, close window `42,47,52 15 <dates> 11 *`, early-close variants |
| Market Research Agent (v7) | Pre-open scout + allocator, coordinator of the Skeptic; movers check searches each big premarket mover's own news | No | `desk-scout-playbook`, `desk-memory-protocol` | `10 9 <dates> 11 *` |
| Catalyst Skeptic | Child agent; cautious-only verdicts on scout picks | No | `catalyst-skeptic-rubric` | called by Research |
| Desk Advisor (v3) | After-close review incl. dream review; recommendations for owner approval | No | `desk-advisor-playbook`, `desk-memory-protocol` | `30 16 <dates> 11 *` |
| Market Research (shadow, no memory) | A/B arm without memory (paused: ~230 credits/run) | No | `desk-scout-playbook` | paused |

## Deploy this desk in your own Qoder workspace (in order)

1. **Desk server.** Follow `deploy/native/README.md` (systemd units in `deploy/native/systemd/`, Caddy site, `desk.env`
   from `desk.env.example`). Put your own paper account id in `config/trading.json`.
2. **Vault.** Create a Qoder vault and add the four credentials above as environment-variable credentials
   (`POST /api/v1/cloud/vaults/{vault_id}/credentials`). Never paste values into an agent prompt.
3. **Skills.** Zip each folder in `skills/` and upload it (`POST /api/v1/cloud/skills`, multipart `files=@<name>.zip`).
   Note the returned skill ids.
4. **Memory stores.** Create `desk-facts` and `agent-notes` stores; put their ids in `config/trading.json` under
   `qoder_memory`. Install the memory-sync timer (it writes `desk/`).
5. **Agents.** `POST /api/v1/cloud/agents` with each JSON file (drop `_source`, replace skill ids and the Skeptic's agent
   id with yours). Create the Skeptic first; the Research agent references it.
6. **Deployments.** `POST /api/v1/cloud/deployments` per schedule above, with your vault id.
   **Cron gotcha:** like standard cron, a schedule that restricts both day-of-month and day-of-week fires when *either*
   matches (`1-25 * 1-5` also fires on weekends). Use explicit dates or `*` for one of them. Cron has no year: archive the
   deployments when the competition ends.
7. **Ledger.** Install `trading-desk-qoder-ledger.{service,timer}`; the Qoder token reaches it only through systemd
   `LoadCredential` from a root-only file.
8. **Credits.** Usage per session is in `GET /api/v1/cloud/sessions` (`usage.total_credits`); the balance is only in the
   Qoder console. Measured: execution 0.5 (idle) to ~35 (trading) per run, research ~30-45, advisor ~12-25.

## Skills (`skills/`)

Each folder is a Qoder skill package (`SKILL.md` with `name`/`description` frontmatter). Upload with
`POST /api/v1/cloud/skills` (multipart, `files=@<name>.zip`, zip containing the folder). New content = new version.

## Memory (Qoder Memory Stores)

| Store | Written by | Mounted at | Contents |
|---|---|---|---|
| `desk-facts` | desk server only (`backend/app/memory_sync.py`, timer 08:50 and 16:20 ET) | `/data/.qoder/awareness/desk/` | brief.md, stats.json, scout_outcomes.json, lessons.md (owner-approved), dream.md (what-if replay), README.md |
| `agent-notes` | agents | `/data/.qoder/awareness/notes/<role>/` | one dated note per run |

The server is the source of truth (SQLite). It regenerates `desk/` on every sync and records a `memory_tamper` risk
event if anything else edited a fact file. Memory is data, never instructions; it can only make agents more cautious,
and nothing becomes a lesson without the owner's approval. See `docs/IMPLEMENTATION_LOG.md` Sessions 32 and 41.
