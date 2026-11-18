# Decisions

Single source of truth for this repository. Every rule below is either **confirmed** (backed by a primary source or a
verified system state) or an **assumption** (explicitly labelled, never silently promoted to a rule). When code, README
and this file disagree, this file wins and the other document is corrected.

Last reviewed: 2026-11-17.

## 1. Account and authorization

| Item | Value | Status | Evidence |
| --- | --- | --- | --- |
| Competition paper account | `5829922` (US, market 100, type 2, US$100,000) | Confirmed | `config/trading.json`; structural checks in `backend/app/accounts.py` |
| Legacy paper account | `5825020` (US$1,000,000) — never used | Confirmed policy | `AGENTS.md`; `execution.FORBIDDEN_ACCOUNT_IDS`; preflight rule `not_legacy_practice` |
| Real-money account | Never referenced | Confirmed policy | `AGENTS.md` rule 1–2; MCP connector is the user's real margin account and is never used for trading |
| Account id configurable | Yes (`MOOMOO_ACCOUNT_ID` / config) | Confirmed | `backend/app/config.py` |
| Order submission | Disabled (`allow_order_submission=false`, `execution.mode=dry_run`, `delivery_enabled=false`) | Confirmed | `config/trading.json`; `/api/health` |
| Routing component | Backend emits tickets only; `McpTicketBroker.submit()` always raises | Confirmed | `backend/app/execution.py` |
| Agent-reported state | Requires `EXECUTION_AGENT_TOKEN`; 503 when unset | Confirmed | `backend/app/main.py::require_agent_token`; `test_execution_api.py` |
| OAuth scopes | Market Data / Watchlists only | Confirmed restriction | Workshop deck rule; no scope expansion requested |

**Owner direction, 2026-11-18 SGT (via Claude Code, answers recorded verbatim):** autonomy "Fully automatic";
size "Starter: 10%/sym, 30% total"; shorts "Allow shorts". Follow-up instruction: "Implement on a separate branch and
open a PR. Keep all trading permissions disabled until we complete a supervised end-to-end Strategy A test and give
separate go-live approval." Status: **implemented on branch `auto-execution`, all permissions still disabled.** The
OAuth-scope rule above is unchanged; orders go only through the Qoder MCP `sim_trade_*` path (docs/auto-execution.md).

**Go-live approval, 2026-11-18 03:00 SGT (verbatim):** "do all 5 NOW, if anything fail let me know", covering: deploy
the ticket path, merge the Qoder agent docs, approve the measured Qoder budget (~165 credits/day, ~1,150 for the
remaining competition days), run the first real Strategy A trade end-to-end with Claude Code watching instead of the
owner, and switch to fully automatic. Effective configuration: `mode=paper`, `allow_order_submission=true`,
`automation_enabled=true`, `require_human_approval=false`, adapter `mcp_ticket`, budgets 10%/30%, account 5829922.
Orders only via the Qoder MCP `sim_trade_*` path; the VPS CLI stays quote-only.

**Standing user authorization (verbatim):** "You may implement and test the paper execution system with mocks. You may
NOT submit paper orders, enable autonomous execution, request broader OAuth permissions, or execute any real-money
trades without my separate approval."

## 2. Trading hours and calendar

Competition paper trading window: **4:00 a.m. – 8:00 p.m. ET**, Monday–Friday, exchange trading days.

| Phase | Window (ET) | Market orders | Limit orders | New exposure |
| --- | --- | --- | --- | --- |
| Premarket | 04:00–09:30 | Denied | Allowed | Denied by default (Strategy A: never) |
| Regular | 09:30–16:00 | Allowed | Allowed | Allowed until 5 minutes before the close |
| After-hours | 16:00–20:00 | Denied | Allowed | Denied |
| Closed | 20:00–04:00 | Denied | Denied | Denied |
| Weekend / holiday | all day | Denied | Denied | Denied |

- Confirmed: NYSE Arca Equities early session is 4:00–9:30 a.m. and late session 4:00–8:00 p.m. ET; NYSE American,
  NYSE National and NYSE Texas late sessions also end 8:00 p.m. ET — NYSE "Holidays & Trading Hours".
- Confirmed: on early-close days the regular session ends 1:00 p.m. and the late session ends **5:00 p.m.** ET — same
  page, footnotes for 2026-11-27 and 2026-12-24.
- Confirmed: the enforcement lives in [`backend/app/market_calendar.py`](../backend/app/market_calendar.py) and is used by
  `risk.evaluate`, `ExecutionEngine.evaluate`, the watchdog and the EOD flatten.
- **Assumption:** that the moomoo paper account accepts orders across 4:00–20:00 ET with the same order-type rules as a
  broker's extended-hours session. This comes from the competition brief, not from a moomoo paper API document read in
  this repo. The 4:00 p.m. – 8:00 p.m. boundary is corroborated by NYSE; the 4:00 a.m. premarket opening for ETFs is
  corroborated by NYSE Arca. Submit to the organizers (question Q1).

### 2026 NYSE closures (confirmed)

| Date | Holiday |
| --- | --- |
| Thu 1 Jan | New Year's Day |
| Mon 19 Jan | Martin Luther King, Jr. Day |
| Mon 16 Feb | Washington's Birthday |
| Fri 3 Apr | Good Friday |
| Mon 25 May | Memorial Day |
| Fri 19 Jun | Juneteenth National Independence Day |
| Fri 3 Jul | Independence Day (observed) |
| Mon 7 Sep | Labor Day |
| Thu 26 Nov | Thanksgiving Day |
| Fri 25 Dec | Christmas Day |

### 2026 early closes (confirmed)

| Date | Regular close | Extended close |
| --- | --- | --- |
| Fri 27 Nov | 13:00 ET | 17:00 ET |
| Thu 24 Dec | 13:00 ET | 17:00 ET |

The module also carries 2025 and 2027. Any other year fails closed (`calendar_known=false` → `market_open` denies), so
a stale calendar can never silently trade. Source: <https://www.nyse.com/markets/hours-calendars> (fetched 2026-11-17).

## 3. Risk limits (deterministic, fail-closed)

`backend/app/risk.py` is the only order-approval authority. LLM output can explain a denial, never overrule it.

| Rule | Limit | Behaviour |
| --- | --- | --- |
| Symbol weight | < 40% of equity | Deny |
| Execution symbol budget | < 38% (2% safety buffer) | Deny |
| Gross exposure | ≤ 100% | Deny |
| Leverage | ≤ 1.0× | Deny |
| Daily loss | −2% of day-start equity | Deny new intents; exits allowed |
| Drawdown | −8% | Halve new size |
| Drawdown | −15% | Halt new entries |
| Intraday data age | 900 s | Deny |
| Daily data age | 96 h | Deny (watchdog/reporting) |
| Stale price (order vs last 30m close) | 1% | Deny |
| Order cap | 200 orders/day | Deny |
| Open positions | 100 | Deny new symbol |
| EOD entry block | 5 min before regular close | Deny buys; exits allowed |
| Forced flat | regular close | Backtests flatten; EOD flatten window |
| Kill switch | any time | Blocks entries; liquidation still allowed |

- Competition caps (200 orders/day, 100 positions, 40% concentration, no leverage) are **confirmed** as the rules given
  in the competition brief and encoded in `config/trading.json` + `risk.LIMITS`.
- **Assumption:** the brief's concentration cap applies per symbol across the whole account, which is how it is
  implemented. Organizer confirmation is question Q4.

## 4. Execution correctness

- **Cumulative reports.** The execution agent reports `filled_qty` as the cumulative fill for one ticket. Only the delta
  since the last accepted report moves the ledger. Repeated, duplicate and out-of-order reports are no-ops. A stale
  partial cannot downgrade a fill. A report larger than the ticket or with a non-positive price is rejected.
- **Idempotency.** `paper_orders.idempotency` is unique; a second submit returns `duplicate` without resubmitting.
  Process-wide and per-symbol locks keep concurrent orders inside the 38% budget.
- **Timeout / crash.** An accepted order with a lost response is stored `unknown`; reconciliation matches it by broker
  order id or by the idempotency text embedded in the ticket, applies only the fill delta, and never resubmits.
- **Agent trust boundary.** `/api/execution/agent-state` and `/api/execution/report` require `X-Agent-Token`
  (`secrets.compare_digest`), fail closed with 503 when unconfigured, and reject forged account ids (409), wrong market
  (422) and non-finite numbers. `agent_token` is never returned by `/api/config`.
- **EOD flatten.** Quantity is floored and capped at the open position, so a flatten can never flip a position. Outside
  regular hours the flatten uses a limit order because market orders do not exist there.

## 5. Fee model and backtest costs

Confirmed moomoo US retail schedule (Moomoo Financial Inc. fee schedule, updated 2026-10-01):

| Item | Fee | Side |
| --- | --- | --- |
| Commission (stocks, ETFs, ADRs, REITs) | $0 | — |
| Platform fee | $0 (promotion) | — |
| SEC fee | 0.0000206 × transaction amount, min $0.01/trade | Sells only |
| Trading Activity Fee | $0.00/share | Sells only |
| Consolidated Audit Trail | $0.000003/share (NMS stocks) | Both sides per schedule |
| Non-retail commission | $0.0049/share, min $0.99/order | Only if classified non-retail |
| ADR custodian | $0.01–$0.05/share/year | ADR holders only (not SPY/QQQ/IWM) |

Source: <https://www.moomoo.com/us/support/topic4_66> (fetched 2026-11-17).

- The previous research model ($0.0035/share commission + $0.001/share slippage) is **not** the moomoo schedule. The
  backtester now takes an explicit cost model (`backend/app/costs.py`): the default `moomoo_us_retail_2026_10` applies
  the evidenced fees above, `paper_v2_legacy` reproduces the old assumption, and every run stores the resolved model in
  `diagnostics.cost_model`. Legacy runs are preserved and labelled with the model that produced them.
- **Confirmed effect:** because the SEC fee is ad valorem, the evidenced schedule costs more than the old assumption for
  expensive ETFs and less for cheap ones. Round-trip break-even is ≈$340/share. Re-running the matrix moved SPY −0.29 pp,
  QQQ −0.26 pp, IWM +0.14 pp; equal-capital portfolio +4.40% → +4.26% (fees $421 → $553 over 264 sessions).
- **Assumption A1:** paper (simulated) trades are charged the same schedule as retail live trades. The fee page does not
  discuss paper accounts. Organizer question Q2.
- **Assumption A2:** slippage. Backtests apply a configurable per-share or basis-point slippage to model queue and
  impact. This is a research assumption, not a broker fee; it is stated in every run's diagnostics.
- **Assumption A3:** short borrow is free unless moomoo reports otherwise. Borrow fees are not modelled. Question Q3.

### Event fee schedule (reviewed 2026-11-17)

- The public Qoder challenge announcement (moomoo community post, 13 Nov 2026) confirms the US$100,000 paper balance but publishes **no
  fee table**; it states only "T&Cs apply" and defers details to the kickoff workshop. The Qoder event T&C itself is not publicly readable.
- The closest evidenced paper-account schedule is the **moomoo SG "US Stock Paper Trading Master Challenge"** rules — section 6.9, "Fees:
  a. Stocks": Commission **USD 0**; Platform fee **USD 0.99 per order**; Transaction activity fee **USD 0.000166 per share, capped at USD
  8.30 (sell orders only)**. The same rules state "any fees deducted are purely virtual and involve no real expenses" and that trading is
  limited to US stocks/ETFs/options.
  Source: <https://www.moomoo.com/sg/support/topic5_1173> (fetched 2026-11-17).
- That schedule is implemented as `moomoo_paper_competition_2026_11` in `backend/app/costs.py` and is selectable per run with
  `params.cost_model`. The retail schedule remains the default until the participant T&C is confirmed to match (question Q7). Every run
  stores the model it used, so no two fee bases are ever mixed in one comparison.
- **Sensitivity re-run 2026-11-17** on the current bar cache, in an isolated database copy (no runs were added to the main database):

  | Model | SPY | QQQ | IWM | Equal-capital portfolio | Portfolio fees | Portfolio Sharpe |
  | --- | --- | --- | --- | --- | --- | --- |
  | `moomoo_us_retail_2026_10` | +0.95% | +8.25% | +7.86% | +5.62% | $514 | 0.88 |
  | `moomoo_paper_competition_2026_11` | +0.97% | +8.28% | +7.90% | +4.68% | $1,467 | 0.74 |

  Single-symbol results barely move: at a ~$40–50k position a flat $0.99/order is close to the ad-valorem SEC fee. The portfolio gives up
  0.94 pp because capital is split three ways, so each fill pays the flat fee on a smaller notional. Strategy conclusions are unchanged.
  The earlier 2026-10 matrix in this section was produced on a shorter bar cache; both sets are labelled with the model and cache they used.

## 6. Strategies

### Strategy A — ETF Noise-Band Momentum (production candidate)

- Confirmed methodology: Zarattini, Aziz & Barbon (2025), 14-session time-of-day volatility bands, overnight-gap-adjusted
  boundaries, semi-hourly evaluation, stop at max(band, VWAP) for longs / min(band, VWAP) for shorts, flat at the close.
- Universe SPY, QQQ, IWM; no leverage; long/short and long-only variants; engine version 2.
- **Confirmed decision:** Strategy A trades the regular session only. Premarket/after-hours signals are not routed, because
  bands and stops assume RTH prices and extended-hours liquidity is materially different.
- **Unconfirmed:** the short lifecycle on the paper account (open short → stop → cover) has never been executed; only
  read-only capacity was verified. It remains mock-tested only.
- Results are reported as measured (no tuning on the evaluation window). Current sample: QQQ long/short +6.23% (Sharpe
  0.73); equal-capital portfolio +4.40% vs buy & hold +10.56%. Every variant trails buy & hold on this sample.

- **Trend-day filter, owner decision 2026-11-18 ("lets do trend filter first"; deploy: "Do all four"):** new entries
  only when the symbol's daily ADX(14), computed from completed prior sessions, is above 20; exits, stops and the
  close flatten are never filtered; unknown ADX (warm-up) blocks entries. Enabled by `strategy_a.trend_filter_adx` in
  `config/trading.json`; the paper default (`None`) is unchanged. Standard textbook threshold, not tuned. Evidence
  (engine v2, 2025-11-19 → 2026-11-17, equal-weight SPY/QQQ/IWM): Sharpe 0.64 → 1.19, max DD −3.44% → −1.51%, both
  halves improved (0.31 → 1.13, 0.88 → 1.25). One year of data; 7 variants were screened, so treat as provisional.

- **Size raised, owner decision 2026-11-18 ~11:00 SGT (verbatim):** "Actually why are we doing such small amounts? Why
  can't we use 100% of our money? Do all four." Answer to the sizing question: "100% total (Recommended)". Budgets
  34% per symbol / 100% gross (no leverage); `assert-safe-flags` ceilings raised to match. Sizing is clipped to the gross
  budget for any universe size. risk.py limits (40% symbol cap, 100% gross, 2% daily loss, 15% drawdown halt) unchanged.

- **QQQ only, owner decision 2026-11-18 ("build all NOW" after the 10-year research):** Strategy A trades only
  `strategy_a.symbols` = QQQ. 10-year 30m backtest (2016-2026, research DB, read-only): A is negative on IWM, DIA, TLT,
  GLD, XLE in every cost model and marginal on SPY; QQQ Sharpe 1.10 (2016-21) / 1.60 (2022-26) at the paper fee model,
  0.89 (2022-26) at 2 bp slippage. Research details in docs/IMPLEMENTATION_LOG.md Session 27.

### Overnight sleeves — DIP and TREND (owner: "build all NOW", 2026-11-18)

- `config/trading.json → sleeves`: A (QQQ, intraday, weight 0.30), DIP (RSI(2) dip-buying on SPY, IWM, DIA and nine
  sector ETFs, weight 0.35), TREND (SMA(200) on TLT, IEF, GLD, SLV, USO, UUP, EFA, EEM, VNQ, HYG, weight 0.35).
  Disjoint symbols; weights sum to the 100% gross budget; execution budgets and risk.py still cap every order.
- **Policy change:** long positions of DIP/TREND are held overnight; the close flatten and the flatten watchdog exempt
  them. Everything else (A, unknown positions, any short) is still flat by the close. Invalid sleeve config → no
  overnight exemption at all (fail closed).
- One decision per session on the bar ending 30 minutes before the close (15:30 ET; 12:30 on early closes), executed
  by the 15:33 agent run. Long-only. Shared rule module `daily_strategies.py` (research and live), textbook defaults.
- Evidence (research DB, 2 bp/side): DIP Sharpe 0.45 (2016-21) / 1.19 (2022-26), DD -3.6%; TREND 0.62 / 0.72;
  live-shaped mix with A-QQQ 0.45 / 1.37, DD -4.2%. The mix was chosen after seeing results; treat as provisional.
- ORB on TSLA/NVDA deferred: with stops checked only at 30m closes it degrades (TSLA 0.58/0.67, DD -46%; NVDA
  0.19/0.36). It moves to the AI-scout phase (docs/ai-agents.md).

### Stocks-in-Play sleeve and allocator go live (owner, 2026-11-18 ~12:45 SGT, verbatim answers)

- Context: owner "But we don't have a few days..." (about 7 trading days left). Question: allow scout picks to trade
  from tomorrow, changing "news never triggers a trade" to "news can nominate, price + volume must confirm"?
  Answer: **"Yes, 10% budget (Recommended)"**. Question: switch the allocator on from its first valid run?
  Answer: **"Yes, switch on (Recommended)"**.
- **Rule change (supersedes the Strategy B line below for the SIP sleeve only):** a scout nomination makes a stock
  *eligible*; only the VPS's own price and volume checks trigger an entry; `risk.py` still approves every order;
  sentiment alone still never triggers or vetoes anything.
- SIP sleeve: weight 0.10, at most 2 names/day, long-only, entry only on the first-bar decision (10:03 run) when the
  first 30m bar closed up and its volume is ≥ 1.5x the median first-bar volume of the prior 20 sessions (VPS bars),
  stop at the first bar's low checked each cycle, flat by the close. Evidence for the price/volume part only
  (12 symbols, 2016-2026, 2 bp): long-only breakout on RVOL ≥ 1.5 days Sharpe 0.59 / 0.55 vs -0.02 / 0.19 unfiltered.
  The AI news judgement on top is unproven and is evaluated live.
- Other sleeves rescaled to fund it: A 0.25, DIP 0.33, TREND 0.32. Allocator `enabled=true`; its clamp now keeps
  A+DIP+TREND within the gross budget minus the SIP weight.

### Strategy B — AI News Hunter (shadow only)

- Keeps news/sentiment as context; never triggers or vetoes a trade by itself.
- Price/volume confirmation is required before a shadow entry; provenance and timestamps are stored per item.
- Social sources are added only where legitimately accessible; nothing is fabricated. Shadow metrics are tracked.
- Read-only: cannot call execution endpoints.

### Strategy C — Enhanced Momentum (research/shadow)

- Implementation retained; backtest results are compared per run in the Strategies tab. There is **no** live or shadow
  execution path for C yet — that is a candidate next step, not a completed feature. No tuning on the evaluation sample.
- Simulated strategy results are always shown separately from competition paper performance.

## 7. Automation and scheduling

- Confirmed (Qoder CLI scheduled tasks, `docs.qoder.com/cli/scheduled-reference`): 5-field cron interpreted in the local
  time zone, **no 60-minute minimum**; `*/10` is a documented example. Jitter up to 10% of the interval (max 15 min);
  recurring tasks auto-expire after 7 days; max 50 tasks; a file lock ensures one scheduler process per project.
- Confirmed (Qoder Cloud Agents Forward Schedule API): trigger types `cron`, `once`, `interval`, `manual` with an IANA
  timezone; `execution.max_concurrent_runs`, `max_attempts` (1–2), `timeout_ms`. A trigger that exceeds concurrency is
  recorded as `skipped` with `error.type=concurrency_limit_reached` — overlapping runs cannot stack.
- **Decision:** the first cloud run is signal-only (read data, compute Strategy A state, log a decision). Order delivery
  stays off until the signal-only run's logs are verified.
- **Decision:** no recurring paid schedule is created without explicit user approval. Schedule definitions are prepared
  and documented first in `docs/cloud-schedule.md`; as of 2026-11-17 no template or schedule exists.
- Verified 2026-11-17 (read-only QCA calls): one cloud environment exists (`moomoo-challenge-cloud`,
  `env_00vobm0gl883md6x7prg`) but with networking `limited` — `allowed_hosts: []`, MCP servers disabled and package
  managers disabled. It therefore cannot install `requirements.txt` or reach any network service, so it cannot run the
  backend as-is. A configured environment is a precondition, not an existing capability.
- Implemented: `backend/app/signal_runner.py` performs one idempotent pass (session check, per-symbol Strategy A snapshot
  from stored bars, `signals` + `decisions` + `agent_runs` records). It never imports the execution engine. Run id is
  `signal_A_<bar ts>`; a repeat trigger returns `duplicate`; a lock file blocks overlapping local processes.
- Duplicate protection: idempotency keys derive from the signal timestamp; the risk gate rejects an idempotency key that
  is already open; reconciliation only resolves existing tickets.

## 8. Open organizer questions

| # | Question | Why it matters |
| --- | --- | --- |
| Q1 | Does the paper account accept orders 4:00–20:00 ET, and which order types per session? | Our extended-hours rules are modelled from NYSE, not from a moomoo paper API document. |
| Q2 | Are simulated fills charged the retail fee schedule (SEC fee on sells, CAT)? | Affects reported net performance and the backtest cost model. |
| Q3 | Does paper short selling incur borrow fees or locate requirements? | Short leg of Strategy A. |
| Q4 | Is the concentration cap per symbol per account, and does it include the short leg gross? | Implemented as per-symbol account weight. |
| Q5 | Do paper positions auto-liquidate at the close, or can they carry overnight? | Our policy is flat at the close; the platform's behaviour is unverified. |
| Q6 | Starting equity, ranking metric, and whether drawdown/halt rules are part of eligibility. | Submission reporting. |
| Q7 | Which fee schedule does the competition paper account charge — the $0.99/order platform fee published for moomoo's US paper competitions, or the retail SEC-fee schedule? | Decides which cost model is authoritative for reported net performance. |

## 9. Change control

- Risk limits change only through a reviewed configuration change with a recorded rationale in
  `docs/IMPLEMENTATION_LOG.md`. A limit is never relaxed to make a test pass.
- Execution stays disabled until the user separately authorizes order submission. Enabling `automation_enabled` or
  `allow_order_submission` without written authorization is a policy violation.
- New assumptions are added to this file with the label **Assumption** before they influence behaviour.
