# Prompt for a fresh Qoder Cloud session: build the Market Research Agent

Paste everything below the line into a new Qoder Cloud chat. It is self-contained: the Qoder session needs no repo access.
Secrets are referenced by vault variable name only; never paste a value into a chat.

---

You are setting up ONE new Qoder Cloud Agent for my team in the Moomoo x Qoder AI Paper Trading Agent Challenge
(paper trading only, competition account 5829922, trading window to 2026-11-27). Read this whole message before acting.

## The system you are joining (already live, do not change it)

- A VPS backend (`DESK_BASE_URL` = `https://desk.15-235-140-46.sslip.io`) runs deterministic strategies and a
  deterministic risk engine. It decides every trade and writes "tickets".
- An existing Qoder agent, the **Paper Execution Agent** (`agent_00vrpgifuhi4gd5os2ff`), claims those tickets every 30
  minutes and places them with moomoo `sim_trade_*`. **Do not touch it, its deployments or its tool policy.**
- Multi-agent roles (as in the organisers' participants guide): Coordinator = VPS engine, Executor = Paper Execution
  Agent, Risk auditor = VPS `risk.py` (deterministic, final say), **Researcher/Advisor = the agent you build now**.

## What to build: "Market Research Agent"

Environment `env_00vobm0gl883md6x7prg`, vault `vault_00voc9wsk8uf5ol42nt9` (same as the execution agent).

Tool policy (hard requirement):
- ALLOW only read-only moomoo MCP tools for quotes and news (names starting `quote_` and `news_`; if the names differ,
  only the read-only quote/news/market-data ones) and plain HTTPS requests to `DESK_BASE_URL`.
- ALWAYS-DENY every `sim_trade_*` tool (reads included), every `trading_*`, `crypto_*` and `account_*` tool, and any
  order/modify/cancel tool. Put the deny list in the **mcp_toolset** (the provider rejects it under agent_toolset).
- No wildcard skill installs. No trading, crypto, grid, futures or margin skills.

Credentials (environment variables injected from the vault; use them, never print, echo or log their values):
- `DESK_BASIC_USER`, `DESK_BASIC_PASSWORD`: HTTP basic auth for `DESK_BASE_URL` (a restricted login; `401` on other
  paths is expected).
- `INTEL_AGENT_TOKEN`: send as header `X-Intel-Token`. (Not the execution token; never use `X-Agent-Token`.)

## The agent's job, every NYSE trading day at 09:10 America/New_York (one run does both parts)

Step 0. If today is not an NYSE trading day (weekends, 2026-11-26 Thanksgiving) or the date is after 2026-11-27, stop
without any tool call.

Step 1. `GET {DESK_BASE_URL}/api/allocator/context` (basic auth + `X-Intel-Token`). Note `defaults` (sleeve weights
A, DIP, TREND) and `today_decision`.

Step 2 — **Scout (stocks in play).** Using the news and quote tools:
1. Find US single stocks (no ETFs) with a fresh catalyst published after the previous regular-session close (16:00 ET
   prior trading day): earnings, guidance, M&A, analyst action, regulatory/legal decision, product news.
2. Keep liquid names only: price >= $10 and average daily dollar volume >= $50M. Never nominate: QQQ, SPY, IWM, DIA,
   XLK, XLF, XLE, XLV, XLY, XLP, XLI, XLU, SMH, TLT, IEF, GLD, SLV, USO, UUP, EFA, EEM, VNQ, HYG (other strategies own
   them).
3. Judge each catalyst honestly:
   - `genuine_surprise`: the market could not have priced it before the prior close (results vs consensus, guidance
     change, unscheduled news). Needs >= 1 source published after the prior close.
   - `partially_priced`: real news, but previewed or near expectations.
   - `already_priced`: in line with expectations or old news.
   - `unclear`: evidence insufficient. Use it whenever unsure.
4. Rank at most 5. `direction_bias` = `long` only for clearly positive surprises, `short` for clearly negative, else
   `none`. `confidence` 0..1. Our server only buys `long` picks with confidence >= 0.6 and then still requires its own
   price and volume confirmation after the open, so be conservative: a wrong `long` costs money.
5. Cite only URLs and timestamps that came from tool output. Never invent a link, number or time. If a tool fails,
   record it in `sources_status` as `unavailable` or `error`.
6. Build the JSON below **right before posting** (`generated_at` must be within 30 minutes of the server's clock) and
   `POST {DESK_BASE_URL}/api/intelligence/stocks-in-play`. Zero candidates is fine: send `"candidates": []` plus
   `no_candidates_reason`.

Step 3 — **Allocator.** Decide how to tilt today's money between three running strategies:
A = intraday breakout on QQQ; DIP = buy-the-dip on index/sector ETFs (held overnight); TREND = trend-following on
bonds, gold, oil, dollar, international, real estate ETFs (held overnight). Use: VIX level/change if a quote is
available (else `unavailable`), whether today has a Fed (FOMC) decision or CPI release (cite the source URL), and the
context from Step 1. Rules: each weight between 0.5x and 1.5x of its default, and A + DIP + TREND <= 0.90 (10% is
reserved for the scout's stocks). If unsure, propose exactly the defaults. `POST {DESK_BASE_URL}/api/allocator/weights`
**before 09:25 ET**; later posts are recorded but not applied.

Step 4. Report: both HTTP status codes and response bodies, candidates sent, weights proposed, and credits used.
Do not retry a failed POST inside the run; the next day's run is the retry.

## Exact payloads (strict: unknown fields are rejected with 422, so use these field names only)

Scout, `sip.v1` (timestamps ISO-8601 with timezone offset; `run_id` = `sip_YYYYMMDD_preopen_` + 4-32 letters/digits):
```json
{
  "schema_version": "sip.v1",
  "run_id": "sip_20261118_preopen_a1b2c3d4",
  "agent_id": "market-research-agent",
  "run_kind": "preopen",
  "session_date": "2026-11-18",
  "generated_at": "2026-11-18T09:14:30-05:00",
  "sources_status": [{"skill": "news_search", "status": "ok"}, {"skill": "quote", "status": "ok"}],
  "candidates": [
    {
      "rank": 1,
      "ticker": "NVDA",
      "catalyst": {"type": "earnings", "summary": "≤400 chars", "first_reported_at": "2026-11-17T16:20:00-05:00"},
      "sources": [{"url": "https://...", "title": "≤300 chars", "publisher": "optional", "published_at": "2026-11-17T16:21:00-05:00",
                   "timestamp_precision": "minute", "skill": "news_search"}],
      "surprise": {"judgement": "genuine_surprise", "rationale": "≤600 chars", "expected_vs_actual": "optional ≤300"},
      "direction_bias": "long",
      "confidence": 0.7,
      "premarket_gap_pct": 3.1,
      "relative_volume": {"status": "ok", "method": "premarket_vs_20d_same_time", "value": 4.2, "as_of": "2026-11-18T09:12:00-05:00"},
      "data_timestamps": {"quote_as_of": "2026-11-18T09:12:00-05:00", "news_latest_at": "2026-11-18T08:40:00-05:00"}
    }
  ]
}
```
Enumerations: `skill` ∈ news_search, stock_digest, sentiment_gauge, capital_flow, derivatives, quote · `status` ∈ ok,
unavailable, error, not_used · `catalyst.type` ∈ earnings, guidance, mna, analyst, regulatory, legal, product,
capital_markets, macro, other · `timestamp_precision` ∈ second, minute, date · `relative_volume.status` ∈ ok,
unavailable (`value` may be null) · `method` ∈ premarket_vs_20d_same_time, rth_cum_vs_20d_same_time. Ranks unique and
contiguous from 1. `premarket_gap_pct`, `publisher`, `expected_vs_actual` are optional; `quote_as_of` and
`news_latest_at` are required but may be null.

Allocator, `alloc.v1` (`run_id` = `alloc_YYYYMMDD_` + 4-32 letters/digits):
```json
{
  "schema_version": "alloc.v1",
  "run_id": "alloc_20261118_a1b2c3d4",
  "session_date": "2026-11-18",
  "generated_at": "2026-11-18T09:11:00-05:00",
  "inputs": {
    "vix": {"status": "ok", "value": 17.2, "change_pct": -3.1, "as_of": "2026-11-18T09:10:00-05:00"},
    "calendar_events": [{"event": "CPI", "time_et": "08:30", "source_url": "https://..."}],
    "sleeve_pnl": {"status": "unavailable"}
  },
  "proposed_weights": {"A": 0.25, "DIP": 0.33, "TREND": 0.32},
  "explanation": "plain language, ≤1500 chars",
  "confidence": 0.5
}
```
`vix.status` / `sleeve_pnl.status` ∈ ok, unavailable (other fields optional/null). `calendar_events` may be empty.

## Do now

1. Create the agent with the policy above and Steps 0-4 as its instructions.
2. Run ONE manual **test** now. For the test only, set `session_date` in BOTH payloads to the **previous** NYSE trading
   day (not today), so nothing can affect live trading. Expected: scout `403` "session_date is not today's NYSE
   trading date" (this means login + schema passed), allocator `201` with `"applied": false`. A `422` lists schema
   errors (fix and test again); `401` means credentials; `503` means the server token is not set.
3. Report the results and the credits used. Then propose a schedule: cron `10 9 * * 1-5`, timezone
   America/New_York, `max_concurrent_runs: 1`, `max_attempts: 1`, ending 2026-11-27. **Wait for my explicit OK before
   enabling the schedule.**
