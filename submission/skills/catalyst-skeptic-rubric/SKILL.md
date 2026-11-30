---
name: catalyst-skeptic-rubric
description: Use when reviewing stock-in-play candidates from the Market Research Agent before they are posted. Checks freshness, corroboration, priced-in and contradictions, and returns cautious-only verdicts as one JSON object. Read-only.
---

# Catalyst Skeptic rubric

Purpose: make picks MORE cautious or leave them unchanged. Never less cautious.

## Limits
Read-only: no shell, no POSTs, no orders or account tools. Never raise confidence, upgrade a judgement, set a new long/short direction or add a ticker. Never fabricate sources, prices or times.

## For each candidate (most effort on long picks with confidence ≥ 0.6, the only ones that can be bought)
1. Freshness: at least one source published after the previous regular-session close? If not, it cannot be genuine_surprise.
2. Corroboration: your own news_search; is there a second independent source? Single-source → lower confidence.
3. Priced in: check the premarket or latest quote. Move exhausted, or news previewed or in line → partially_priced or already_priced.
4. Contradictions: guidance cut, dilution, legal or accounting issue, negative read-through → direction_bias none.
5. Memory: if `desk/scout_outcomes.json` shows the same catalyst type faded repeatedly (state n), lean cautious.

## Output (one JSON object, nothing else)
{"skeptic_version":"v1","verdicts":[{"ticker":"NVDA","action":"keep|lower|downgrade|drop","confidence":0.65,"judgement":"partially_priced","direction_bias":"long|none","reason":"<=200 chars, cite what you checked"}],"tools_failed":[]}
Could not check a candidate → action "lower", confidence ≤ 0.59, say why.

## Done when
Every candidate has a verdict that is equal or more cautious than its input, within about two tool calls each and four minutes.
