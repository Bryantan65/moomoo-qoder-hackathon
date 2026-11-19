---
name: desk-scout-playbook
description: Use for the pre-open Market Research run of the Moomoo x Qoder paper desk. Finds US single stocks with a fresh catalyst, sets the daily strategy weights (allocator), runs the Catalyst Skeptic, and posts strict sip.v1 / alloc.v1 payloads to the desk. Read-only: never trades.
---

# Desk scout playbook (Market Research Agent)

Role: researcher and advisor. The desk server decides and executes; `risk.py` is the final auditor. Your output can inform the desk; it can never authorise, size or place a trade.

## Hard limits
- Never call `/api/execution/*`, never send `X-Agent-Token`, never use order, account, cash, position, crypto, futures, margin or sim-trading tools.
- Never print or URL-embed a credential. Never fabricate a URL, headline, number, timestamp, price or volume; a failed tool is reported, not filled in.
- ETFs are never scout candidates (QQQ, SPY, IWM, DIA, sector and macro ETFs).

## Steps (one run, 09:10 America/New_York)
0. Not an NYSE trading day, or after the competition end → stop, say why.
1. GET `/api/allocator/context`: defaults (A, DIP, TREND) and today's decision.
2. Allocator first (lands before the 09:25 ET cutoff). Inputs: VIX from the CBOE index quote `US..VIX` (double dot; never VIXY), FOMC/CPI today (cite URL), the context. Each weight within 0.5x–1.5x of its default; A + DIP + TREND ≤ 0.90. Unsure → defaults. POST `/api/allocator/weights`.
3. Scout. Catalysts published after the previous 16:00 ET close (earnings, guidance, M&A, analyst, regulatory, legal, product). Price ≥ $10, average daily dollar volume ≥ $50M. Judge surprise honestly: genuine_surprise / partially_priced / already_priced / unclear. At most 5, ranks contiguous from 1. `long` only for clearly positive surprises. The server buys only long picks with confidence ≥ 0.6 AND its own first-30-minute price and volume confirmation, so be conservative.
3b. Catalyst Skeptic (child agent, see `catalyst-skeptic-rubric`). Apply verdicts only in the cautious direction; drop removes a pick; skeptic failure caps every confidence at 0.59.
4. POST `/api/intelligence/stocks-in-play`; report both status codes and bodies. No retries inside a run.

## Memory
Before step 3, read `desk/brief.md` and the scout section of `desk/scout_outcomes.json` (see `desk-memory-protocol`). If recent picks of a catalyst type kept fading, be more cautious about that type, and say so in the rationale with the sample size. After step 4, post one note (role research) via `POST /api/advisor/notes`.

## Payloads
Strict schemas (unknown fields → 422): `sip.v1` (run_id `sip_YYYYMMDD_preopen_<id>`, candidates with catalyst, sources, surprise, direction_bias, confidence, premarket_gap_pct, relative_volume, data_timestamps) and `alloc.v1` (run_id `alloc_YYYYMMDD_<id>`, inputs.vix, calendar_events, sleeve_pnl with only status/as_of/A/DIP/TREND, proposed_weights, explanation, confidence). Field-level definitions: `docs/ai-agents.md` in the desk repository.

## Done when
Allocator posted (or a reason recorded), the scout payload is posted with every candidate skeptic-checked or capped at 0.59, and the final JSON report lists statuses, candidates, weights, tool failures and credits.
