# AI agents: Stocks-in-Play Scout and Allocator (specification)

**Status update 2026-11-18 (owner decisions, DECISIONS.md "Stocks-in-Play sleeve and allocator go live"):** the VPS side
is **implemented and live**: `POST /api/intelligence/stocks-in-play`, `POST /api/allocator/weights`, `GET /api/allocator/context`
(auth: the `qoder-agent` login + `X-Intel-Token` = vault secret `INTEL_AGENT_TOKEN`; one token for both agents). The
**SIP sleeve trades** scout nominations (10% budget, ≤ 2 names, long-only, VPS confirms first-bar up + RVOL ≥ 1.5, stop
at the first-bar low, intraday) and the **allocator is enabled** (clamped). Phases 1-2 below were skipped by owner
decision because ~7 trading days remain. The Qoder agents themselves still have to be created in Qoder. Original
status line: specification only; both agents and both VPS endpoints were PROPOSED. The rules in `AGENTS.md`, `DECISIONS.md`, [`auto-execution.md`](auto-execution.md),
[`execution-agent.md`](execution-agent.md) and [`two-agent-architecture.md`](two-agent-architecture.md) apply in full
and win over anything here.

## 1. Why these two agents

- The 10-year read-only research (`IMPLEMENTATION_LOG.md` Session 27) found an opening-range breakout (ORB) edge on
  volatile, news-driven stocks (TSLA 0.68 / 1.04, NVDA 0.50 / 0.79 Sharpe at 2 bp, train / test) and none on calm ETFs.
  That is consistent with published "stocks in play" research: the edge sits in names with high relative volume and a
  fresh catalyst. Add the exact citation to `DECISIONS.md` §6 when the ORB sleeve is specified.
- Price-only "big news day" follow-through and fade had no edge in the same research. So the useful AI judgement is
  not "this stock moved" but **which news is a genuine surprise versus already priced**. That is the Scout's job.
- The live desk now runs Strategy A on QQQ only plus a daily dip-buying sleeve (RSI2) and a trend sleeve (SMA200)
  being built now, combined by fixed sleeve weights in `config/trading.json`. The Allocator proposes a bounded daily
  tilt of those weights; a deterministic clamp on the VPS decides what is applied.

Neither agent can place, modify or cancel an order, claim a ticket, or change a risk limit. `backend/app/risk.py`
stays the only approval authority (AGENTS.md rule 8). Orders still go only through the Paper Execution Agent claiming
VPS tickets; the VPS moomoo CLI stays quote-only.

## 2. Common build rules for both agents

| Item | Requirement |
| --- | --- |
| Surface | Qoder Cloud Agent, environment `env_00vobm0gl883md6x7prg`, moomoo credential from vault `vault_00voc9wsk8uf5ol42nt9` (same as the existing agents) |
| MCP allow | `quote_*` and `news_search` only |
| MCP always-deny | every `sim_trade_*` tool (reads included; neither agent needs account data), every `trading_*` tool, `trading_margin_ratio`, `crypto_*`, `account_*`. The deny list must sit in the `mcp_toolset`; under `agent_toolset` the provider rejects it with HTTP 400 (Session 23) |
| Desk access | A **separate** Caddy basic-auth user and a **separate** agent token per agent (proposed env names `SCOUT_AGENT_TOKEN`, `ALLOCATOR_AGENT_TOKEN`), each admitted only on its own path. Neither may reach `/api/execution/*`; the Paper Execution Agent's `qoder-agent` user and `EXECUTION_AGENT_TOKEN` must not be reused |
| Credentials | Injected from the Qoder vault. Never printed, logged, written to the repo, a report or the dashboard (rule 11). The session-record exposure noted in `execution-agent.md` applies here too; scope is the mitigation |
| Trigger | Qoder cron trigger, timezone `America/New_York`, `max_concurrent_runs: 1`, `max_attempts: 1` (the next tick is the retry), explicit end date no later than 2026-11-27 |
| Calendar | Step 0 of every run: if today is not an NYSE trading day (2026-11-26 Thanksgiving, weekends), exit without tool calls. The VPS endpoints also refuse non-trading dates, so a mis-fired cron stores nothing |
| Output | One JSON object matching the schema below, posted once. On any error: do not retry inside the run |
| Honesty | A source that is unavailable is reported as `unavailable` with the provider's message. No value, link or timestamp is ever invented (rule 5) |

Endpoint behaviour common to both proposed endpoints: request body ≤ 64 KB; server stamps `received_at`; rows are
append-only (never updated or deleted); a repeated `run_id` with the same payload hash returns `duplicate`, with a
different hash returns `409`; schema failures are stored with `status=rejected` and the reasons, so the audit trail
includes bad runs. Auth must be the agent token checked with `secrets.compare_digest`, failing closed with `503` when
the token is unset, like `require_agent_token`. A client-IP loopback check is not sufficient: behind Caddy every
proxied request arrives from loopback.

## 3. Agent 1: Stocks-in-Play Scout (read-only)

### Schedule

| Run | Time (ET) | Purpose |
| --- | --- | --- |
| `preopen` | 09:15 (cron `15 9 * * 1-5`) | Overnight and premarket catalysts, premarket gap and volume |
| `midmorning` | 10:35 (cron `35 10 * * 1-5`), proposed | Re-rank with regular-session relative volume after the first hour; drop names whose story faded |

### Data sources (read-only moomoo SkillHub skills)

| Skill (SkillHub name) | Hub slug | Used for | Notes |
| --- | --- | --- | --- |
| News Search | `moomoo-news-search` | Catalyst headlines, source links, `publish_time` | Public HTTP endpoint, no OAuth (Session 4). `publish_time` is epoch seconds in a string |
| Stock Digest | `moomoo-stock-digest` | Per-name summary of recent news and fundamentals context | In the safe subset recorded in the log; not yet installed or exercised |
| Sentiment Gauge | verify on SkillHub; the repo's comment-sentiment skill is `moomoo-comment-sentiment` | Retail sentiment as context only | Never a trigger or a veto (rule 10). Some symbols have no feed; report `unavailable` |
| Capital Flow Analysis | verify on SkillHub (likely in the `moomoo-unusual-*` family) | Unusual money flow as supporting evidence | The `moomoo-unusual-*` skills need a CLI token (Session 4). Unverified in a cloud session; must report `unavailable` until verified |
| Derivatives Analysis | verify on SkillHub (likely in the `moomoo-unusual-*` family) | Unusual options activity as supporting evidence | Same as above |
| Quote | `moomoo-quote`, or the vault MCP `quote_*` tools | Last price, prior close, premarket gap, volume, K-lines for relative volume | MCP quote path verified from cloud (two-agent-architecture.md) |

Relative volume (RVOL) definitions, stated in the output so the number is reproducible:

- `preopen`: premarket cumulative volume to 09:10 ET ÷ mean premarket volume to the same time over the prior 20
  sessions (`premarket_vs_20d_same_time`). If premarket history is not available from the quote tools, use
  `unavailable`, never an estimate.
- `midmorning`: regular-session cumulative volume to the last completed bar ÷ mean cumulative volume to the same
  time-of-day over the prior 20 sessions (`rth_cum_vs_20d_same_time`). Only completed bars count (the Session 24
  placeholder-bar lesson).

Candidate pre-filter, proposed defaults (not tuned): US-listed common stock or ADR, last price ≥ US$10, 20-day average
daily dollar volume ≥ US$50 million, at least one catalyst source published after the prior regular-session close, RVOL
≥ 2.0 when available. ETFs are out of scope (Strategy A covers QQQ).

### Surprise judgement rubric

| Judgement | Meaning | Minimum evidence |
| --- | --- | --- |
| `genuine_surprise` | Information the market could not have priced before the prior close | ≥ 1 source published after the prior regular-session close and before `generated_at`; content differs from what was expected (e.g. results vs stated consensus, guidance change, unscheduled M&A, regulatory or legal decision) |
| `partially_priced` | Real news, but previewed or partly leaked | Coverage of the same story before the prior close, or a scheduled event landing near expectations with one material difference |
| `already_priced` | Scheduled event in line with expectations, re-hash of older news, or the move happened in prior sessions | Earlier dated coverage of the same facts |
| `unclear` | Evidence insufficient or conflicting | Default whenever the rubric cannot be met |

The VPS re-checks the timestamp part deterministically: a `genuine_surprise` without a source dated after the prior
close and not after `generated_at` is stored but downgraded to `unclear` with flag `surprise_timestamp_unsupported`.

### Output schema (`sip.v1`, JSON Schema 2020-12)

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "sip.v1",
  "type": "object",
  "additionalProperties": false,
  "required": ["schema_version", "run_id", "agent_id", "run_kind", "session_date", "generated_at",
               "sources_status", "candidates"],
  "properties": {
    "schema_version": {"const": "sip.v1"},
    "run_id": {"type": "string", "pattern": "^sip_[0-9]{8}_(preopen|midmorning)_[A-Za-z0-9]{4,32}$"},
    "agent_id": {"type": "string", "maxLength": 64},
    "run_kind": {"enum": ["preopen", "midmorning"]},
    "session_date": {"type": "string", "format": "date", "description": "ET trading date"},
    "generated_at": {"type": "string", "format": "date-time", "description": "timezone-aware"},
    "sources_status": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["skill", "status"],
        "properties": {
          "skill": {"enum": ["news_search", "stock_digest", "sentiment_gauge", "capital_flow",
                             "derivatives", "quote"]},
          "status": {"enum": ["ok", "unavailable", "error", "not_used"]},
          "detail": {"type": "string", "maxLength": 300}
        }
      }
    },
    "no_candidates_reason": {"type": "string", "maxLength": 300},
    "candidates": {
      "type": "array",
      "maxItems": 5,
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["rank", "ticker", "catalyst", "sources", "surprise", "direction_bias", "confidence",
                     "relative_volume", "data_timestamps"],
        "properties": {
          "rank": {"type": "integer", "minimum": 1, "maximum": 5},
          "ticker": {"type": "string", "pattern": "^[A-Z][A-Z.]{0,9}$", "description": "US symbol, no market prefix"},
          "catalyst": {
            "type": "object",
            "additionalProperties": false,
            "required": ["type", "summary", "first_reported_at"],
            "properties": {
              "type": {"enum": ["earnings", "guidance", "mna", "analyst", "regulatory", "legal", "product",
                                "capital_markets", "macro", "other"]},
              "summary": {"type": "string", "maxLength": 400},
              "first_reported_at": {"type": "string", "format": "date-time"}
            }
          },
          "sources": {
            "type": "array",
            "minItems": 1,
            "maxItems": 8,
            "items": {
              "type": "object",
              "additionalProperties": false,
              "required": ["url", "title", "published_at", "timestamp_precision", "skill"],
              "properties": {
                "url": {"type": "string", "pattern": "^https://"},
                "title": {"type": "string", "maxLength": 300},
                "publisher": {"type": "string", "maxLength": 100},
                "published_at": {"type": "string", "format": "date-time"},
                "timestamp_precision": {"enum": ["second", "minute", "date"]},
                "skill": {"enum": ["news_search", "stock_digest", "sentiment_gauge", "capital_flow",
                                   "derivatives", "quote"]}
              }
            }
          },
          "surprise": {
            "type": "object",
            "additionalProperties": false,
            "required": ["judgement", "rationale"],
            "properties": {
              "judgement": {"enum": ["genuine_surprise", "partially_priced", "already_priced", "unclear"]},
              "rationale": {"type": "string", "maxLength": 600},
              "expected_vs_actual": {"type": "string", "maxLength": 300}
            }
          },
          "direction_bias": {"enum": ["long", "short", "none"]},
          "confidence": {"type": "number", "minimum": 0, "maximum": 1},
          "premarket_gap_pct": {"type": ["number", "null"]},
          "relative_volume": {
            "type": "object",
            "additionalProperties": false,
            "required": ["status", "method"],
            "properties": {
              "status": {"enum": ["ok", "unavailable"]},
              "method": {"enum": ["premarket_vs_20d_same_time", "rth_cum_vs_20d_same_time"]},
              "value": {"type": ["number", "null"], "minimum": 0},
              "as_of": {"type": ["string", "null"], "format": "date-time"}
            }
          },
          "data_timestamps": {
            "type": "object",
            "additionalProperties": false,
            "required": ["quote_as_of", "news_latest_at"],
            "properties": {
              "quote_as_of": {"type": ["string", "null"], "format": "date-time"},
              "volume_as_of": {"type": ["string", "null"], "format": "date-time"},
              "news_latest_at": {"type": ["string", "null"], "format": "date-time"},
              "sentiment_as_of": {"type": ["string", "null"], "format": "date-time"},
              "flow_as_of": {"type": ["string", "null"], "format": "date-time"}
            }
          }
        }
      }
    }
  }
}
```

`additionalProperties: false` everywhere means routing fields (`qty`, `side`, `order_type`, `price`, `acc_id`,
`account`) are rejected by schema; a payload can never become a ticket. Ranks must be unique and contiguous from 1.
An empty `candidates` array with `no_candidates_reason` is a valid, expected result. Any date-only source timestamp
carries `timestamp_precision: "date"` and is shown as such (rule 7).

### Proposed endpoint: `POST /api/intelligence/stocks-in-play` (PROPOSED, not implemented)

| Aspect | Specification |
| --- | --- |
| Auth | Caddy user scoped to this path + `X-Scout-Token` (`SCOUT_AGENT_TOKEN`); `503` when unset |
| Validation | `sip.v1` schema; `session_date` must be today's ET trading date; `generated_at` not more than 60 s in the future and not older than 30 min at receipt; unique contiguous ranks |
| Storage | New append-only table (proposed `stocks_in_play_runs`: `run_id` unique, `received_at`, `session_date`, `run_kind`, `payload_json`, `payload_sha256`, `status` ∈ accepted/rejected, `flags`, `rejection_reasons`). Separate from competition performance tables (rule 6) |
| Responses | `201 {status: "accepted", run_id, candidates, flags}`; `200 {status: "duplicate"}`; `409` same `run_id`, different payload; `422` schema failure (also stored as rejected); `403` non-trading date |
| Side effects | None. The endpoint does not import the execution engine and writes no ticket or `paper_orders` row; a test should enforce this as `test_market_intelligence_never_imports_execution` does today |
| Dashboard | Read-only panel on the Market Intelligence page: ranked list, links, timestamp precision, source status, shadow outcome when known |

### How a future ORB sleeve would consume it (not built)

The Scout **nominates**; deterministic ORB rules and `risk.py` decide. A nomination is necessary, never sufficient.

1. **Eligibility (deterministic, on the VPS).** A name is eligible for the day only if it is in the latest accepted
   Scout run for today, `surprise.judgement = genuine_surprise`, `confidence` ≥ a configured threshold, it passes a
   static liquidity allowlist in config, and the VPS's own RVOL (computed from its own bars, not the agent's number)
   meets the threshold. Maximum names per day from config (proposed ≤ 2).
2. **Direction.** `direction_bias` can only restrict: a `long` bias blocks short breakouts and vice versa; `none`
   allows the side the breakout gives. The bias never creates a trade.
3. **Entry.** The ORB price rule (opening-range length, breakout confirmation) is specified, backtested and given a
   no-lookahead test (rule 15) before any code ships. The breakout, not the news, is the trigger.
4. **Exits.** Stop at the opposite side of the opening range (or a tighter configured level); forced flat through the
   existing calendar-anchored flatten window (15:40–16:00 ET, 12:40–13:00 ET on 2026-11-27); no overnight holding.
5. **Caps.** Per-name cap from the ORB sleeve budget ÷ max names, and never above `execution.limits.symbol_budget`
   (34%) or the `risk.py` 40% cap. The sleeve is sized from prior-day equity. Daily loss limit, drawdown halt, kill
   switch, gross exposure and data staleness apply unchanged.
6. **Policy gate.** `DECISIONS.md` §6 says news "never triggers or vetoes a trade by itself". Using a nomination as an
   eligibility gate for a separate sleeve must be recorded there as an owner decision before Phase 3.

**Open problem: stop cadence.** Stops are checked only at 30-minute bar closes today (Strategy A evaluates completed
30-minute bars; agent cycles run around :03 and :33). A TSLA or NVDA stop can be breached and left unhandled for 30
minutes or more, plus agent claim latency. The backtest's stop assumption must match the live cadence before its
Sharpe is relied on. Options, none decided: (a) broker-resident stop orders placed with the entry, which needs
`sim_trade` order-type support and the modify/cancel lifecycle, both of which are denied today and need written
authorization; (b) more frequent execution-agent cycles during ORB hours, which costs credits (a live cycle was about
30 credits in Session 25); (c) a VPS 1-minute watch that pre-creates exit tickets, still bounded by the agent's claim
cadence; (d) sizing so that a worst-case 30-minute gap through the stop fits inside the daily loss limit.

### Agent prompt outline

0. Calendar check; exit on a non-trading day.
1. News Search for overnight and premarket US catalysts; build a candidate pool (≤ 20 names).
2. Quote: price, prior close, gap, volume, 20-day history for RVOL. Apply the pre-filter.
3. For survivors: Stock Digest, Sentiment Gauge, Capital Flow and Derivatives if available; record status per skill.
4. Judge surprise with the rubric; cite only links returned by a skill.
5. Rank ≤ 5 by (genuine surprise, RVOL, confidence); emit `sip.v1`; POST once.

## 4. Agent 2: Allocator (bounded)

### Schedule

One run pre-open, 09:10 ET (cron `10 9 * * 1-5`), proposed. Cutoff: a decision received after the configured cutoff
(proposed 09:25 ET, and in any case before the earliest sleeve decision of the day) is stored with
`applied=false, reason=after_cutoff`.

### Inputs (read-only)

| Input | Source | Fallback |
| --- | --- | --- |
| Volatility / fear proxy | VIX level and change via the quote skill or `quote_*`; symbol availability must be verified (index quotes may need an entitlement) | `unavailable`; do not substitute a guessed value |
| Event calendar | Fed (FOMC) and CPI release dates from official sources (federalreserve.gov FOMC calendar, BLS CPI schedule), cited by URL | `unavailable` |
| Recent sleeve P&L | VPS GET endpoint. No per-sleeve P&L endpoint exists today and the `qoder-agent` user is scoped to `/api/execution/*`. Proposed: `GET /api/allocator/context` (PROPOSED) returning default weights, per-sleeve P&L over the last 1/5 sessions with `as_of`, and today's decision status | Proposal with `sleeve_pnl.status = unavailable` |

### Proposal schema (`alloc.v1`)

```json
{
  "schema_version": "alloc.v1",
  "run_id": "alloc_20261119_<id>",
  "session_date": "2026-11-19",
  "generated_at": "2026-11-19T09:10:42-05:00",
  "inputs": {
    "vix": {"status": "ok | unavailable", "value": null, "change_pct": null, "as_of": null},
    "calendar_events": [{"event": "FOMC decision | CPI | other", "time_et": "14:00", "source_url": "https://..."}],
    "sleeve_pnl": {"status": "ok | unavailable", "as_of": null, "A": null, "DIP": null, "TREND": null}
  },
  "proposed_weights": {"A": 0.0, "DIP": 0.0, "TREND": 0.0},
  "explanation": "≤ 1500 chars, plain language",
  "confidence": 0.0
}
```

Values above are placeholders, not data. The schema is `additionalProperties: false` at every level, like `sip.v1`.

### Deterministic clamp (VPS)

Let `d_s` be the configured default weight for sleeve `s` ∈ {A, DIP, TREND} in `config/trading.json` (key owned by
the sleeve work; the allocator reads it, never duplicates it). Defaults must themselves sum to ≤ 1.0.

1. Validate: schema, today's trading date, before cutoff, no decision yet applied today, every weight finite and
   ≥ 0, all three sleeves present. **Any failure → defaults**, stored with the reason.
2. Clamp each weight: `w_s = min(max(p_s, 0.5·d_s), 1.5·d_s)`. Record which were clamped.
3. Sum check: if `Σ w_s > 1.0` → **defaults** (`reason=sum_exceeds_one`). No proportional rescaling, so the result is
   always either the defaults or a set where every weight lies within its band and the total has no leverage.
4. Once per day: the first applied decision for a `session_date` wins; later posts are stored with
   `applied=false, reason=already_decided`.
5. Scope: applied weights last for that session only; the next session starts from defaults unless a new decision is
   applied. Weights scale sleeve budgets for new sizing (prior-day equity); they create no tickets and change no
   `risk.py` limit or `execution.limits` budget, which still cap every order.

Worked example with hypothetical defaults A 0.40 / DIP 0.30 / TREND 0.30: proposal 0.70 / 0.30 / 0.20 → A clamped to
0.60, TREND 0.20 kept (floor 0.15) → sum 1.10 > 1.0 → defaults applied. Proposal 0.30 / 0.40 / 0.30 → within bands,
sum 1.00 → applied.

### Proposed endpoint: `POST /api/allocator/weights` (PROPOSED, not implemented)

| Aspect | Specification |
| --- | --- |
| Auth | Caddy user scoped to `/api/allocator/*` + `X-Allocator-Token` (`ALLOCATOR_AGENT_TOKEN`); `503` when unset |
| Storage | Append-only table (proposed `allocator_decisions`: `run_id` unique, `received_at`, `session_date`, `proposed_json`, `clamped_json`, `applied` bool, `reason`, `clamped_fields`, `explanation`, `inputs_json`, `payload_sha256`). The LLM explanation is stored verbatim with the decision |
| Responses | `201 {applied, weights, reason, clamped_fields}`; `200 duplicate`; `409` same `run_id` different payload; `422` stored as rejected with defaults in force |
| Kill switch | A config flag (proposed `allocator.enabled`, default false) forces defaults regardless of input |

## 5. Failure modes and safety

| Failure | Effect | Required behaviour |
| --- | --- | --- |
| Scout run fails, times out or is skipped | No nomination for the day | ORB sleeve (when it exists) takes no new entries; nothing else changes |
| Allocator fails or posts invalid data | No valid decision | Defaults apply. Sleeves trade as configured |
| Either endpoint or the VPS database is down | Post lost | Agent does not retry inside the run; defaults / no nominations |
| Any outage while positions are open | — | **Exits are never blocked.** Stops, the flatten window, the flatten watchdog and the kill switch do not read Scout or Allocator state |
| Hallucinated link or timestamp | Bad evidence | Links must come from skill output; server timestamp checks downgrade unsupported surprise claims; shadow review spot-checks links |
| Stale data in the agent's view | Wrong ranking | `data_timestamps` stored; the VPS uses its own bars and freshness rules (900 s intraday) for any trading decision |
| Prompt injection inside a news item | Agent tries an out-of-scope action | Tool-level deny of all order and account tools; credentials scoped to one path; schema rejects routing fields |
| Cron fires on a holiday or after 2026-11-27 | Wasted credits | Step 0 calendar exit; endpoint refuses non-trading dates; schedule end date set at creation |

## 6. Skills for the Qoder Cloud workspace

Locally installed skills do not carry into Qoder Cloud sessions (AGENTS.md rule 13). Each skill must be installed in,
and verified from, the cloud workspace before an agent relies on it; until then the agent reports it `unavailable`.

Explicit, per-skill, read-only only, following the form recorded in `IMPLEMENTATION_LOG.md` Session 4:

```
npx skills add MoomooOpen/moomoo-agent-hub#<pinned-rev> -a qoder -s moomoo-news-search -s moomoo-stock-digest -s moomoo-comment-sentiment -s moomoo-quote
```

- `<pinned-rev>` is a placeholder. Pin a commit after re-reading the hub at that commit; do not reuse an old revision
  without re-checking it.
- Capital Flow Analysis and Derivatives Analysis: add each by its exact slug only after confirming it on SkillHub, that
  it is read-only, and that its data path works in a cloud session (the `moomoo-unusual-*` family needs a CLI token).
- Sentiment Gauge: confirm whether it is `moomoo-comment-sentiment` or a separate slug before installing.
- Never: `*` or any wildcard, `moomoo-trading`, `moomoo-sim-trading`, `moomoo-crypto`, `moomoo-grid-strategy`, or any
  futures, margin or live-trading skill (rule 4). `moomoo-sim-trading` is excluded here because neither agent needs it.
- Installing needs the owner's explicit approval of the exact command.

## 7. Credits and approval

Cron runs cost Qoder credits and a recurring paid schedule needs the owner's explicit written approval (rule 12,
`DECISIONS.md` §7). No schedule exists for either agent.

- Proposed volume: Scout 2 runs/day, Allocator 1 run/day; 3 runs/day over the remaining 6 trading days from 2026-11-19
  (19, 20, 23, 24, 25, 27 Nov) = 18 runs.
- Cost per run is **not measured**. Reference points from this repo: Market Intelligence run 1.11 credits; Paper
  Execution Agent dry run 10.96 (full-scope mean); live execution cycle about 30 (Session 25). The Scout makes many
  skill calls with long news results in context, so the PEA range is the more likely reference. Illustration only: at
  30 credits/run, 18 runs ≈ 540 credits.
- Before approval: three manual runs per agent, credits read from the session `usage` record, as in
  `execution-agent.md`. The approved budget is separate from the ~165 credits/day already approved for execution.

## 8. Judging rubric mapping

| Criterion (weight) | Scout | Allocator |
| --- | --- | --- |
| Sharpe (25%) | Targets the one intraday edge found outside QQQ (ORB on stocks in play); value unproven until shadow results exist | Aims to cut exposure on hostile days; bounded so it cannot add leverage |
| Strategy rationale + deterministic risk (30%) | LLM judges surprise; deterministic eligibility, ORB rules and `risk.py` decide; server re-checks timestamp claims | LLM proposes; deterministic clamp, once-per-day, defaults on any failure |
| Qoder usage (30%) | Scheduled cloud agent, read-only SkillHub skills, vault, dashboard panel; schema and rubric are a candidate reusable project skill | Scheduled cloud agent, audited decisions on the dashboard |
| Documentation (15%) | This document, schema, audit table | Same, with stored explanations |

## 9. Phased rollout

Each phase needs the owner's written go-ahead, recorded in `DECISIONS.md`.

| Phase | Scope | Exit criteria |
| --- | --- | --- |
| 0. Build | Endpoints, tables, clamp, tests (schema rejection, routing fields rejected, no execution import, clamp bands, sum > 1 → defaults, once per day, outage → defaults, exits unaffected). No agent, no schedule | `python -m pytest tests -q` and `npx tsc -b` pass; browser check of the panels |
| 1. Shadow logging | Agents run (manual first, then an approved schedule); outputs stored and shown, **zero influence**: allocator `enabled=false`, no ORB sleeve | Credits measured; schema pass rate; link spot-checks |
| 2. Forward evaluation | Deterministic counterfactuals: P&L of default vs clamped weights from realized sleeve returns; open-to-close and ORB-rule outcomes of nominated names by surprise label, in shadow tables only (rule 6) | Owner review. Hindsight makes historical LLM labels unreliable, so this evidence is forward-only; ~6 trading days cannot establish significance |
| 3. Bounded influence | Allocator `enabled=true` within the clamp. Scout gates an ORB sleeve only after that sleeve is specified, backtested with a no-lookahead test, the stop-cadence problem is resolved, and the §6 policy gate is recorded | Rollback: set `allocator.enabled=false` / disable the ORB sleeve; defaults apply immediately; agents keep logging |
