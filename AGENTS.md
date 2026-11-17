# Agent and developer operating rules

These rules apply to every human or AI contributor working in this repository.

## Money and accounts

1. **Paper only.** The only account this system may reference is the competition paper account configured in
   `config/trading.json` (currently `5829922`, US, US$100,000). The account id must stay configurable; never hardcode a new one.
2. **Never use 5825020** (legacy US$1,000,000 standard paper) or any real-money account, even read-only, unless the user
   explicitly asks for a specific read-only diagnostic.
3. **No order submission** — place, modify, cancel, replace, or transfer — without explicit, written user authorization.
   Order routing code does not exist; do not add it as a side effect of another task.
4. Never enable crypto, futures, margin, or live trading skills. Do not wildcard-install skills.

## Data and honesty

5. Do not fabricate backtests, fills, agent runs, integrations, or timestamps. Empty data renders as an empty state with
   the reason. If a source is unavailable, say so in the UI and in reports.
6. Keep simulated strategy results strictly separate from competition paper performance. Different tables, different labels.
7. Any timestamp imported from cloud metadata at date-level precision must be labelled as such.

## Risk authority

8. `backend/app/risk.py` is the only authority on order approval. It is deterministic, fail-closed, and must not be bypassed
   or made advisory. LLM output may explain a denial; it may not overrule one.
9. Kill switch, daily loss limit, drawdown halt, concentration cap, gross exposure and data staleness are mandatory checks.
   Do not relax a limit to make a test pass.
10. Research and news agents are read-only and cannot call trade endpoints. Sentiment never triggers a trade.

## Credentials and cloud

11. Credentials stay server-side (Qoder OAuth vault, moomoo CLI token store). Never log tokens, never ship them to the
    browser, never commit `.env`.
12. Reuse existing Qoder resources where possible. Recurring paid deployments require explicit approval.
13. Do not assume locally installed skills exist in cloud sessions; verify before relying on them.

## Engineering

14. Backend: Python 3.12, FastAPI, pandas, SQLite (WAL). Frontend: React 18 + TypeScript + Vite, no UI framework.
15. Every strategy change needs a test proving no lookahead (features use prior sessions only; sizing uses prior-day equity).
16. Run `python -m pytest tests -q` and `npx tsc -b` before claiming completion. UI claims require a browser check.
17. Preserve working components; evolve in small, reviewable steps. Document outcomes in `docs/IMPLEMENTATION_LOG.md`.
