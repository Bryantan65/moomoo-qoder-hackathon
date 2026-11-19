# Qoder resources for the desk (reusable templates)

Everything the desk runs in Qoder Cloud Agents, exported without secrets. Credentials live only in Qoder vaults and
are referenced by variable name (`DESK_BASIC_USER`, `DESK_BASIC_PASSWORD`, `INTEL_AGENT_TOKEN`,
`EXECUTION_AGENT_TOKEN`).

## Agents (`agents/`)

| Agent | Role | Can trade? | Skills |
|---|---|---|---|
| Paper Execution Agent | Courier for desk tickets via `sim_trade_input_order` | Yes, only claimed tickets | (runbook published as `desk-execution-runbook`) |
| Market Research Agent | Pre-open scout + allocator, coordinator of the Skeptic | No | `desk-scout-playbook`, `desk-memory-protocol` |
| Catalyst Skeptic | Child agent; cautious-only verdicts on scout picks | No | `catalyst-skeptic-rubric` |
| Desk Advisor | After-close review; recommendations for owner approval | No | `desk-advisor-playbook`, `desk-memory-protocol` |

Create one with `POST /api/v1/cloud/agents` using the JSON file (drop `_source`, fix skill ids to your own).

## Skills (`skills/`)

Each folder is a Qoder skill package (`SKILL.md` with `name`/`description` frontmatter). Upload with
`POST /api/v1/cloud/skills` (multipart, `files=@<name>.zip`, zip containing the folder). New content = new version.

## Memory (Qoder Memory Stores)

| Store | Written by | Mounted at | Contents |
|---|---|---|---|
| `desk-facts` | desk server only (`backend/app/memory_sync.py`, timer 08:50 and 16:20 ET) | `/data/.qoder/awareness/desk/` | brief.md, stats.json, scout_outcomes.json, lessons.md (owner-approved), README.md |
| `agent-notes` | agents | `/data/.qoder/awareness/notes/<role>/` | one dated note per run |

The server is the source of truth (SQLite). It regenerates `desk/` on every sync and records a `memory_tamper` risk
event if anything else edited a fact file. See `docs/IMPLEMENTATION_LOG.md` Session 32 for the design.
