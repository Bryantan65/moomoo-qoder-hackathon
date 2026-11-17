# Risk policy

File: `backend/app/risk.py`. Deterministic, fail-closed, independent of any LLM. Every order intent must pass it; the
dashboard's simulator calls the same function and logs the result.

## Hard limits

| Rule | Limit | Behaviour |
| --- | --- | --- |
| Symbol weight | < 40% of equity | Deny |
| Gross exposure | ≤ 100% | Deny |
| Leverage | ≤ 1.0× | Deny |
| Daily loss | −2% of day-start equity | Deny new intents |
| Drawdown | −8% | Halve new size (`size_reduction = 0.5`) |
| Drawdown | −15% | Halt new entries (`size_reduction = 0`) |
| Intraday data age | 900 s | Deny |
| Daily data age | 96 h | Deny |
| EOD window | 15:55 ET | Deny new buys; exits allowed |
| Forced flat | 16:00 ET | Strategy backtests already flatten every session |

## Evaluation order

1. Kill switch (persisted in `system_state`, survives restarts)
2. Market open
3. Data freshness (missing timestamp is critical)
4. Equity positive
5. Daily loss limit
6. Drawdown halt
7. Execution gate (live mode denied while routing is disabled)
8. Order quantity/price validity
9. Duplicate idempotency key against open paper orders
10. Mode allowlist (`paper`, `shadow`, `backtest`; `live` denied)
11. Post-trade symbol weight
12. Post-trade gross exposure and implied leverage
13. EOD entry block

Any failed check denies the intent. Failures are appended to `risk_events`; the full evaluation is appended to
`decisions` with kind `pretrade_check`.

## Execution gate

Submission additionally requires:

- `execution.allow_order_submission = true` in `config/trading.json` (currently **false**)
- `execution.mode` not `dry_run` (currently **dry_run**)
- an implemented routing component (**does not exist**)
- explicit human approval for the specific activation

All four must hold. There is no code path that submits an order in this build.

## End-of-day and reconciliation

- Backtests flatten at each session's last bar. Simulated results never carry a position overnight.
- EOD liquidation for paper positions is blocked on routing existing; the policy constant is 15:55 ET.
- Reconciliation status is `not_run` because zero paper orders exist. It must be implemented before any routing.

## LLM constraints

- Research, news and coordinator agents may propose and explain. They cannot approve, size above limits, or bypass checks.
- Sentiment is context only; it can never directly trigger or veto a trade. Price/volume rules trigger signals.
- The Risk Auditor's advisory output is logged; the deterministic engine remains authoritative.

## Change control

Do not relax a limit to make a test pass or to fit a narrative. Limits change only through a reviewed configuration
change with a recorded rationale in `docs/IMPLEMENTATION_LOG.md`.
