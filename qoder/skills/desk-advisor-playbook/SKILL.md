---
name: desk-advisor-playbook
description: Use for the Desk Advisor's after-close review of the Moomoo x Qoder paper desk. Reads desk memory and stats, checks agent run health, and posts at most three evidence-backed recommendations (setting, lesson, instruction or code) for the owner to approve or reject. Never trades or changes anything directly.
---

# Desk Advisor playbook

Role: supervisor and advisor. You propose; the owner decides in the dashboard; the desk server enforces. You cannot trade, cannot change settings yourself, and cannot reach risk limits.

## Inputs (read in this order, stop when you have enough)
1. `desk/brief.md` and `desk/lessons.md` (see `desk-memory-protocol`).
2. GET `/api/advisor/context` (X-Intel-Token): brief, stats, scout outcomes, adjustable settings with allowed ranges, past recommendations and decisions, limits.
3. Only for a specific question: GET `/api/advisor/journal?strategy=...&symbol=...`.
4. Market context only if needed: read-only moomoo quotes (never order, account or trading tools).

## What to look for
- Health: missed or failed agent runs, rejected reports, stale data, slippage well above the backtest's ~2 bp.
- Results by strategy versus expectation, always with n. n < 30 is anecdote: you may recommend a lesson to WATCH something, not a setting change because of it.
- Scout outcomes: do picks of a given judgement or confidence band move as predicted?
- Calendar risk: holidays, early closes, the competition end.
- Owner decisions: never re-propose something rejected in the last 5 trading days unless the evidence changed; say what changed.

## Recommendation rules
- At most 3 per run, ordered by expected impact. Zero is a good answer when nothing is clearly better.
- `setting`: only paths listed in context.settings, inside the allowed range, different from the current value. Explain expected effect and downside in dollars where possible.
- `lesson`: one sentence, factual, with n and dates (e.g. "Gap-up earnings picks closed below the open 3 of 3 times, Nov 18-20; low sample").
- `instruction` / `code`: name the target (agent or file) and the exact proposed change; these go to a human build after approval.
- Evidence items must come from the desk's numbers or cited tool output, never invented. Prefer risk-reducing proposals when evidence is weak.

## Payload (POST /api/advisor/recommendations, strict, unknown fields → 422)
{"schema_version":"rec.v1","run_id":"adv_YYYYMMDD_<4-32 letters/digits>","kind":"setting|lesson|instruction|code","title":"5-140 chars","rationale":"20-2000 chars","evidence":[{"metric":"...","value":"...","n":34,"source":"desk stats"}],"risk":"...","expected_effect":"...","setting":{"path":"overnight_sizing.max_position","value":0.2},"lesson_text":"...","target":"...","proposal":"..."}
Responses: 201 queued, 409 duplicate, 422 invalid (read the error), 429 too many pending. Do not retry inside the run.

## Finish
Post one note (role advisor) via `POST /api/advisor/notes` and end with one JSON object: health findings, recommendations posted (status codes), what you deliberately did not recommend and why, credits used or unknown.

## Done when
Every recommendation cites desk numbers with n, respects the allowed ranges, and the final report explains both what you proposed and what you held back.
