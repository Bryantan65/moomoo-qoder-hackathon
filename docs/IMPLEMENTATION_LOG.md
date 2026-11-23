# Implementation log

## 2026-11-17

### Built

- Repository scaffold: `backend/`, `frontend/`, `config/trading.json`, `reference/`, `docs/`, `data/`.
- Backend modules: config, SQLite schema (WAL), guarded moomoo CLI wrapper, history-kline importer with paging, metrics,
  Strategy A features + event-driven backtest, run persistence, deterministic risk engine, account verification, FastAPI API.
- Frontend: React 18 + Vite + TypeScript, dark desk UI with Overview, Strategies, Market Intelligence, Agent Operations,
  Risk Center and Trade Journal. Hash routing, live UTC/ET clock, status chips, equity chart, run/trade inspection,
  fail-closed order simulator, kill-switch control.
- Docs: README, AGENTS.md, strategy methodology, risk policy, this log.

### Fixed during build

- `_session_frame` called `.date` on a Series; now uses `.dt.date`/`.dt.strftime` (caught by tests).
- Windows npm shim: Python could not launch extension-less `moomoo`; added `_resolve_binary()` using `shutil.which`
  (resolves `moomoo.CMD`).
- Health endpoint 500'd when the CLI was unavailable; now returns a degraded payload with the error.
- Risk `duplicate_order` detail claimed "already active" even when the key was new; detail is now conditional.
- Frontend: `${}` inside a quoted JSX className, missing `strategy` in the order-check payload, `unknown` metric type.

### Tested successfully

- `python -m pytest tests -q` → **12 passed**:
  - CLI guard rejects order/cancel/trade verbs and empty commands.
  - Bar parser handles moomoo envelopes, string and epoch timestamps, and ignores garbage.
  - σ never changes when the current session's prices are altered (no lookahead).
  - Gap-adjusted band formula verified row by row.
  - Backtest stays flat at every session close; sizing never exceeds prior equity; long-only never shorts.
  - API config is paper-only with routing disabled; unimplemented strategies are labelled; universe enforcement; fail-closed
    risk denial for live mode and missing data.
- `npx tsc -b` clean; Vite dev server serves all six pages; screenshots at 1500 px reviewed in a real browser.
- Live risk evaluation: a live-mode SPY buy was denied on mode, execution gate, missing data and unknown equity; decision and
  9 critical events were persisted.
- Data import attempted: CLI returned `authentication required: no stored token` per symbol; surfaced verbatim, no data
  written.

### Blocked (at build time)

- Local moomoo OAuth login. `moomoo auth login` prints an approval URL; attempts expired before approval. *(Resolved
  later the same day; see the session-2 section below.)*
- Official skill installation. Investigation of `MoomooOpen/moomoo-agent-hub` at pinned revision
  `ec092d2b4c21868ae285f65d9b30f7adb44f860e` found 11 skills. Safe subset for this desk: `moomoo-quote`,
  `moomoo-news-search`, `moomoo-stock-digest`, `moomoo-comment-sentiment`, `moomoo-sim-trading`, and the three
  `moomoo-unusual-*` skills. Excluded: `moomoo-trading`, `moomoo-crypto`, `moomoo-grid-strategy`. The installer is a
  wildcard-capable external package; the execution classifier blocked installation until the user explicitly names the
  source repository. No skills were installed.

## Session 2 — OAuth, real market data, first real Strategy A matrix

### Data pipeline fixes

- **Parser read the wrong time field.** moomoo `history-kline` rows carry `time_key` (ms epoch) and `date`
  (YYYYMMDD). `_FIELD_ALIASES["time"]` listed `date` but not `time_key`, so the parser fell back to the date int, which
  fails the epoch heuristic, and every bar was silently dropped (the first import wrote 0 rows). `time_key` /
  `time_key_ms` now rank first, and a bare YYYYMMDD int is still accepted as a fallback.
- **Daily bars are labelled at the session close.** moomoo stamps daily bars at 00:00 New York; the importer now
  re-labels them 16:00 New York so daily and 30-minute frames share one session definition.
- **30-minute bars are stamped at bar end.** A session is 13 bars labelled 10:00 → 16:00. The 10:00 bar's open is the
  09:30 open and the 16:00 bar's close is the official close; verified against the daily frame for SPY on 2026-11-16
  (open 749.66, close 739.95 in both frames).
- **Partial sessions are excluded.** moomoo history contains half days (Nov 28, Dec 24) and days with missing bars
  (12 of 290 sessions in the SPY sample, e.g. 2026-03-04 only carries 13:30–16:00). Bands and session-open sizing
  assume a full session, so `build_features` keeps only full 13-bar sessions, plus a newest session that started at the
  open (live/in-progress day). Dropped sessions are reported in run diagnostics (`partial_sessions`,
  `partial_bars_dropped`).
- **Health reported the wrong login state.** The CLI returns `token.status = "logged in"`; the health check compared
  against `"logged_in"` and always said offline. Status is now normalized before comparison.

### Imported data (real, quote-only OAuth)

| Symbol | 1d bars | 30m bars | 30m range (UTC) | Full sessions |
| --- | --- | --- | --- | --- |
| SPY | 370 | 3,700 | 2025-09-11 → 2026-11-16 | 278 of 290 |
| QQQ | 370 | 3,700 | 2025-09-11 → 2026-11-16 | 278 of 290 |
| IWM | 370 | 3,700 | 2025-09-11 → 2026-11-16 | 278 of 290 |

### Strategy A matrix (real data, no leverage, paper costs)

Window: the first σ-ready session to 2026-11-16; 264 traded sessions. Buy & hold is fee-free over the identical window.

| Symbol | Mode | Total return | CAGR | Sharpe | Max DD | Hit | PF | Trades | Exposure | Buy & hold |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SPY | long_short | +1.65% | +1.58% | 0.29 | −4.53% | 38% | 1.06 | 260 | 28% | +10.57% |
| QQQ | long_short | +6.23% | +5.94% | 0.73 | −5.53% | 40% | 1.14 | 268 | 27% | +9.25% |
| IWM | long_short | +5.33% | +5.08% | 0.64 | −10.51% | 35% | 1.12 | 266 | 28% | +11.85% |
| SPY | long_only | −1.48% | −1.42% | −0.42 | −2.26% | 39% | 0.89 | 119 | 15% | +10.57% |
| QQQ | long_only | −0.27% | −0.26% | −0.03 | −4.76% | 38% | 0.99 | 122 | 14% | +9.25% |
| IWM | long_only | −0.81% | −0.77% | −0.13 | −6.44% | 38% | 0.96 | 125 | 14% | +11.85% |

Honest read: in this 14-month sample the strategy trades about one round trip per session, is in the market only
13–28% of bars, and **underperforms fee-free buy & hold on every symbol**. QQQ is the best of the six runs, which
matches the paper's preference, but the gap to buy & hold is too large to call this a primary paper candidate on this
sample. The paper's headline performance comes from a longer 2016–2023 sample that includes high-trend intraday
regimes; no leverage or volatility targeting is used here. Publishing these results is required by Working Rule 8 —
nothing is adjusted or cherry-picked.

### Tested successfully (session 2)

- `python -m pytest tests -q` → **16 passed**, including new regression tests: real `kline_list`/`time_key` payload,
  daily close labelling, YYYYMMDD fallback, and partial-session exclusion.
- Real import through `POST /api/data/import`: 370 daily + 3,700 30m bars per symbol, all `status = ok`.
- Session alignment spot checks: 13 bars per session, 10:00–16:00 labels, 30m close equals daily close (739.95).
- `POST /api/backtests/run` persists all six runs (trades, equity, signals) in SQLite; dashboard reads them back.
- Execution gate still `dry_run`, `allow_order_submission = false`, moomoo login quote-only (`trade: false`).

### Account verification (read-only)

`POST /api/account/verify` on 5829922: **4 of 5 structural checks pass** (configured, visible in the sim account list,
recognized competition account, not the legacy 5825020). The funds query fails closed with
`PERMISSION_DENIED / HTTP 403` because the CLI token only carries `quote:read`, `quote:write`
(`permissions.trade = false`). No funds snapshot exists, so the dashboard shows "no account snapshot yet" rather than
estimated numbers. Reading funds requires a broader OAuth scope (trade-related); that is a user decision and has **not**
been requested or granted. `funds_snapshot()` was hardened to select the record whose `acc_id` matches the configured
account and to leave `total_asset` empty when no tagged record matches.

### Run journal hygiene

Earlier dev-iteration backtests (computed before the partial-session filter) remain in `backtest_runs`. They are
distinguishable by the absence of `diagnostics.partial_sessions`, and by returns of +0.73% (SPY) instead of +1.65%.
An attempted scoped delete was blocked by the execution classifier, so they were left in place; the six runs above are
the current, documented results.

### UI verification

Headless Chrome at 1500 px: Overview shows coverage READY for all six series, the real σ/band snapshot (SPY close
739.95, band 744.04–760.03, implied **flat** because the session is closed), and strategy cards now include a Mode
column. The Strategies page renders the real run list, equity curve and trade table.

### Open decisions / next actions

1. Strategy A selection is now evidence-based: QQQ long_short (+6.2%, Sharpe 0.73) leads, but all modes trail buy &
   hold. Decide whether A stays the primary paper candidate or becomes a shadow strategy while a longer history
   (more sessions, 1m VWAP) is imported.
2. Backfill more history if the API allows (paging beyond 10 pages) to widen the sample, and optionally 1-minute bars
   for exact VWAP.
3. Account funds snapshot: blocked on OAuth scope (quote-only). Ask the user before requesting a broader scope; until
   then account equity stays blank by design.
4. Strategy B shadow plumbing (news may inform, never trigger trades).
5. Approve the explicit skill install command if desired:
   `npx skills add MoomooOpen/moomoo-agent-hub#ec092d2b4c21868ae285f65d9b30f7adb44f860e -a qoder -s '<skills>' -y`
   with an explicit list, never `*`.

## Session 3 — Strategy A validation, Strategy B, Strategy C

### Strategy A validation (no parameter tuning)

- Engine v2 (partial-session filter, gap-adjusted 30m bands, VWAP trailing stop, $0.0035/sh + $0.001/sh costs) reran the
  full matrix. Same results as v1 on clean sessions: SPY +1.65%, QQQ +6.23%, IWM +5.33% (long_short).
- Long-only is negative on all three symbols (SPY −1.48%, QQQ −0.27%, IWM −0.81%). The short leg carries the edge here.
- Equal-capital portfolio: **+4.40%, Sharpe 0.68, max DD −4.18%** vs buy & hold +10.56% and matched risk +3.20%.
  Matched risk = fee-free buy & hold scaled to the strategy's mean bar exposure; cash (0%) is the third benchmark.
- 1-minute VWAP comparison (`POST /api/validation/vwap`): endpoint and UI state implemented; blocked with 409 because
  there are no 1-minute bars and the CLI is logged out, so it cannot fetch them. Runs will be tagged `validation` and
  kept out of comparison tables.
- Legacy handling: v1 runs stay in SQLite, are flagged `legacy` with a reason, are excluded from all summaries, and are
  shown with an amber badge in the runs table. 18 A runs are legacy; current runs are marked `CURRENT`.
- Short selling on 5829922: structural checks pass, but permission/funds reads return 403 while logged out and no
  short-locate flag is exposed. Reported as **unconfirmed**, not assumed.

### Strategy B — AI News Hunter (shadow only)

- `backend/app/news_hunter.py`: deterministic catalyst classifier (earnings/guidance/analyst/M&A/regulatory/product/
  capital/macro), sentiment from positive/negative term counts, dynamic discovery from moomoo volume/gainers/losers
  ranks, watchlist with 5-day TTL and confidence ≥ 0.50, time-of-day cumulative volume alerts (≥ 2× prior 20-session
  median at the same bar index), price confirmation on stored 30m bars.
- Shadow replay: catalyst within 72h of a Strategy A breakout gates the entry at the next bar open ± slippage; own
  `shadow_runs`/`shadow_trades` ledger, 20% notional per symbol, trailing stop, forced flat at close. No order code.
- UI: Market Intelligence page (news feed with source links and timestamp precision, watchlist, confirmations, volume
  alerts, shadow ledger, source status) plus a Strategy B tab. With no live feed it renders empty states that say why.
- Tests: 8 in `backend/tests/test_news_hunter.py`, including next-open fill accounting and a no-lookahead test where
  news stamped after the signal close cannot gate an entry.

### Strategy C — Enhanced momentum (shadow research)

- `backend/app/enhanced_momentum.py`: time-of-day relative volume ≥ 1.5×, 60-session volatility-rank percentile ≥ 0.60,
  and breadth gates (≥ 66% of universe above VWAP for longs, ≤ 34% for shorts). Bands/VWAP/exits reused from A.
- Fixed pre-registered defaults, not tuned. Results: SPY +2.60% (14 trades), QQQ +2.27% (17), IWM +1.93% (11); all trail
  buy & hold. Gates cut exposure to ~2%, so matched risk is low — the strategy is effectively flat most of the time.
- Own runs, signals and performance; nothing promoted to paper.

### Dashboard

- Strategy comparison card: A per-symbol + portfolio rows (backtest class), C rows (backtest class), B shadow row
  (shadow class), with buy & hold where defined and legacy/validation/current state badges.
- Strategy tabs deep-linkable (`#/strategies?tab=B|C`); tab state survives reloads of the hash.
- All pages kept operational during development.

### Tests / verification

- `python -m pytest tests -q` → 29 passed; `npx tsc -b` clean.
- Headless Chrome at 1500 px verified: comparison table incl. A buy & hold and portfolio, Strategy C tab (snapshot,
  gates, runs) and Strategy B tab (shadow ledger empty state, guardrails). Screenshots in `.shots/`.

### Remaining blockers

1. OAuth login (quote scope) — blocks live news, discovery, 1-minute import, VWAP validation, and funds snapshot.
2. Short-selling capability on 5829922 — unconfirmed; needs a broader token or a user-supplied broker confirmation.
3. Official moomoo news/digest/sentiment skills — not installed; explicit non-wildcard command awaiting approval.
4. Execution lifecycle tests (reconciliation, duplicate prevention, watchdog, forced close) — dry-run only until the
   user authorizes anything beyond that.

## Session 4 — Official skill feeds without OAuth (2026-11-17)

Constraint re-confirmed: the workshop deck asks for **Market Data + Watchlists only**; Accounts & Orders and Trade
Execution stay unchecked. The pending broad-scope CLI login (`quote trade accid:*`) was cancelled — nothing was granted.

### What actually needs OAuth, and what does not

| Capability | Transport | OAuth needed? | Status |
| --- | --- | --- | --- |
| Quotes, news by symbol | moomoo MCP connector (read-only) | No (connector) | Working |
| News search (`moomoo-news-search`) | `POST/GET ai-news-search.moomoo.com/news_search` | No | Live in Strategy B |
| Comment sentiment (`moomoo-comment-sentiment`) | `ai-news-search.moomoo.com/stock_feed` | No | Live on Intelligence page |
| Unusual flows / derivatives / signals (`moomoo-unusual-*`) | `moomoo` CLI (`moomoo unusual …`) | Yes (CLI token) | CLI logged out — not connected |
| 1-minute bars, account funds | `moomoo` CLI | Yes (CLI token) | Blocked |

So the deck's "market data only" setup is sufficient for strategies A–C as implemented: quotes come from the MCP
connector and bars from the importer cache; news and sentiment from the skills' public HTTP endpoints.

### Integration details

- `backend/app/news_hunter.py`: `fetch_skill_news()` (UA `moomoo-news-search/0.0.2 (Skill)`) and
  `fetch_community_sentiment()` (UA `moomoo-comment-sentiment/0.0.4 (Skill)`), both plain `urllib`, 12 s timeout,
  no credentials, no account reads. `collect_news()` prefers the HTTP skill and only falls back to CLI news when the
  CLI is logged in.
- `publish_time` arrives as epoch **seconds in a string**; `_coerce_news_ts` coerces numeric strings.
- `/stock_feed` recognises keyword forms inconsistently (`SPY.US` sometimes 1004 "unknown security"); the fetcher now
  tries `SYM.US`, `SYM`, `US.SYM` in order. IWM has no community feed at all — rendered as "Feed unavailable" with the
  raw provider message, not as zero sentiment.
- Feed text is clean HTML with `<nnstock>` tags; some posts arrive double-encoded (UTF-8 read as cp1252). `_clean_html`
  now unescapes entities and repairs the mojibake when the pattern matches; lone surrogates are dropped.
- Community sentiment is deterministic lexicon scoring of public posts, stored in `system_state` key
  `intelligence.sentiment`, surfaced as `community` in `/api/intelligence`. It is context only and never gates a trade.
- Refresh result carries `collection.sources` (`news-search HTTP`, `moomoo CLI`) so the UI states provenance.

Verified 2026-11-17: refresh collected 60 headlines from `news-search HTTP` (0 new — all deduplicated), community feeds
SPY 20 posts / QQQ 20 posts / IWM unavailable. No catalyst headline in the 72 h window (macro/political only), so the
Strategy B watchlist is legitimately empty; no shadow trades were fabricated.

### Install path for the official skills (when the user approves)

Explicit, per-skill, read-only only — never the wildcard from the hub README:

```
npx skills add MoomooOpen/moomoo-agent-hub#<pinned-rev> -a qoder -s moomoo-news-search -s moomoo-comment-sentiment
```

`moomoo-unusual-*` additionally needs the CLI token; installing them grants nothing by itself, but their data path stays
offline until a quote-only re-login happens. `moomoo-trading`, `moomoo-crypto`, `moomoo-grid-strategy` are excluded.

### Tests

- `python -m pytest tests -q` → 34 passed (new: news payload parsing, code!=0 error path, feed keyword fallback,
  sentiment aggregation, entity/mojibake cleaning).
- `npx tsc -b` clean; headless Chrome 1500 px screenshot `.shots/intel-community-2.png` shows live sentiment, source
  badges and the honest IWM empty state.

### Competition guardrails (same session)

- `risk.LIMITS` now carries the deck's hard caps: `max_orders_per_day = 200`, `max_open_positions = 100`.
- `evaluate()` denies with `order_rate_limit` when the day's order count is unknown (`None` fails closed) or at the cap,
  and with `open_position_limit` when the intent would open a 101st name. Adds to an existing name do not trip the
  position cap.
- `/api/risk/check-order` counts today's `paper_orders` since New York midnight and passes the count into
  `MarketContext.orders_today`. With routing absent the count stays 0 — the ledger is the only source and no order is
  ever submitted.
- `tests/test_risk.py`: 199 allowed / 200 denied, unknown count denied, 100-position boundary blocks a new symbol but
  allows an add-on. Risk Center renders both caps. 38 tests pass.

### Execution dry-run additions

- `backend/app/watchdog.py`: read-only freshness watchdog over the local bar cache. 30-minute streams are judged only
  during regular hours (pre-open/closed markets are not flagged), limit 45 min; missing streams are counted separately.
  Exposed as `data_watchdog` on `/api/risk` and rendered on Risk Center.
- Forced-close window (`risk.eod_liquidation_due`) now unit-tested: 15:56 ET inside, 15:40/16:11/weekends/out of
  positions outside. Backtests and the shadow replay remain flat into every close; live liquidation stays disabled.
- Reconciliation still reports `not_run` with the reason "no paper orders exist" — nothing is fabricated.
- `tests/test_watchdog.py` (empty cache, stale during RTH, fresh, closed-market exemption) and forced-close cases.
  43 tests pass.

### Still open

1. Quote-only CLI re-login (user decision) — unlocks 1-minute VWAP validation, unusual-activity skills, funds snapshot.
2. Paper order routing and broker reconciliation — intentionally absent until explicitly authorized.

## Session 5 — Gated paper execution engine (2026-11-17)

Scope: implement and test the paper execution system **with mocks only**. No order was submitted, no automation was enabled,
no OAuth scope was requested. `config/trading.json` still has `allow_order_submission: false`, `automation_enabled: false`,
`mode: dry_run`.

### Capability verification (read-only MCP, no orders)

| Question | Evidence | Answer |
| --- | --- | --- |
| Do the existing tools support simulated orders? | Qoder MCP `moomoo` server exposes `sim_trade_input_order`, `sim_trade_max_buy_sell`, `sim_trade_position_list`, order history and cancel | Yes, through the existing connector; no new OAuth needed |
| Is 5829922 the right account? | `sim_trade_account_list`: title "Moomoo x Qoder AI Paper Trading Agent Challenge", `acc_type` 2 (paper), market 100 (US) | Verified |
| Is 5825020 different? | Same list: `acc_type` 1, US margin practice | Yes — engine hard-rejects it |
| Cash / buying power | `sim_trade_cash_info`: total_asset 100,000, cash 100,000, `max_power_long` 200,000 | Margin 2× is available; the engine enforces cash-only and no leverage itself |
| Short selling | `sim_trade_max_buy_sell` (acc 5829922, US.SPY, market order): `max_sell_short_qty 225`, cash buy 112, margin buy 225 | Supported; entries require a verified short capacity |
| Could the backend place orders? | The MCP connector belongs to the Qoder agent, the moomoo CLI is logged out | No — the backend cannot reach MCP, hence the ticket design |

### Engine (`backend/app/execution.py`)

- Broker abstraction (`MockBroker` for tests, `McpTicketBroker` in production). The ticket broker never sends anything: when
  delivery is enabled it emits an approved payload that a Qoder agent must execute via `sim_trade_input_order` and report back
  (`POST /api/execution/report`). Until the agent reports verified account state (`POST /api/execution/agent-state`), every
  preflight fails closed.
- Preflight: configured account, not 5825020, market 100, broker reachable, identity match, account type 2, challenge title,
  trading permission, positive equity.
- Deterministic evaluation: `risk.evaluate` (failure list unchanged) plus engine checks — stale price vs last 30m close
  (>1% rejected), 38% per-symbol budget, cash + 1% buffer for buys, verified short capacity for new shorts, EOD entry block
  (15:55 ET), optional scheduler heartbeat, duplicate idempotency.
- Submission path: process-wide lock + per-symbol lock → persistent idempotency (row insert with UNIQUE) → evaluate → store
  status (`blocked`, `blocked_disabled`, `pending`) → broker call → `filled` / `partially_filled` / `submitted` / `rejected` /
  `failed` / `unknown`. `unknown` (timeout after acceptance) is never resubmitted; reconciliation resolves it by broker id or
  ticket text and books the delta.
- Ledger: `execution_positions` (engine book) is updated from fills; `execution_fills` stores each reported fill with broker id.
  Reconciliation compares broker vs engine book, reports mismatches (never auto-heals), and records `reconciliation_runs`.
- EOD flatten: closes the broker-reported book only, quantity capped at `floor(abs(qty))`, so it can never flip a position;
  a flip would raise a critical `flatten_overshoot` event.
- Scheduler: `heartbeat()` stored in `system_state`; automated entries can require a fresh tick; missed ticks block entries.
- Risk semantics fix (no cap changed): kill switch, daily-loss cutoff, drawdown halt and the EOD window now block only
  exposure-**increasing** orders. Previously they also trapped exits, which would have made EOD liquidation impossible after a
  halt. Caps and thresholds are untouched; four new tests pin the exit carve-out.

### API and dashboard

- New endpoints: `GET /api/execution`, `GET /api/execution/health`, `POST /api/execution/proposals|evaluate|submit|reconcile|
  flatten|heartbeat|agent-state|report`. `/api/journal` now serves real paper orders and fills; `/api/risk` serves the latest
  reconciliation and honest EOD status.
- New **Execution Desk** page: trading gate, account/permission checks, scheduler & watchdog, reconciliation, Strategy A
  proposals with read-only evaluation, paper orders, fills, ledger positions, recent decisions. Delivery-disabled state is
  explicit ("no ticket is dispatchable and no order is sent"). Journal's Paper tab renders orders + fills.
- Browser-verified (headless Chrome, `data/exec-page.png`): preflight shows 6 failing checks with the reason "No agent-reported
  paper account state yet", 0 orders, 0 fills, "Delivery disabled".

### Tests — 71 passed

`test_execution.py` (20): successful buy/sell, insufficient cash, concentration, duplicate prevention, rejection, partial fill,
timeout-after-accept resolved by reconciliation without resubmission, simultaneous orders cannot breach the symbol budget,
stale/missing data, EOD flatten without flip, EOD entry block, account mismatch / wrong type / forbidden 5825020, missing
trading permission, delivery-disabled no-op, kill switch blocks entry but allows liquidation, short entry capacity, missed
heartbeat, unmanaged broker position detected, ticket broker fail-closed then green after verified agent state.
`test_execution_api.py` (8): status fail-closed, agent-state 409 for 5825020, preflight green after verified state, delivery
gate blocks even with green preflight, unknown ticket 404, ticket report updates order/ledger, empty flatten, journal separation.
Full suite: **71 passed**; `npx tsc -b` clean.

### Still open / blockers

1. No order has been submitted. Enabling `automation_enabled` + `allow_order_submission` requires explicit written approval and
   a deployed execution agent that can call the `sim_trade_*` tools.
2. The practice account for a future real simulated-order lifecycle test is **5825020** (named by the user for that purpose
   only); it was not contacted during this task.
3. Cloud cron minimum is 60 minutes; the 30-minute cadence and the 15:55 ET flatten need the local Qoder cron or a deployment
   with minute-level scheduling.

## Session 6 — External review fixes: exposure, report idempotency, agent auth (2026-11-17)

Independent review findings (ChatGPT, private repo) — all three confirmed and fixed.

1. **Gross exposure double count** (`risk.py`). The order branch added the projected *total* symbol value to a gross
   figure that already included the existing position, so every add-on was counted twice (95% held + a 1% add-on read as
   131%). The projected value now *replaces* the symbol's current exposure. Caps are unchanged. Two regression tests pin
   96% (allowed) and 101% (denied).
2. **`record_report()` double counting** (`execution.py`). Reports carry the cumulative `filled_qty` for a ticket, but the
   code applied the full value on every call. Now only the delta since the last accepted report moves the ledger, under
   the engine lock. Repeats are no-ops, stale partials cannot downgrade a fill, and overfills (`> ticket qty`), negative or
   non-finite quantities, missing prices and unknown statuses raise `ValueError` (HTTP 422).
3. **Unauthenticated trust boundary** (`main.py`). `/api/execution/agent-state` and `/api/execution/report` accepted any
   caller, so any client could forge account facts (turning preflight green) or inject fills. Both now require
   `X-Agent-Token` matching the server-side `EXECUTION_AGENT_TOKEN` (`secrets.compare_digest`); with no token configured
   they return 503 (fail closed). Payloads are validated with Pydantic: account id and market must match the configured
   paper account, cash/positions/short capacity must be finite numbers, and report status is allowlisted.
   Residual, documented: `/api/execution/heartbeat` remains unauthenticated; it only marks scheduler liveness and cannot
   create fills or account facts. Paper delivery stays hard-disabled; no order was sent.

### Tests — 80 passed

+2 `test_risk.py` (gross exposure regression), +2 `test_execution.py` (cumulative report delta, overfill/status rejection),
+5 `test_execution_api.py` (token required, fail-closed without token, forged identity/positions rejected, duplicate report
no double count, invalid status/overfill rejected). Full suite **80 passed**; `npx tsc -b` clean.

## Session 7 — Exchange calendar, session gate, DECISIONS.md (2026-11-17)

### Evidence gathered

- NYSE "Holidays & Trading Hours" (fetched 2026-11-17): Arca Equities early session 4:00–9:30 a.m. ET; early session and
  late session 4:00–8:00 p.m. ET for Arca Equities / American / National / Texas; early closes 1:00 p.m. regular and
  5:00 p.m. late; full 2026 holiday list including Thanksgiving (Nov 26) and the Nov 27 / Dec 24 early closes.
- moomoo US fee schedule (moomoo.com/us/support/topic4_66, updated 2026-10-01): $0 commission, $0 platform fee, SEC fee
  0.0000206 × notional on sells (min $0.01), TAF $0.00/share sells, CAT $0.000003/share, non-retail $0.0049/share min
  $0.99. Recorded. The backtest cost model is still the old assumption; parameterisation is the next task.
- Qoder CLI scheduled tasks reference: 5-field cron in local time, **no 60-minute minimum**, 7-day auto-expiry, jitter
  ≤10% of interval, missed-run prompt at start, single-process file lock. The earlier "60-minute cloud minimum" claim was
  wrong and has been removed from the README.
- QCA Forward Schedule API: cron/once/interval/manual triggers with IANA timezone, `max_concurrent_runs`, `max_attempts`
  1–2, skipped runs recorded as `concurrency_limit_reached`.

### Built

- `backend/app/market_calendar.py`: frozen `Session` (phase, trading_day, holiday, early_close, rth_open/close,
  extended_open/close, entry_cutoff, calendar_known), 2025–2027 holidays and early closes, phase resolution
  (closed → premarket → open → after_hours), `order_type_allowed` (market orders RTH only), `strategy_allows_phase`
  (Strategy A = RTH only). Years outside the table fail closed.
- `risk.py`: `MarketContext.session` / `.extended_hours`; session-aware `market_open` (denies unknown years), new
  `extended_hours_entry` check, session-aware `eod_window`, `eod_liquidation_due` from the calendar (cutoff → close+10m).
- `execution.py`: builds the session once per evaluation, passes it to risk, adds `strategy_session` and
  `order_type_session` checks, blocks entries at `entry_cutoff`, returns the session in the reference payload, and uses a
  limit order for EOD flatten outside RTH (market orders do not exist there).
- `watchdog.py`: session-aware staleness (only flags during trading phases) and session in `data_health()`.
- `main.py`: `/api/health` and `/api/config` expose the current session.

### Docs

- `DECISIONS.md` created: confirmed rules with sources, hours/holiday/early-close tables, risk limits, execution
  correctness, fee schedule vs the research assumption, strategy A/B/C scope, scheduling facts, and six open organizer
  questions. Assumptions are labelled individually and never presented as confirmed rules.
- `docs/risk-policy.md` rewritten: removed the false "routing component does not exist", "no code path that submits an
  order" and "reconciliation is not_run because it must be implemented" statements; documents the ticket model, the
  session checks and the real reconciliation behaviour.
- `README.md`: test counts corrected, the "60-minute cloud minimum" claim removed, execution-gate invariant rewritten to
  match the ticket broker, calendar and `DECISIONS.md` added to the architecture map.

### Tests — 97 passed

+16 `test_market_calendar.py` (phase boundaries, RTH window, Thanksgiving, day-after early close at 12:55/13:00/17:00,
order-type restrictions, Strategy A RTH-only, holiday denial, unknown-year fail-closed, extended-hours opt-in, watchdog
phases) and +4 `test_execution.py` (after-hours entry denied for A, after-hours exit only as a limit, early-close entry
block at 12:56, holiday blocks all orders). `python -m pytest tests -q` → **97 passed**; `npx tsc -b` clean.

Nothing was submitted, no automation was enabled, no schedule was created.

## Session 8 — Parameterised cost model, matrix re-run (2026-11-17)

### Cost model (`backend/app/costs.py`)

- `CostModel` with named components: commission/share, SEC fee (rate × notional, sells only, min $0.01), TAF/share
  (sells only), CAT/share (both sides), slippage/share (labelled assumption). `fees(qty, price, is_buy)` and
  `fill_price(price, is_buy)` are the only cost entry points.
- Two models: `moomoo_us_retail_2026_10` (default; fee schedule updated 2026-10-01) and `paper_v2_legacy` (the old
  $0.0035/share assumption, kept to reproduce prior runs).
- `strat.Params` now carries `cost_model` (id) and an optional `slippage_per_share` override (default `None` keeps the
  model value). Strategy A, Strategy C and the Strategy B shadow replay all price fills through the same model.
  `diagnostics.cost_model` records the resolved model for every run, including the portfolio run.

### Re-run (same data, same signals, costs only)

| Run | Legacy model | Moomoo retail | Delta | Fees (legacy → retail) |
| --- | --- | --- | --- | --- |
| SPY long_short | +1.65% | +1.36% | −0.29 pp | $256 → $536 |
| QQQ long_short | +6.23% | +5.97% | −0.26 pp | $290 → $560 |
| IWM long_short | +5.33% | +5.47% | +0.14 pp | $723 → $574 |
| SPY long_only | −1.48% | −1.61% | −0.13 pp | $115 → $243 |
| QQQ long_only | −0.27% | −0.40% | −0.13 pp | $128 → $251 |
| IWM long_only | −0.81% | −0.75% | +0.06 pp | $329 → $259 |
| Portfolio long_short | +4.40% | +4.26% | −0.14 pp | $421 → $553 |

IWM improves: its ~$240 price makes the ad valorem SEC fee cheaper than the old per-share commission; SPY (~$740) and
QQQ (~$600) pay more. Break-even is ≈$340/share of round-trip notional. Buy & hold benchmarks are unchanged (fee-free).
The conclusion does not change — every variant still trails buy & hold on this sample.

`paper_v2_legacy` runs stay in the journal as history; the new runs are the current matrix. Nothing was tuned: signals,
sizing and exits are untouched.

### Tests — 103 passed

+6 `test_costs.py` (retail buy = CAT only, sell = SEC on notional with $0.01 minimum, retail sell fee > legacy at ETF
prices, slippage direction, unknown model rejected, params default + slippage override) and the Strategy B replay test
now asserts P&L against the cost model instead of a hard-coded commission. Full suite **103 passed**.

### Second run of the Sprint list

- 1-minute VWAP remains blocked (CLI logged out). No schedule created, no order sent.

## Session 9 — Signal-only runner, QCA schedule audit (2026-11-17)

### Audit (read-only, no resources created)

`list_forward_schedules`, `list_forward_templates` and `list_forward_environments` are all empty. One agent exists:
`Market Research Agent` (v2, moomoo MCP read-only, every order/account/crypto tool `always_deny`). No cloud run is
recorded. From the Forward Schedule schema: cron/once/interval/manual triggers with IANA timezone, `max_concurrent_runs`,
`max_attempts` 1–2, `timeout_ms`; an over-concurrency trigger is recorded `skipped`, so runs cannot stack.

No schedule, template or environment was created — a recurring paid schedule needs explicit approval, and even a
one-shot cloud run needs an environment, an identity and a Vault-held repository token that do not exist yet.

### Built — `backend/app/signal_runner.py`

- One pass per invocation: session check (weekend/holiday → `skipped`, no signals), newest 30-min bar per symbol,
  Strategy A snapshot from stored bars, one `signals` row per symbol, one `decisions` row (`signal_run`) and one
  `agent_runs` row carrying the per-symbol snapshot and freshness.
- Never imports `execution`; the payload states `execution: "disabled"`.
- Idempotent: run id `signal_A_<newest bar ts>`, `INSERT OR IGNORE` on the primary key; a repeat trigger returns
  `duplicate`; a crashed run older than 20 min can be taken over; `data/.signal_runner.lock` blocks overlapping local
  processes (stale after 15 min).
- Honest failure modes: missing bars → `status: failed`; stale bars → `fresh: false` with `bar_age_seconds`.
- `POST /api/signals/run` exposes the same pass; `python -m app.signal_runner` is the cron entry point.

### Verified on real data (premarket, 2026-11-17 05:15 ET)

Run `signal_A_1794862800`: `3/3 symbols evaluated; 3 new signal(s); stale: SPY, QQQ, IWM` (last bars 2026-11-16 16:00 ET,
correct for premarket; implied signal `flat` for all three). Immediate re-run → `duplicate`, no new rows. One
`agent_runs` row, three `signals` rows, one decision.

### Docs

- `docs/cloud-schedule.md`: audit, verified platform capabilities, the exact prepared schedule configuration
  (`0,30 4-20 * * 1-5` America/New_York, `max_concurrent_runs=1`, 10-minute timeout, Bash/Read/Write only, no MCP),
  open preconditions (approval, environment, identity, Vault token, persistence of `data/trading.db`) and the checks to
  run after activation.
- `DECISIONS.md` §7 and README updated accordingly.

### Tests — 109 passed

+6 `test_signal_runner.py`: one run per bar with duplicate suppression, a new bar starts a new run, closed market
skipped, stale bars flagged, lock prevents overlap, missing bars fail without fabricating signals. Full suite
**109 passed**.

## Session 10 — Bridge lifecycle regression tests

### Added — `backend/tests/test_execution.py` (+5 tests)

- Short lifecycle: sell-to-open with verified capacity (ledger −50, cash +,1500) then a limit buy-to-cover at the
  trailing-stop price; ledger and broker book both flat, cash unchanged apart from the 1-point gain.
- Cover reduces exposure even when `short_capacity` is unverified (the gate only requires capacity for entries).
- Crash/timeout dedupe: a timed-out submit (`unknown`) followed by an agent report books the fill once; a later
  reconcile sees no unresolved order and does not double-book (`execution_fills` stays at 1).
- Report after reconciliation is a no-op (same bar: no extra shares, order stays `filled`).
- After-hours flatten (17:00 ET) submits **limit** orders for both a long and a short position, never flips, and leaves
  the ledger and broker flat.

### Docs

- README: execution-test counts corrected (31 + 13 = 44) and suite size updated to 114; removed the stale "97-test"
  claim.

### Tests — 114 passed

`python -m pytest tests -q` → **114 passed**. No order submitted; delivery remains disabled; no cloud schedule created.

## Session 11 — Honest automation status + submission readiness

### Fixed stale claims

- `/api/agents` no longer reports a "cloud cron minimum 60 minutes" or that 30-minute cadence is impossible. It now states
  the verified trigger model (5-field cron + IANA timezone, no documented minimum), the overlap policy
  (`max_concurrent_runs=1`, overlapping triggers recorded `skipped`) and links the prepared schedule.
- The environment claim was corrected after read-only QCA calls: `moomoo-challenge-cloud`
  (`env_00vobm0gl883md6x7prg`) exists but has networking `limited` (`allowed_hosts: []`, MCP and package managers
  disabled), so it cannot install requirements or reach the network. No forward environment, template or schedule exists.
- `DECISIONS.md` §6/§7 updated: Strategy C has no shadow execution path (it was overstated); the restricted environment
  is listed as a precondition, not a capability.
- Agents page: scheduling card, environment row and run footnote now match the API; run sources distinguish cloud imports
  from local `signal-runner` passes. Browser-verified.

### Readiness

- `docs/submission-readiness.md`: implemented/verified table, test results, cloud status, MCP bridge status, practice-account
  options (read-only `sim_trade_account_list`: only `5825020`, forbidden by default, or the competition account after the
  start), blockers and the five decisions that need the user or organizers.

### Tests — 114 passed

No code path to an order was added or executed; delivery remains disabled.

## Session 12 — Review findings: proposal parity, operator auth, fill-report guard, freshness, fees, cloud minimum

Addressing the independent review of `c593ffb` (six findings). Order submission and delivery stay disabled; no order was
evaluated, submitted or scheduled.

### 1. Strategy A proposals replay the tested rules

- New `strategy_noise_band.decide_bar()` is the single decision function for one bar: forced session-close flatten,
  trailing stop at `max(band_upper, VWAP)` / `min(band_lower, VWAP)`, optional same-bar reversal, then fresh entry.
  `run_backtest` now calls it, so the backtest and the live path cannot drift.
- `ExecutionEngine.proposals()` no longer calls `news_hunter.price_confirmation()`. It builds features, refuses bars older
  than 900 s, reads the ledger position, sizes with `_size_for_day` on per-symbol capital, and emits entry/exit/reversal
  actions from `decide_bar`. Response gains `action`, `reason`, `status`
  (`ok`/`stale`/`warming_up`/`none`/`unavailable`) plus `stale` and `warming_up` lists.
- `test_proposals.py` (5): every rule through `decide_bar`; a full backtest signal stream replayed action-for-action;
  live proposal entry sizing; session-close exit from a held ledger position; stale bars produce no proposal.

### 2. Operator write boundary

- New `require_control_token` dependency: `X-Control-Token` vs `CONTROL_TOKEN`, `compare_digest`, **503 when unset**,
  401 when missing/wrong. Applied to `POST /api/execution/{submit,reconcile,flatten,heartbeat}` and
  `POST /api/risk/kill-switch`.
- `/api/execution/evaluate` intentionally stays open: it records an intent and evaluation and delivers nothing; it is the
  dashboard simulator. Documented in README and `docs/risk-policy.md`.
- Health/config expose `control_token_configured`. Dashboard gains a top-bar control chip storing the token in
  `sessionStorage` only.
- `test_control_token.py` (6): 401 without/with wrong token on all five endpoints, 503 when unconfigured, heartbeat and
  kill-switch succeed with the token, and submit remains `blocked`/`blocked_disabled` even with a valid token.

### 3. Fill-report safety

- `record_report()` now refuses tickets outside `REPORTABLE_STATUSES` (`pending`, `unknown`, `submitted`,
  `partially_filled`, `filled`) — blocked, delivery-disabled, failed and rejected tickets cannot be filled by report.
- `MockBroker` gained a pre-acceptance `failed` outcome so the regression is testable.
- +3 tests: blocked, blocked_disabled and failed tickets each raise `ValueError` and leave the ledger, fills and ticket
  status untouched.

### 4. Signal freshness

- `run_once()` refreshes bars first: `market_data.import_intraday(symbol, "30m", max_pages=2)`, rate-limited to once per
  60 s via `system_state.signal_runner.last_refresh`; per-symbol failures are reported and cached bars are still
  evaluated.
- Signals are recorded **only for fresh bars**. New `stale` outcome (`actionable: false`, `signals_recorded: 0`, no
  `signals` row) separates a completed-but-stale pass from an actionable one. Payload adds `actionable`, `refresh`,
  `stale`. CLI gains `--no-refresh`; `POST /api/signals/run` accepts `refresh`.
- `test_signal_runner.py` (9): refresh called before evaluation, refresh failure reported with cache evaluation, cooldown,
  stale pass records nothing, plus the existing idempotency/lock/skip cases.

### 5. Competition fees

- `moomoo_paper_competition_2026_11` cost model added from the moomoo SG paper-competition rules §6.9 ($0.99/order,
  TAF 0.000166/share sells capped $8.30, no SEC/CAT). The Qoder event post publishes no fee table.
- Retail stays the default; `params.cost_model` selects the event model. `DECISIONS.md` §5 records the source, the
  sensitivity and question Q7.
- Sensitivity (current cache, isolated DB copy): portfolio +5.62% → +4.68%, fees $514 → $1,467, Sharpe 0.88 → 0.74;
  single symbols move <0.05 pp.

### 6. Cloud minimum

- `docs/cloud-schedule.md` now specifies the smallest viable environment (Python 3.12, package installs or a prebuilt
  image, `webapi.moomoo.com`, moomoo CLI + headless token on a persistent volume), the persistence options
  (`TRADING_DB_PATH` + volume, or a committed artifact that would need a small import endpoint) and the activation
  checklist. Nothing was created; no recurring run exists.
- `docs/submission-readiness.md`, `README.md`, `docs/strategy-a.md`, `docs/risk-policy.md` updated with the new
  boundaries, counts and the re-measured results.

### Tests — 135 passed

`python -m pytest tests -q` → **135 passed**; `npx tsc -b` clean. Next run remains blocked on user decisions (Q7, cloud
approval, CLI re-login, order authorization).

## Session 13 — Two-agent architecture, intelligence runner, cloud verification

1. **Roles.** Exactly two operational Qoder Cloud Agents now exist. `agent_00vobltbb75s0ery4rsm` was promoted to
   **Market Intelligence Agent** (v3); `agent_00vrpgifuhi4gd5os2ff` was created as **Paper Execution Agent** (v1). Both
   keep moomoo MCP read tools; every order, real-account and crypto tool is `always_deny` on both. The execution agent's
   submission path is therefore disabled at the tool level, not just in prose.
2. **Local intelligence runner.** New `backend/app/market_intelligence.py` composes the existing modules: Strategy A via
   `signal_runner.run_once` (refresh, 2700 s freshness gate, per-bar idempotency), Strategy B news/community context,
   Strategy C regime-gate shadow state, and proposals persisted to `agent_runs` (id `mi_<bar ts>`) and
   `decisions(kind=market_intelligence_run)`. The module never imports the execution engine and writes no
   `paper_orders`; proposals are explicitly not tickets.
3. **API + dashboard.** `POST /api/agents/intelligence/run` added; `/api/agents` now returns the two-role roster, the
   latest intelligence run and both cloud agent ids. Agent Operations renders the latest proposals, rejections and the
   unchanged handoff notice, with a manual "Run intelligence pass" button.
4. **Stale/duplicate proof.** Running against cached bars returned Strategy A's existing duplicate for the newest bar
   (`signal_A_1794862800`) and recorded no second run; the unit tests cover stale rejection and per-bar dedupe.
5. **Cloud verification.** A one-off session (`sess_00vrpqj29qy2onank87i`, 1.11 credits) ran the Market Intelligence
   Agent with the vault attached and no local dependency: 75 read-only moomoo tools (69 quote + 7 read/sim tools), all
   quotes stale at the 2026-11-16 close, no proposal emitted, 5829922 visible, zero errors. It also corrected the schema:
   `ktype=7` is 15-minute, `ktype=8` is 30-minute (the local importer already used 8).
6. **Scheduling.** `create_forward_schedule` supports cron/once/interval/manual with timezone and concurrency limits but
   requires a forward template and identity, neither of which exists. The cloud environment has no network egress to the
   local backend, so a scheduled cloud run cannot update the database or dashboard. Nothing was scheduled.
7. **Mock handoff verified.** A proposal-shaped SPY intent was pushed through the deterministic gate before the open:
   `POST /api/risk/check-order` (shadow) returned `allowed=false` with 6 critical violations (data age 56,668 s vs 900 s
   limit, zero equity snapshot, −100 % day P&L, drawdown halt, weight/exposure), and `POST /api/execution/evaluate`
   returned `allowed=false` (account not yet agent-verified, stale bars, no cash snapshot). `paper_orders` and
   `execution_fills` stayed 0 → 0 across both calls. The delivery-disabled path (checks pass → `blocked_disabled`,
   decision recorded, broker never called) is covered by the existing mock tests
   (`test_delivery_disabled_records_intent_but_sends_nothing`, `test_submit_stays_blocked_even_with_the_token` and
   `tests/test_execution_api.py`); the live submit endpoint remains operator-gated and 503s locally.
8. **Tests.** `python -m pytest tests -q` → **142 passed** (7 new intelligence tests); `npx tsc -b` clean.

## Session 14 — Cloud → local ingestion, real cloud run, schedule prepared

1. **Pull, not push.** The cloud environment has no egress (`allowed_hosts: []`, MCP-only), so the cloud cannot POST to
   the backend. Integration is: cloud session finishes → local Qoder automation pulls the session's `agent.message`
   JSON → `POST /api/agents/intelligence/ingest` (loopback clients only, 403 otherwise) → `agent_runs` row with
   `source=qca-pull` + `decisions(kind=cloud_intelligence_run)`. The ingest stores proposals as
   `proposed_not_routed`, drops routing fields (`qty`, `order_type`, `acc_id`, …) and rejects stale/unknown-symbol
   proposals. Idempotent on `cloud_mi_<platform event epoch>`.
2. **Timestamp integrity.** The demo agent wrote `run_ts: 2026-11-17T14:00:00Z` while the platform recorded the event
   at `12:57:48Z`. Ingest anchors on `session_finished_at`, keeps the claimed time as `cloud_run_ts` and appends a
   drift note to the summary (displayed in the dashboard). A test pins this behaviour.
3. **Real cloud run.** `sess_00vrr5fjbmm0wzpauje1` (MIA v3, vault attached) ran at 12:57 UTC pre-market: fetched 30m
   klines for SPY/QQQ/IWM (all 2026-11-16 16:00 ET, age 61,200 s), quotes and market state
   (`PRE_MARKET_BEGIN`), 3 news searches, zero account/order calls, zero errors. Total usage **17.51 credits**
   (6.14 model + MCP calls) — the earlier 1.11 figure was model-only.
4. **Ingested automatically.** The session's JSON was pulled and ingested (`cloud_mi_1794920268`, status `stale`,
   3 stale rejections, 0 proposals); a replay returned `duplicate`; `paper_orders`/`execution_fills` stayed 0. The
   dashboard was checked in the browser: "CLOUD PULL" badge, session id, 17.51 credits, per-symbol stale rejections and
   the "proposals are not tickets" notice all render.
5. **Local pull automation.** Qoder automation `59b4a954-8e0d-4a0d-a7ef-ae43817f2121`, cron `6,36 10-16 * * 1-5`
   America/New_York, expires 2026-11-28 23:59 SGT. Manual test run succeeded in 21 s and correctly received `duplicate`.
6. **Cloud schedule prepared, not activated.** `docs/cloud-schedule.md` carries the exact `create_forward_schedule`
   payload (cron `1,31 10-16 * * 1-5` ET, `max_concurrent_runs=1`, `max_attempts=1`, stop 2026-11-27 16:30 ET). Still
   blocked on a forward template and identity, and the honest cost is ~228 credits/day (~1,800 total), pending approval.
7. **Tests.** `python -m pytest tests -q` → **150 passed** (8 new ingest tests); `npx tsc -b` clean.

## Session 15 — Cost review, independent freshness, guarded schedule

1. **Cost review (measured).** The 2026-11-17 demo run cost 17.51 credits (6.14 model + MCP calls); the verification run
   was 1.11 model-only. The full cloud grid (85 runs, 18–27 Nov) would cost **≈1,488 credits** (~228/day). A hybrid —
   local Python `signal_runner` every 30 minutes plus three cloud Market Intelligence passes per day (10:15, 13:15,
   15:45 ET) plus a daily decision audit — costs **≈525 cloud credits** and keeps the cloud path exercised end to end.
   Recommendation recorded in `docs/cloud-schedule.md`: hybrid. Signals stay local and deterministic; cloud supplies
   independent intelligence and auditing.
2. **Local pull automation paused.** Task `59b4a954-8e0d-4a0d-a7ef-ae43817f2121` (cron `6,36 10-16 * * 1-5` ET,
   Full Access, 14 local agent runs/day) consumes local model credits per run; the cron tool does not expose a per-run
   credit figure. It was disabled (`enabled=false`, `pauseReason=manual`, `nextRunAt=null`) pending approval. The
   `/api/agents` scheduling block reports `paused (manual)` and the dashboard shows it.
3. **Independent freshness validation.** `market_intelligence._bar_epoch()` resolves the bar timestamp from the payload
   (epoch s/ms, numeric strings, ET datetime strings) and `_normalize_cloud_proposal()` recomputes
   `data_age_seconds = platform_event_epoch − bar_ts`. The agent's own `data_age_seconds` is stored only as
   `reported_age_seconds`, with an `age_note` when they differ by more than 60 s. Rejections: `missing_bar_time`,
   `malformed_bar_time`, `misaligned_bar` (30-minute grid), `future_dated` (bar after the anchor + 60 s), `stale`
   (age > 2700 s), `strategy_not_actionable`, `invalid_side`, `band_inconsistent`, `outside_universe`. Alignment is
   checked before future-dating so a mid-bar payload is reported as misaligned. Ingest requires `session_finished_at`:
   without a verified platform event time it refuses the payload outright.
4. **No bypass path.** Ingest strips routing fields (`qty`, `order_type`, `limit_price`, `ticket`, `order_id`, `acc_id`),
   stores `status=proposed_not_routed`, never imports `execution`, and `paper_orders`/`execution_fills` stay untouched
   (pinned by tests). Proposals still have to pass `risk.py` like any other intent; there is no cloud-to-ticket path.
5. **Schedule grid fixed.** `backend/app/cloud_schedule.py` computes 85 runs (13 regular, 7 on the 27 Nov early close,
   none on weekends or 26 Nov Thanksgiving). Each holiday-separated segment uses **two cron lines** — `1,31 10-15` and
   `1 16` (or `1,31 10-12` and `1 13`) — because a single `1,31 10-16` line would also fire at 16:31/13:31 where no bar
   closes. `max_concurrent_runs=1`, `max_attempts=1`, stop windows end one minute after the last intended run.
   `tests/test_cloud_schedule.py` simulates every cron minute inside each window and asserts the fires equal the grid
   exactly. No schedule was created; the plan is surfaced by `GET /api/agents` as `prepared_disabled`.
6. **Tests and checks.** `python -m pytest tests -q` → **166 passed**; `npx tsc -b` clean; Agent Operations verified in
   the browser (prepared/disabled state, 85 runs, 17.51 credits/run, paused automation). No orders, no account calls.
7. **Approved one-off run.** The user authorized the 2026-11-17 23:06 SGT validation run (~17.51-credit profile) and the
   push of `84f46cb`. A one-shot local automation `e2afa339-d397-4a3f-8d0c-64bc0ba6f58e` (delete-after-run) creates one
   MIA session on fresh bars, pulls its `agent.message`, ingests it twice (record + duplicate check) and writes
   `data/tonight-cloud-2026-11-17.json`. No orders, no account calls, no new recurring tasks.

## Session 16 — Future-bar guard, cloud band verification, supervised broker round trip

1. **Future placeholder bars ignored.** `strategy_noise_band.latest_snapshot(..., as_of=)` now drops any bar later than
   `as_of + 60 s`. During RTH the CLS vendor returns the *next* bar with a placeholder close, so the 10:00 ET evaluation
   used to read a 10:30 bar; `signal_runner` and the `/api/...` endpoints pass `datetime.now(America/New_York)`. Tests
   pin that a placeholder bar is invisible and that "now" placed on the 10:00 bar still evaluates it.
2. **Cloud proposals verified against local Strategy A.** `market_intelligence._local_band()` rebuilds bands for the exact
   bar timestamp from the local 30m cache and `_verify_against_strategy()` rejects the proposal on
   `local_bar_unavailable` (fail-closed), `strategy_disagrees`, `price_mismatch` (0.5 %) or `band_mismatch`
   (bands 0.5 %, sigma 30 %). Accepted proposals store a `verification` block with the local close, bands, VWAP and
   sigma, so a cloud agent can describe bands but cannot invent them or disagree with the rule. Six new ingest tests;
   `docs/cloud-schedule.md` documents the tolerance table. Commit `df9055f`.
3. **Supervised broker-connectivity round trip (paper account 5829922).** Explicitly approved as two separate orders,
   each submitted once after a broker-state re-check. BUY `3326747` — 1 SPY market intraday, filled 1 @ 738.79,
   15:00:53→15:00:57 UTC, text `smoke-buy-1`. SELL `3326755` — 1 SPY market intraday (exactly the confirmed filled
   quantity), filled 1 @ 737.954, 15:02:44→15:02:51 UTC, text `close-long-3326747`. History re-queried at 15:05 UTC:
   exactly two orders, both status 4, zero open orders. Final `total_asset` 99,997.174, `mv` 0, `max_power_long`
   199,994.348, SPY position qty 0 with `today_turnover` −0.836. Derived P&L: gross −0.836, fees 1.99
   (0.99 buy + 1.00 sell, derived from the cash ledger because the sim API returns no fee or realized-profit fields),
   net **−2.826**. Recorded in `data/smoke-2026-11-17.json`.
4. **Labelled honestly.** This was a *broker-connectivity* test, not an end-to-end execution-engine test: delivery is
   disabled by policy, so the engine evaluated the intent (33 checks, ALLOW) but created no ticket;
   `paper_orders`/`execution_fills` stayed 0 and the supervised fills have no engine ledger row. Strategy A was flat at
   the 10:00 bar (SPY 739.33 inside 735.26–743.18); the round trip was not a strategy entry and is not counted as
   competition performance.
5. **Guard incident.** The first SELL call was refused by the Qoder Auto-mode guard as a duplicate of the BUY. The broker
   was queried first (only `3326747` existed), the user re-authorized, and one resubmission with a distinct text
   succeeded. No retry was ever issued blind, and a later attempt to POST position state was refused as an
   Auto-mode bypass route and abandoned instead of worked around.
6. **Dashboard check (browser).** Execution Desk: delivery DISABLED, automation DISABLED, trading gate OFF, open orders 0,
   all account/permission checks OK with `total_asset=99997.174`, ledger flat. Trade Journal: 0 paper orders, 0 fills,
   decision trail intact. Overview gap found: "PAPER EQUITY" reads the CLI-verify snapshot, which was never captured, so
   it shows "no account snapshot yet" although the agent-reported state is live — flagged, not patched.
7. **Reconciliation path (recommended, not enabled).** Read-only: the agent keeps posting broker cash/positions/orders to
   `POST /api/execution/agent-state`; an operator sets `CONTROL_TOKEN` and calls `POST /api/execution/reconcile`, which
   compares the broker book with the engine ledger, records a `reconciliation_runs` row and never submits or auto-heals.
   It currently answers 503 because `CONTROL_TOKEN` is unset (top bar reads "CONTROL LOCKED"). Displaying actual broker
   orders/fills in the journal needs a separate read-only broker-import into an observed-orders table; delivery stays off.
8. **Restrictions unchanged.** `config/trading.json` still `dry_run`, `allow_order_submission=false`,
   `require_human_approval=true`, `automation_enabled=false`; no custom Qoder agent exists locally; no real-money,
   crypto, futures or margin tool was called; the Paper Execution Agent's cloud definition was not modified. Total
   orders submitted: two, one per explicit approval.
9. **Checks.** `python -m pytest tests -q` → **174 passed**; `npx tsc -b` clean.

## Session 17 — One-off MIA validation: live cloud run → ingest → dedupe proof (2026-11-17)

1. **One session, read-only.** `create_session` on agent `agent_00vobltbb75s0ery4rsm` v3, `env_00vobm0gl883md6x7prg`,
   vault `vault_00voc9wsk8uf5ol42nt9` → `sess_00vs2okdz4pa8i387g8p`, title "MIA 2026-11-17 10:05 ET live validation".
   The brief asked for 30m bars, session VWAP, 14-session time-of-day sigma, band rules, three news searches and one
   trailing JSON block. No schedule, deployment or automation was created.
2. **Result.** Newest completed bar 2026-11-17 10:00 ET (bar_ts 1794927600), ~7 min old, fresh. SPY 739.33 inside
   735.263–743.183 (σ 0.4369 %, VWAP 738.8530); QQQ 662.47 inside 656.774–667.632 (σ 0.7519 %, VWAP 661.8233);
   IWM 272.49 inside 270.793–274.021 (σ 0.3960 %, VWAP 272.3633). Zero proposals, three `inside_band` rejections,
   status `completed`, 1.5 credits. Bands agree with the local Strategy A run `signal_A_1794927600` for the same bar.
3. **Timestamp anchor.** The event API returned `processed_at` 2026-11-17T15:07:17.635201Z and no `created_at`; that
   platform time was used unchanged as `session_finished_at`. Agent `run_ts` 15:07:12Z → drift −5 s, below the 120 s
   threshold, so no timestamp note.
4. **Ingest and dedupe.** Same body posted twice: `ingested` then `duplicate`, both `run_id=cloud_mi_1794928037`,
   `source=qca-pull`. The endpoint's `rejected` counter read 0 because it only counts payload `stale` entries; the agent's
   three `inside_band` rejections stay in the request payload and the stored summary. Evidence:
   `data/tonight-cloud-2026-11-17.json`. Scope: one session, no orders, no account query, no schedules or deployments.

## Session 18 — Read-only broker order import and reconciliation (2026-11-17)

1. **Purpose.** Close the dashboard integration gap left by the supervised round trip: the competition paper account has
   two broker-confirmed trades (BUY 3326747, SELL 3326755) that the automated engine never routed, and Overview still read
   "no account snapshot yet". Scope is read-only observation; no order-submission path was added.
2. **Transport.** The backend calls the local moomoo CLI rather than the MCP, because the sync runs server-side. The
   structural guard in `backend/app/moomoo.py` now allowlists exact `sim` read prefixes only — `sim account funds`,
   `sim account list`, `sim order history`, `sim order list`, `sim position` — and rejects every other `sim` subcommand
   (buy/sell/place/modify/cancel). Tests cover both directions.
3. **Observation tables.** `broker_orders` (PK account + broker order id), `broker_fills` (one aggregate row per order),
   `broker_accounts` (equity/positions snapshot), `broker_reconciliations` and `broker_sync_runs` are new and deliberately
   separate from `paper_orders` / `execution_fills` / `execution_positions`, which the import only ever reads.
4. **Idempotency.** Orders and fills upsert on the natural key `(account_id, broker_order_id)`; account snapshots insert
   only when funds or positions differ from the last row; reconciliation decisions log only when status, routing and the
   stable detail (ignoring the pull timestamp) change. Live proof: two consecutive POSTs returned `orders.new 2 → 0`,
   `fills.new 2 → 0`, `snapshot recorded → unchanged`, still one equity point and one resolution decision.
5. **Imported trades.** 3326747 SPY BUY 1 @ 738.79 (10:00:53 ET, remark `smoke-buy-1`) and 3326755 SPY SELL
   1 @ 737.954 (10:02:44 ET, remark `close-long-3326747`), both filled market orders created 2026-11-17 15:00:53Z / 15:02:44Z. The
   simulation API reports cumulative fill quantity and no commission, so fees are stored as NULL with `fee_source =
   not_reported` — no estimate is invented.
6. **Reconciliation.** Broker positions (flat), engine ledger (flat), broker orders vs `paper_orders.broker_order_id`
   (2 `supervised_unrouted`), and cash vs the agent-reported `execution.cash` ($99,997.174, drift $0.00). Status `match`,
   routing `supervised_unrouted`. A failed order-history pull reports routing `unavailable` instead of claiming engine
   orders are missing, and mismatches are reported, never auto-healed.
7. **Dashboard.** Overview PAPER EQUITY now reads the broker snapshot: **$99,997.17**, source `moomoo-broker-sync`,
   "broker-verified, read-only"; cumulative P&L −$2.83. Trade Journal has a "Broker trades" tab showing both orders marked
   supervised/manual with the no-fee note. Execution Desk has a read-only "Broker reconciliation" card (status, last
   sync, source, 2 observed · 2 not engine-routed, cash drift, Sync/Recompare); the operator control card is retitled
   "Engine reconciliation (operator)".
8. **Permissions.** `/api/broker` is read-only and unauthenticated like other read endpoints; `/api/broker/sync` and
   `/api/broker/reconcile` are loopback-only, matching the existing cloud-ingest pattern. No operator token is required
   for broker observation. CONTROL_TOKEN remains unset and is still required only for engine submit/reconcile/flatten/
   heartbeat, so the top bar still shows CONTROL LOCKED.
9. **Safety unchanged.** `execution.mode=dry_run`, `allow_order_submission=false`, `automation_enabled=false`,
   `delivery_enabled=false`; no order was placed, modified, cancelled or transferred in this session.
10. **Checks.** `python -m pytest tests -q` → **183 passed** (9 new in `backend/tests/test_broker_sync.py`); `npx tsc -b`
    clean; browser verification of Overview, Trade Journal → Broker trades and Execution Desk, including a live
    "Recompare" click.

## Session 19 — VPS deployment assets pushed for review (2026-11-18)

1. **Branch, not main.** The deployment files were committed on `deploy-assets` and pushed to `origin`; `main` was not
   pushed. Nothing was executed against the VPS and no server was accessed.
2. **Deployment decision.** The VPS will run natively (Ubuntu 24.04, systemd, Python 3.12 venv, existing Caddy 2.6.2).
   The Docker Compose material is committed unchanged as reference for the reviewer; no file was rewritten for Docker
   and no new Docker file was added.
3. **What is in `deploy/`.** Compose stack, backend and web Dockerfiles, Caddyfile, `.env.example`, six systemd unit
   families in ten files (stack, signals, backup, opscheck, auth, failure alert), four scripts (backup, restore, alert,
   opscheck) and a README with a per-file inventory and assumptions: ports, paths, users, env vars, hostnames and
   Docker dependency.
4. **Open facts recorded in the README.** Token path `%USERPROFILE%\.moomoo\token.json` observed on Windows, with
   `os.UserHomeDir`, `.moomoo` and `token.json` strings in the 0.5.0 binary (the Linux/macOS `$HOME` path is inferred and
   marked not verified); token lifetime 7200 s with a refresh at 22:21:29 SGT evidenced by the expiry change and the
   token file mtime (the triggering command is unverified); current login is quote-only (`quote:read`, `quote:write`,
   `trade=false`); one observed run consumed the 10:00 ET bar at 10:00:27 ET (`bar_age_seconds=27`), with first-bar
   volume still partially populated and other slots unverified.
5. **Lock relocation.** `signal_runner.LOCK_PATH` now derives from `settings.db_path.parent`, so the deployed code
   directory can be read-only. A new subprocess test sets `TRADING_DB_PATH` and asserts the lock sits next to the DB.
6. **No configuration changes.** `allow_order_submission`, `automation_enabled`, `mode`, `MOOMOO_ALLOW_ORDERS`,
   `EXECUTION_AUTOMATION` and `EXECUTION_AGENT_TOKEN` are unchanged; `backend/app/risk.py` is untouched; no order
   routing was added; no cloud schedule or paid resource was created.
7. **Checks.** `python -m pytest tests -q` → **184 passed**; `npx tsc -b` clean (exit 0). `docker compose config`
   validated earlier with a throwaway env (since deleted); images were not built locally.
8. **Review follow-up on the same branch.** `moomoo._guard` no longer returns on an allowlisted `sim` read prefix: it
   scans the remaining argv tokens, so `sim order list place` and `sim position buy` are refused (tests added). The
   Caddyfile, compose comment and README now state that a proxied backend must run uvicorn with `--proxy-headers
   --forwarded-allow-ips 127.0.0.1`; otherwise every proxied request appears as loopback and `_require_loopback` on the
   ingest and broker endpoints is bypassed. No trading flag or config value changed.


## Session 20 — Live signal, freshness and equity-reason fixes (2026-11-18)

1. **`is_last_bar` now follows the session calendar.** `strategy_noise_band.build_features` marked the newest bar of
   whatever data it had as final, so every intraday run on 2026-11-17 forced a flat `implied_signal` (SPY 731.01 below a
   733.034 lower band was reported `flat` at 12:01 ET). The final bar is now the one labelled at
   `market_calendar.session_for(day).rth_close` (16:00, or 13:00 on early closes); the count-based columns were removed.
   Complete sessions keep the same final bar as before, so backtest results are unchanged.
2. **Tests for the calendar rule.** An in-progress session truncated at 12:00 yields `is_last_bar=false` and
   `implied_signal=long` when the close is above the band; 16:00 and the 2026-11-27 13:00 bar are final; complete
   sessions match the old count-based labelling exactly; and features for a 12:00 bar are identical with or without
   later bars. Test fixtures now use the production slot-end labels (10:00 … 16:00) instead of 09:30 … 15:30.
3. **Daily bars cannot leak into Strategy A.** Today's imported 1d bar is stamped at the 16:00 close, a future timestamp
   during RTH. A test feeds a poisoned 999.0 daily bar next to a mid-session 30m series and proves the strategy metrics,
   trade count and buy-and-hold benchmark are unchanged, and that the daily-bar window excludes the future-stamped bar.
4. **Health freshness per timeframe.** `/api/health` now returns `latest_bars` per timeframe with `latest` and
   `latest_closed` (bars stamped after now excluded) plus `latest_closed_30m`. `deploy/scripts/opscheck.py` uses
   `latest_closed_30m`, so a stalled 30m feed fails the market-data check even while the future-stamped daily bar keeps
   the generic `latest_bar` current.
5. **Overview equity reason.** When no broker snapshot exists, `/api/overview.account` now carries a `reason` derived from
   the last `broker_sync_runs` row (no sync yet, funds error, snapshot skipped, or no funds returned); the dashboard shows
   that text under PAPER EQUITY. No equity, P&L or drawdown is estimated.
6. **Safety unchanged.** `backend/app/risk.py`, order routing, `config/trading.json` and every execution flag are
   untouched; no order was placed, modified, cancelled or transferred; no VPS or paid resource was accessed.
7. **Checks.** `python -m pytest tests -q` → **194 passed** (10 new); `npx tsc -b` clean (exit 0). Browser check of
   Overview against a local server running this branch rendered PAPER EQUITY and the broker-verified hint; the
   no-snapshot reason path is covered by unit tests but could not be exercised in the browser without altering the
   account data.

## Session 21 — Native VPS deployment (2026-11-17 UTC)

Deployed `main` @ `74089db` (PR #1 merged) to the OVH VPS natively: systemd + Python 3.12 venv behind the existing
Caddy 2.6.2. No Docker. The co-hosted DCTA Caddy site and other services were not restarted (Caddy graceful reload, same PID).

1. **Layout.** Code `/opt/trading-desk/app` (read-only to the service), venv `/opt/trading-desk/venv`
   (`requirements.lock` frozen), Node v24 + `@moomoo/moomoo-cli` 0.5.0 pinned to `3384606` in `/opt/trading-desk/runtime`,
   state `/var/lib/trading-desk` (SQLite WAL + `$HOME/.moomoo`), backups `/var/backups/trading-desk`, secrets
   `/etc/trading-desk/desk.env` (root:trading-desk 0640). Service user `trading-desk` (system, nologin).
2. **Units.** `trading-desk-api` (uvicorn 1 worker on 127.0.0.1:8000, `--proxy-headers --forwarded-allow-ips 127.0.0.1`,
   MemoryMax 650M, sandboxed); `-signal` + timer (10:01..16:01 ET, `ExecCondition` gate on `market_calendar`: holidays,
   13:00 early closes, unknown years skipped); `-auth` + timer (read-only `auth status` every 20 min, 24/7); `-backup` +
   timer (12:45 ET weekdays, 20:30 ET daily; backup API + integrity_check + gzip + sha256, keep 30); `-opscheck` + timer
   (Qoder's `opscheck.py`); `-alert@` (OnFailure; webhook only if configured). Every unit runs `assert-safe-flags` first and
   refuses to start unless orders/automation are off, `EXECUTION_AGENT_TOKEN` is empty and the account is 5829922.
3. **Checks run.** `pytest` 184 passed; `tsc -b` + Vite build clean; `systemd-analyze verify` clean. Via HTTPS
   (`desk.15-235-140-46.sslip.io`, Let's Encrypt): no-auth `/` and `/api/*` → 401, `/healthz` → 200, authed UI → 200;
   web POSTs to `/api/broker/sync`, `/api/broker/reconcile`, `/api/agents/intelligence/ingest` → 403 (also with a spoofed
   `X-Forwarded-For: 127.0.0.1`); `/api/execution/submit` without control token → 401. Browser screenshot: Overview renders,
   no console errors, empty states honest (no equity snapshot, no bars, MOOMOO OFFLINE, ORDERS DISABLED, CONTROL LOCKED).
4. **Not yet enabled.** Signal, auth and opscheck timers stay off until the VPS moomoo OAuth login (quote scope only) and a
   token refresh are observed on Linux. The VPS database starts empty; bars must be imported after login. Only the backup
   timer is enabled.
5. **PR #2 deployed (`552545a`).** Server `pytest` 194 passed, frontend rebuilt, API restarted. Live run
   `signal_A_1794936600` (12:30 ET bar): `is_last_bar=false`, SPY/QQQ/IWM inside their bands → flat. Read-only re-check of the
   12:00 ET bar with the fixed code: all three `below_band` → `short`. The earlier run `signal_A_1794934800` (12:00 ET bar,
   recorded `flat` by the pre-fix code) is left as recorded; it is a known-bad pre-fix record, not a strategy outcome.
6. **Read-only broker sync on a server timer.** A loopback `POST /api/broker/sync` works with the quote-only login
   (account 5829922, `read_only=true`, 2 historical orders seen, no errors). `trading-desk-broker-sync.timer` runs it at
   :20/:50 from 09:20 to 16:50 ET plus 20:15 ET on weekdays. Web users still get 403 on the endpoint.
7. **Signal timer gated on an observed refresh.** A one-shot watcher triggers `auth status` after the first token expiry
   (18:56:16 UTC) and enables `trading-desk-signal.timer` only if `expires_at` moved forward and `token.json` was rewritten;
   otherwise it leaves the timer off and logs a critical event. The deployed units and scripts are committed in `deploy/native/`.

## Session 22 — MCP ticket execution path, implemented and disabled (2026-11-18 SGT)

Owner direction recorded in DECISIONS.md: fully automatic Strategy A paper trading, 10% per symbol / 30% gross,
shorts allowed, behind a supervised end-to-end test and a separate go-live approval. The workshop OAuth rule is
unchanged: an earlier suggestion to grant the VPS CLI trade scope was withdrawn, so orders go only through the Qoder
MCP `sim_trade_*` tools. Branch `auto-execution`; all permissions remain off. Design: `docs/auto-execution.md`.

1. **Ticket lifecycle.** With the ticket adapter, an approved order is stored, not sent: `awaiting_approval` (human
   approval on) or `approved_pending_dispatch`, with a 10-minute TTL. `claim_tickets` re-evaluates each ticket and
   moves it to `dispatching` with a conditional UPDATE and a 4-minute lease (exits first). A lapsed lease becomes
   `unknown`, still counted as exposure and never re-sent. Reconciliation resolves it from agent-reported order
   history by ticket id, or marks it `not_submitted` only when that history provably covers the claim. Reports are
   accepted only for claimed tickets.
2. **Exposure incl. pending.** Symbol and gross budgets use the worst case over broker positions plus every unfilled
   open ticket; one open ticket per symbol; exposure-reducing orders are exempt. Starter budgets live in
   `config/trading.json → execution.limits` (tighten-only). Proposal sizing = start-of-day equity × budget × N × 0.95,
   so entries fit the cap. Before this, an equal 1/3 split would have been refused by a 10% budget every time.
3. **Close handling.** The flatten window is `rth_close − 20 min` from the session calendar (15:40, or 12:40 on early
   closes; an earlier draft's "13:55" was wrong and is not used). Entries are refused inside it, queued entries are
   withdrawn, and exits get one key per 5-minute slot. `risk.py eod_window` now also blocks short entries (it only
   blocked buys). The new `app.flatten_watch` timer queues exits independently of the signal timer and alerts from
   10 minutes before the close while positions remain or state is stale.
4. **Agent endpoints.** `POST /api/execution/cycle`, `POST /api/execution/tickets/claim`, `GET /api/execution/tickets`
   (agent token); `POST /api/execution/tickets/{id}/approve` (control token); `agent-state` accepts `orders` +
   `orders_since`. Stale agent state (more than 180 s old) returns 409 and creates or releases nothing.
5. **Start guard.** `deploy/native/bin/assert-safe-flags` is unchanged in safe mode. Go-live mode requires a root-owned,
   non-writable `/etc/trading-desk/go-live.approved`, `mode=paper`, adapter `mcp_ticket`, account 5829922, budgets of
   at most 10%/30% and a ≥32-character agent token. `live` mode is always refused. Exercised against 8 configurations
   (3 pass/refuse cases in safe mode, 5 in go-live).
6. **Rollback.** `desk-halt` engages the kill switch: entries are refused and withdrawn at claim, exits and the flatten
   keep working. Delivery is disabled only once flat (docs/auto-execution.md).
7. **Tests.** `tests/test_auto_execution.py`, 27 tests: calendar window incl. early close and holiday, short EOD block,
   10%/30% with pending tickets, tighten-only config, exit exemption, sizing from start-of-day equity, supervised
   approval, 4-thread concurrent claim (each ticket claimed once), duplicate submit, stale state (409), agent
   unavailable (TTL expiry), agent crash (lease → unknown, still exposure), history-proved `not_submitted`, matched
   unknown fill booked once, partial fill remainder, rejected exit retried on the next slot, in-flight deferral,
   stale-state flatten, missing short capacity, kill-switch rollback, report on an unclaimed ticket, flatten watchdog
   (idle / queue then escalate / stale on an early close). Four existing tests adapted: three to the new lifecycle
   (approve + claim before a report; flatten keys gain a slot suffix) and the concurrent-budget test now sizes from
   the configured budget (60% of it per order: one fits, two breach). No assertion was relaxed. 221 passed;
   `tsc -b` clean.
8. **Not done here (Qoder):** confirming Qoder Cloud can reach the authenticated VPS API, building the Paper Execution
   Agent, measuring credits per run, and the owner's budget approval for a schedule.
9. **Credential rotation (2026-11-18 SGT).** Qoder's session API echoes vault environment variables in cleartext,
   so the dashboard password was treated as exposed. It was rotated, and Qoder got its own `qoder-agent` login that
   Caddy accepts **only** on `/api/execution/{agent-state,cycle,report,tickets,tickets/claim}`; FastAPI still demands
   `X-Agent-Token` there. Verified: old password 401; owner 200; agent 401 on `/`, `/api/health` and the kill switch;
   agent reaches FastAPI on `/api/execution/report` (503 while no agent token is set); DCTA 200, Caddy PID unchanged.
   Qoder Cloud probe before rotation: `/healthz` 200, authenticated `/api/execution/tickets` 404 (route not deployed).

## Session 23 — Paper Execution Agent, dry-run only (2026-11-18)

Scope: the Qoder side of PR #5. No server change, no order, no schedule. Branch `qoder-execution-agent` off
`auto-execution`. Design and measurements: `docs/execution-agent.md`.

1. **Agent.** `agent_00vrpgifuhi4gd5os2ff` taken from v1 to v4. v4 adds the one-run protocol as its system prompt and
   extends the moomoo toolset deny list to `trading_order_*`, `trading_margin_ratio` and the crypto order tools, next
   to the existing `sim_trade_*` denies. The deny list must sit in the `mcp_toolset`; placing tool names under
   `agent_toolset` is rejected by the provider with HTTP 400 and no detail.
2. **Dry-run switch.** `EXECUTION_DRY_RUN` unset, empty, `1` or anything but exactly `0`/`false`/`off` keeps the run in
   dry-run. Dry-run never calls an order tool and never claims a ticket, because a claim moves it to `dispatching` and a
   lapsed lease is `unknown` exposure. It reads `GET /api/execution/tickets` and records `would_place` instead. Every
   run ends with `dry_run` and `orders_placed: 0` in its JSON output.
3. **Reachability (PR #5 point 5).** Local probes, no credentials: `/healthz` `200` in 32 ms; `/api/execution/tickets`
   `401` in 34 ms with the Caddy Basic challenge; `/api/health` `401` in 29 ms. Cloud probe once the owner added the vault
   pair (session `sess_00vsltmnkp0qp0jt9w0h`, 2026-11-17 18:40 UTC, agent v4 dry-run, one run, 0.18 credits):
   `/healthz` no auth `200` in 57 ms; `/healthz` with basic auth `200` in 52 ms; `/api/execution/tickets` with basic
   auth plus `X-Agent-Token: test` `404` in 58 ms with body `{"detail":"Not Found"}`; all three curl exit 0, empty
   stderr. The `404` carries FastAPI's JSON error shape, so the authenticated call passed Caddy and reached FastAPI —
   pass-through is proven. It is not the expected `503`: the deployed branch (`origin/main`) registers `agent-state`
   and `report` only; `/api/execution/tickets` exists only on `auto-execution`. The `503` in PR #5 point 5 needs that
   branch deployed with `EXECUTION_AGENT_TOKEN` unset.
4. **Credits.** Three manual dry runs, agent v4, fast model, vault attached, `EXECUTION_DRY_RUN=1`: 0.62 credits
   (credential check only, early exit, 3.1 s), 11.64 and 10.27 (presence check plus six MCP reads, 22.3 s and 18.6 s).
   Mean 7.51; full-scope mean 10.96. MCP reads worked from the cloud and returned the competition account flat at
   equity $99,997.174 with short capacity SPY 227, QQQ 253, IWM 616. The runs skipped the desk POSTs, so 10.96 is a
   floor.
5. **Projection.** Remaining competition trading days from 2026-11-18: 18, 19, 20, 23, 24, 25 and 27 November (13:00 ET
   early close; 26 November Thanksgiving, 28 November a Saturday) — 7 days. At 15 runs/day and 10.96 credits/run that is
   about 164 credits/day, 1,151 for the window (range 1,078–1,222). This is roughly ten times a Market Intelligence run
   (1.11) because of the long system prompt and six MCP results in context. No schedule was created; a paid schedule
   needs the owner's written approval.
6. **Remaining blockers.** (a) `auto-execution` must be deployed before the `503` is observable; nothing else about the
   reachability path is now missing. (b) Egress was expected to fail on the environment's empty `allowed_hosts`; it does
   not, and the environment API has no networking field anyway. (c) Credential handling: the console's Add dialog offers
   only Static Bearer and MCP OAuth, so credentials are created through
   `POST /api/v1/cloud/vaults/{vault_id}/credentials` with an `environment_variable` auth object. Creating a session
   returns the injected pair in cleartext in the session record's `environment_variables`, so the vault now holds a
   dedicated `qoder-agent` user that Caddy admits only on `/api/execution/*`, and the operator password was rotated; scope
   is the mitigation for the session-record exposure, not secrecy. A post-rotation probe (session
   `sess_00vsmx89rg2kgwue5kq4`, 0.17 credits) confirmed `qoder-agent`: `/healthz` `200` in 70 ms, `/api/execution/tickets`
   `404` in 62 ms (auth passed), `/api/health` and `/` `401` (scoped out).
7. **No code touched.** Docs only; the 221 backend tests and `tsc -b` from Session 22 are unchanged. No order tool was
   called in any run, and account `5825020` was not read.

## Session 24 — Go-live, first live agent cycle, permission vocabulary fix (2026-11-18 SGT)

1. **Go-live** (PR #8, owner approval verbatim in DECISIONS.md): `mode=paper`, delivery on, `require_human_approval=false`,
   budgets 10%/30%. VPS: agent token in `desk.env`, root-owned approval file, guard reports "GO-LIVE flags verified".
   moomoo token refresh verified on Linux at 13:56 ET (expiry +2 h, `token.json` rewritten); the signal timer was enabled.
2. **First live Qoder cycle** (14:05 ET): agent-state 200 (after 3 × 422 schema rejections), cycle 200, claim 200,
   reconciliation `match`, 0 tickets. It reported account 5829922, cash 99,997.174, short capacity SPY 228 / QQQ 254 /
   IWM 618, and the two supervised SPY orders.
3. **Blocker found and fixed:** the agent reported the broker's real `permissions: "US_STOCK"`, but preflight only
   accepted the mock literal `"trade"`. Preflight failed, so `proposals()` returned `unavailable` and no Strategy A ticket
   could ever be created. Preflight now accepts the market authorization for the configured market only (US_STOCK for
   market 100; HK_STOCK, quote-only or empty still fail); 9 tests.
4. **Test isolation:** after PR #8 the suite read the live `trading.json` and 10 fail-closed tests failed (the merge was
   not re-tested; the running code was unaffected). Tests now pin `tests/fixtures/trading.safe.json` through
   `TRADING_CONFIG_PATH` and drop deployment flags from the environment. 230 passed.
5. **Placeholder-bar bug in the execution path; kill switch engaged at 14:08 ET.** Once preflight passed,
   `proposals()` returned `enter_short` for SPY and QQQ from the 14:30 ET slot. At 14:08 that was moomoo's in-progress
   placeholder (volume 79,587 vs about 1.5 M for a full bar; bar age −1,291 s). `latest_quote()` had the same flaw, so
   data age went negative and still read as fresh. The kill switch was engaged before any agent cycle could create a
   ticket (no ticket existed). Fix: `completed_bars()` drops bars whose close time has not passed (60 s tolerance, as in
   `latest_snapshot`); proposals, `latest_quote` and claim-time re-evaluation all use it with the cycle's clock. A
   regression test feeds a below-band placeholder and asserts the proposal comes from the last completed bar; it fails
   on the previous code. 231 passed.

## Session 25 — First automated Strategy A round trip (2026-11-17 ET)

Recorded from the VPS database and API log. Paper account 5829922; nothing was entered by hand.

1. **Qoder schedule live.** Four Qoder Cloud deployments (`dep_00vsoskb46hvkwcqj5kz`, `dep_00vsp45l6jchsxk0e6zq`,
   `dep_00vsp4e5zzcao7kcv0il`, `dep_00vsp4moqiakg7gco669`), dry-run off; first fire 14:33 ET.
2. **14:18 manual run:** SPY/QQQ short tickets from the 14:00 bar were **blocked by `risk.py data_freshness`** (bar 1,138 s
   old, limit 900 s). This is correct fail-closed behaviour; the limit was not changed.
3. **14:33 scheduled run:** agent-state 422 and no retry, so the cycle answered 409 (stale state) and nothing traded.
   Rejections are now logged by field and message (PR #12). The 15:03 run posted state without error.
4. **15:03 run, 15:00 bar:** all three below the lower band. Tickets → claim → MCP `sim_trade` → report, no human step:
   SPY short 12 @ 729.077 (3327616), IWM short 34 @ 268.56 (3327618), QQQ short 14 (3327617; reported `submitted`, then
   resolved to filled @ 651.648 by reconciliation from the 15:33 order history, booked once). Gross ≈ 27% of equity.
5. **Flatten:** the 15:40 window opened; at the 15:42 run the cycle created `eod-2026-11-17-{SPY,QQQ,IWM}-s0`, the agent
   claimed all three, and they filled: SPY @ 730.995, QQQ @ 654.56, IWM @ 269.21. **Ledger flat at 15:43 ET.**
6. **Result:** gross −85.88 (SPY −23.02, QQQ −40.77, IWM −22.10), plus about 6 in commissions (to be confirmed from the
   broker cash ledger); about −0.09% of equity. Competition performance; not a backtest.
7. **Open items:** live agent runs cost about 30 credits (Qoder report) against the approved ~165 credits/day budget, a
   cadence decision for the owner; cron day-of-month/day-of-week semantics may fire on weekends and 11-26, and nothing
   stops the deployments after 2026-11-27; agent-state 422s need Qoder to fix the payload or retry once.
8. **Near miss at 15:45 ET, fixed.** After the covers filled (about 15:43), the flatten watchdog at 15:45 used the
   agent's 15:42:41 snapshot. It was 139 s old (inside the 180 s limit) but taken before the fills, so it still showed
   the shorts. The watchdog queued `eod-…-s1` buy tickets for all three. Executed, they would have left the account long
   overnight. They were stopped only by `risk.py data_freshness` (bar 903 s old against a 900 s limit), which was not a
   designed safeguard. Fix: a broker snapshot older than the latest agent-reported fill counts as stale
   (`execution.last_fill_report_at`), so flatten, cycle and evaluation wait for the agent's next post. The regression
   test fails on the previous code. 232 passed.
9. **False "cannot confirm flat" after the close, fixed.** No agent run follows 15:52, so from 16:00 the watchdog's
   snapshot was older than 180 s and it escalated although the account was flat. An old snapshot now confirms flat
   when it showed no positions, no ticket is open and no fill was reported after it. It still escalates when the
   snapshot shows positions, a ticket is open, or a fill came later (the stale-state test now has a later fill). 234 passed.

## Session 26 — Strategy A trend-day filter (2026-11-18 SGT, branch `strategy-a-trend-filter`, not deployed)

Why: day 1 lost $91.85 on three correlated late shorts on a non-trending afternoon. Owner asked for a review.

1. **Screening (read-only, scratch script, VPS bar cache, 2025-11-19 → 2026-11-17).** Seven variants on the engine's
   own `build_features`/`decide_bar`/cost model (trade counts reproduced the engine exactly). "No entries after
   15:00/14:30" did not help (Sharpe 1.01 → 0.97/0.88) and was dropped. A trend-day filter (prior-session ADX(14) > 20)
   was best and consistent in both halves. Exiting ~15:30 (as live does) beat the 16:00 backtest exit.
2. **Implementation.** `prior_session_adx` (Wilder, daily H/L/C from the same complete sessions as the bands, shifted
   one session, NaN for the first 28 sessions) → `adx_prev` feature. `entries_allowed()` fails closed on unknown ADX.
   `decide_bar(..., allow_entries=)` drops entries and same-bar reversals, never exits; the backtest and the live
   proposal path both call it (parity kept). `live_params()` reads `strategy_a` from config; proposals report
   `trend_filter` per symbol and say in `reason` when it blocked entries; snapshots expose `adx_prev`/`entries_allowed`.
3. **Real-engine confirmation** (equal-weight portfolio): Sharpe 0.64 → 1.19, max DD −3.44% → −1.51%, halves
   0.31 → 1.13 and 0.88 → 1.25. Per symbol: SPY −0.19 → −0.02, QQQ 1.36 → 1.32, IWM 0.23 → 0.87 (IWM max DD −10.9% → −4.5%).
   On 2026-11-17 the filter would have allowed only QQQ (ADX 28.3; SPY 13.5, IWM 19.0): about −$43 instead of −$92.
4. **Tests** `tests/test_trend_filter.py` (7): warm-up fails closed, trend vs random-walk separation, **no lookahead**
   (rewriting today's bars or dropping later sessions leaves today's gate unchanged), threshold edges, entries/reversals
   dropped but exits kept, backtest enters only on gated days and is unchanged with the filter off, proposals block
   entries yet still propose the close exit, config wiring. 241 passed. `npx tsc -b` not run: TypeScript is not
   installed on the VPS checkout; no frontend file changed.
5. **Found, not fixed:** Strategy C (`enhanced_momentum.add_regime_features`) raises `KeyError: 'bar_index'` since
   acb1cd6 removed that column from `build_features`; its tests do not exercise the real feature path.
6. **Size raised to 100% gross (owner: "100% total (Recommended)").** `execution.limits` 0.34/1.00 (code caps 0.38/1.00
   unchanged); go-live guard ceilings 0.34/1.00 (dry-run: new guard accepts the new config, old guard refuses it, so
   both deploy together); `_proposal_capital` now uses min(symbol budget × N, gross) so a wider universe can never
   size past 100%. New test for the clip. 242 passed.

## Session 27 — 10-year strategy research; Strategy A becomes QQQ-only (2026-11-18 SGT)

Read-only research DB (scratch, never the live DB) from the quote-only CLI: daily bars 2005-2026 for 30 symbols,
30m bars 2016-2026 for 12. Pre-registered textbook rules; train < 2022, test >= 2022; 2 bp/side stress cost.

- **Strategy A over 10 years:** loses on IWM, DIA, TLT, GLD, XLE, AAPL, MSFT at any cost; SPY marginal; **QQQ works**
  (Sharpe 1.10 / 1.60 at the paper fee model, -0.77 / 0.89 at 2 bp). A is highly cost-sensitive (~1 round trip/day).
  Live entry cost measured on 2026-11-17 vs signal-bar close: SPY -2.0 bp, QQQ +8.3 bp, IWM +0.4 bp (n=3).
- **Daily (hold overnight):** RSI2 dip-buying test Sharpe 1.18 (train 0.45); SMA200 trend 0.78; TSMOM long-only
  0.79; SPY buy & hold 0.68 (DD -24.5%). Risk parity collapsed in 2022 (0.40), so the pre-registered combination rule
  (which picked it) scored 0.63. Pairs trading, earnings drift (EPS surprise, 80 events), "big news day" follow/fade,
  overnight-only: no edge.
- **Intraday on volatile stocks:** opening-range breakout positive in both periods on TSLA (0.68 / 1.04) and NVDA
  (0.50 / 0.79) at 2 bp; A on TSLA/NVDA/SMH strong only at low cost.
- **Combination (post hoc, flagged):** A-QQQ + RSI2 + SMA200 + ORB TSLA + ORB NVDA: 0.91 (2016-21) / 1.67 (2022-26),
  CAGR 9.0%, max DD -3.9% at 2 bp; components nearly uncorrelated. Lower execution cost lifts it toward ~1.9-2.0.
- **Deployed:** `strategy_a.symbols = ["QQQ"]` (`live_symbols()`, proposals and sizing use it; never outside the
  universe). 244 passed.

## Session 28 — Overnight DIP and TREND sleeves; AI-agent specification (2026-11-18 SGT)

Owner: "build all NOW" (after Session 27). Branch `sleeves-dip-trend`.

1. `daily_strategies.py`: RSI(2) dip-buying and SMA(200) trend as pure functions over daily closes, plus `replay()`.
   Parity test: identical positions to the research script's loop on three random walks.
2. `sleeves.py`: config parsing and validation (kind, weight, universe membership, disjoint symbols, weight sum vs
   gross budget). Any problem → no sleeves, no overnight exemption, A keeps pre-sleeve sizing (fail closed).
   `decision_bar_ts()` is calendar-anchored (15:30, 12:30 on early closes).
3. `execution.py`: `daily_closes()` = completed prior-session daily closes + today's decision-bar close (never an
   in-progress daily bar; only when that bar is the newest completed one); `daily_sleeve_proposals()` sizes per slot
   (start-of-day equity × gross × weight × 0.95 / N), idempotency `{SLEEVE}-{enter|exit}-{SYM}-{date}`, long-only;
   `run_cycle` submits A + sleeve proposals through the same `submit()` checks; A capital capped by its weight;
   `flatten_eod` keeps overnight-sleeve longs (`held_overnight`) and still closes A, unknown and short positions.
4. `flatten_watch.py`: overnight-sleeve longs are not "open at the close"; anything else still escalates.
5. `signal_runner.py`: daily bars for sleeve symbols once per day; their 30m decision bar on the run right after it
   closes (15:31). A snapshots default to A symbols + SPY/QQQ/IWM. Still no execution import.
6. Config: universe 23 symbols; `sleeves` A 0.30 / DIP 0.35 / TREND 0.35.
7. `docs/ai-agents.md`: specification (not implemented) for a Stocks-in-Play Scout and a bounded Allocator as Qoder
   Cloud agents, read-only SkillHub skills, proposed endpoints, clamp, failure modes, phased rollout.
8. Tests: `tests/test_sleeves.py` (14): rule parity, warm-up, config validation/fail-closed, deployed config valid,
   no in-progress daily bar, decision-bar-only, DIP entry sizing and next-day exit, TREND entry, invalid config → no
   proposals, A weight cap, flatten keeps overnight longs but closes A/short, watchdog, early-close decision bar.
   258 passed.
9. **Execution cost logging.** `paper_orders.reference_price` stores the price each ticket was decided on (signal-bar
   close); `execution_costs()` / `GET /api/execution/costs` report fill vs reference in bp (positive = worse than the
   backtest), per strategy; a summary is in `/api/execution`. Test with a buy and a sell. 259 passed.
10. **AI-agent intake, phase 0 of docs/ai-agents.md (shadow).** `ai_agents.py`: strict pydantic models for `sip.v1`
    (scout) and `alloc.v1` (allocator), `extra="forbid"` at every level so routing fields are rejected; append-only
    tables `stocks_in_play_runs` / `allocator_decisions` that also store rejected payloads (reasons are field
    locations, never values); duplicate/409 handling; NYSE trading-date check; a `genuine_surprise` without a source
    published after the prior close is downgraded to `unclear`. Allocator clamp [0.5x, 1.5x] of sleeve weights, sum
    > 1 → defaults, once per day, 09:25 ET cutoff. `allocator.enabled=false` (shadow): sleeves ignore it until the
    owner enables it. Endpoints: POST/GET `/api/intelligence/stocks-in-play`, POST `/api/allocator/weights`,
    GET `/api/allocator/context` (+ GET `/api/allocator/weights`), token `INTEL_AGENT_TOKEN` via `X-Intel-Token`.
    **Deviation from the spec:** one intel token for both agents behind the existing restricted `qoder-agent` Caddy
    login (its matcher gains the three paths) instead of two new logins, so only one new vault secret is needed.
    No execution or risk import (test). 11 new tests; 270 passed.

## Session 29 — Stocks-in-Play sleeve live, allocator enabled (2026-11-18 SGT)

Owner: "But we don't have a few days..." then "Yes, 10% budget (Recommended)" and "Yes, switch on (Recommended)".

- Evidence first (research DB, 12 symbols, 2016-2026, 2 bp, live-style 30m stops): breakout every day Sharpe
  -0.02 / 0.19; only on days whose first 30m bar has ≥ 1.5x the median first-bar volume of the prior 20 sessions,
  long-only: **0.59 / 0.55**; ≥ 2x long+short 0.33 / 0.71. Price/volume part supported; the AI news filter is not
  testable historically and is evaluated live.
- `sip_proposals()`: nominations from the latest accepted scout run today (long bias, confidence ≥ 0.6, judgement
  genuine_surprise/partially_priced, never a symbol owned by A/DIP/TREND), entry only on the first-bar decision when
  the first bar closed up with RVOL ≥ 1.5 (VPS bars), slot = equity × gross × 0.10 × 0.95 / 2; stop exit when a later
  completed bar closes at or below the first-bar low; intraday (normal flatten). Signal runner refreshes nominated and
  held SIP symbols every run.
- Sleeves A 0.25 / DIP 0.33 / TREND 0.32 / SIP 0.10. Allocator enabled; its clamp now keeps A+DIP+TREND ≤ 1 − SIP.
- Tests `tests/test_sip.py` (12): buy path and sizing, every missing confirmation blocks (down bar, low volume, late,
  short bias, low confidence, static symbol, no scout run), stop, flatten, allocator room. 281 passed.

## Session 30 — DIP/TREND sized up to 15% per name with an automatic size-down (2026-11-19 SGT)

Owner: "Ok fine, increase current allocation to 15% with our current strategy then".

- Evidence (research DB, live DIP/TREND rules, 2 bp, test period 2022 → 2026-11-17, $100k): 1/N slots average 23%
  invested, 6-day P&L positive 59% of windows (median +$73, 10th pct −$381, worst −$1,639), last 12 months Sharpe
  1.99; equal split capped at 15%: 43% invested, 61% positive (median +$196, 10th pct −$886, worst −$4,690), last 12
  months Sharpe 1.72. Last 3 months were negative for every variant (−$478 at 1/N, −$2,816 at 15%). Inverse-ETF
  overlay when below SMA200 tested and rejected (2006+ Sharpe −0.13 to −0.34).
- `overnight_sizing` in config: equal split of each sleeve's budget across the names it will hold after today's
  decisions, max 15% of start-of-day equity per name; held names below 75% of target are topped up (`add_long`,
  idempotency `<SLEEVE>-topup-<SYM>-<date>`); entries + top-ups are scaled so a sleeve never exceeds its budget;
  exits are proposed before buys. Below $98k start-of-day equity the legacy 1/N slots apply (drawdown response).
  Missing/invalid config or a cap above `symbol_budget` → legacy slots. Risk checks unchanged.
- Tests (7 new in `tests/test_sleeves.py`): cap binds for a lone entry, budget split never exceeded, top-up to target
  and not past it, no top-up near target, size-down below the floor, cap above symbol budget rejected, deployed config
  valid. 288 passed.

## Session 31 — Pre-Thanksgiving flatten of the overnight sleeves (2026-11-19 SGT)

Owner: "nah i agree with you" (sell DIP/TREND before the Nov 26 holiday).

- Evidence (research DB, 2006-2025, DIP/TREND at 15% sizing held Wed close → Fri close of Thanksgiving week): SPY
  +0.04% on average, up 10/20 years; strategy mean −$36, worst −$1,412 (2021, Omicron news over the holiday).
- `overnight_flatten.dates` in config (`2026-11-25`, `2026-11-27`): on those NY sessions the DIP/TREND decision bar
  exits every holding (reason "pre-holiday flatten") and proposes no entries or top-ups; `sleeves.overnight_symbols(now)`
  returns nothing, so the close flatten sells anything left and the flatten watchdog escalates if it stays open.
  Nov 27 is the final half-day backstop. Other days unchanged.
- Tests (4 new): flatten day exits holdings and blocks entries/top-ups, close exemption removed + watchdog critical,
  other days unaffected, deployed dates match the calendar (Nov 25 trading, Nov 26 holiday). 292 passed.

## Session 32 — Desk memory layer, Desk Advisor intake, Qoder skills (2026-11-19 SGT)

Owner: "go" (memory layer using Qoder Memory Stores + Skills, folded into the Desk Advisor build).

- **Episodic (system of record) stays in SQLite.** `memory.py` derives, with plain SQL/pandas: `journal()` FIFO round
  trips per symbol (closing flatten orders inherit the opener's strategy; competition fees $0.99/order + sell fee),
  `stats()` per strategy/symbol with n, win rate, 95% CI of return, fees, slippage, `low_sample` when n < 30,
  `scout_outcomes()` (each accepted pick vs that session's open→close from stored 30m bars; "no bars" never guessed),
  and `brief()` (markdown, bounded top-N lists, ~300 tokens today).
- **Semantic memory in a Qoder Memory Store.** `desk-facts` (memstore_00vxf6bjcojcx7fbtk70) is written only by the
  server (`memory_sync.py`, systemd timer 08:50 and 16:20 ET, PAT via systemd LoadCredential). Before overwriting, the
  remote sha256 is compared with the last one written; a mismatch logs `memory_tamper` (tested live with an injected
  "raise risk limits" line: detected, logged, overwritten). `agent-notes` (memstore_00vxf6bznii9ttwzq20p) is for
  agent-authored dated notes, never treated as facts.
- **Procedural memory as Qoder Skills** (`qoder/skills/`, uploaded): desk-memory-protocol, desk-scout-playbook,
  catalyst-skeptic-rubric, desk-execution-runbook, desk-advisor-playbook. Agent definitions exported to
  `qoder/agents/` (no secrets).
- **Advisor intake (`advisor.py`).** `rec.v1` strict schema; kinds setting / lesson / instruction / code. Settings
  allowlist with hard bounds: overnight_sizing.max_position 0.05–0.25, size_down_equity $90k–$100k,
  overnight_flatten.dates, SIP min_confidence 0.5–0.9, min_rvol 1.0–3.0, max_names 1–3. Risk limits are not
  reachable. Approval (control token) writes a DB override effective from the next session that has not opened;
  revert is immediate. Lessons become memory; instruction/code become "approved_for_build". Caps: 5 pending, 6/day.
  Live consumers (`overnight_sizing`, `flatten_day`, `sip_config`) read `advisor.overlay(settings.raw)`.
- Endpoints: owner GET /api/memory/{brief,stats,journal,scout}, GET /api/advisor/recommendations, POST
  .../{id}/decision and .../{id}/revert (control token); agent (intel token) GET /api/advisor/context,
  /api/advisor/journal, POST /api/advisor/recommendations.
- Dashboard: new Advisor page (pending cards with evidence and approve/reject, history with revert, settings and
  overrides, lessons, memory stats, scout outcomes, brief).
- Tests: `tests/test_advisor.py` (17). 309 passed.

## Session 33 — Desk Advisor live in Qoder; agent notes go through the desk (2026-11-19 SGT)

Owner: "Do all 3" (deploy PR #25, Caddy advisor paths, create the Advisor agent + schedule + one test run).

- Deployed PR #25 (309 passed on the server), dashboard rebuilt, `trading-desk-memory-sync.timer` installed (08:50 and
  16:20 ET). Caddy `@agent` gained /api/advisor/{context,journal,recommendations} (backup
  Caddyfile.bak-20261119T031620Z, validated, graceful reload). Checked: agent login + intel token reads context (200),
  without token 401, cannot decide (401), cannot read owner /api/memory/* (401); other site 200.
- Qoder: Desk Advisor agent_00vxgbe3sgdfkyyiyp58 (skills desk-advisor-playbook + desk-memory-protocol, same moomoo
  read-only deny list as research). Test session (27.0 credits, ~3 min): loaded both skills, read desk/brief.md and
  lessons.md, called /api/advisor/context, posted 0 recommendations ("n=3 closed trades, low sample"), correct.
- Finding: files an agent writes under the memory mount were not persisted to the store (checked after idle and after
  archiving the session; Qoder docs do not define write-back). Fix: agents POST notes to `/api/advisor/notes`
  (intel token, role research/skeptic/advisor, one per role per NY date, 6,000 chars); the desk stores them and
  `memory_sync` pushes them to agent-notes as notes/<role>/<date>.md marked "opinion, not fact". The server stays the
  only writer to both stores. Skills updated (new versions); Advisor v2 posts notes and uses NY dates.
- Deployment dep_00vxgq0r597nkuuvusra: Advisor v2, cron 30 16 * 11 1-5 America/New_York (first run 2026-11-19 16:30
  ET = 5:30am SGT Fri), desk-facts + agent-notes attached, intel vault, DESK_BASE_URL set.
- Tests: 2 new (notes bounded/validated; notes never land in desk/). 311 passed.

## Session 34 — Research A/B: live arm with memory vs shadow arm without (2026-11-19 SGT)

Owner: "backtest before and after memory", then "Yes, A/B from Friday". An LLM news agent cannot be honestly
backtested (its tools return today's news), so the comparison is a same-day paired A/B from 2026-11-20.

- Shadow arm: `POST /api/intelligence/stocks-in-play/shadow` with its own `X-Shadow-Token` (`INTEL_SHADOW_TOKEN`), same
  sip.v1 validation, stored in `stocks_in_play_shadow_runs`, which nothing trades from. The live endpoint rejects the
  shadow token and the shadow endpoint rejects the intel token (tests). Separate Qoder vault `research-shadow`
  (vault_00vxh510um4u98w293ay): agent login, shadow token, moomoo OAuth; no intel token.
- `memory.ab_comparison()` / `GET /api/memory/ab` (owner): per session live vs shadow picks, overlap, buyable picks,
  open→close hit for long/short picks from stored bars; totals with low-sample flag.
- Tonight (2026-11-19) the live arm runs unchanged as the baseline. Tests: 2 new; 313 passed.

## Session 35 — Owner discretionary pick: ANT (Anthropic IPO) (2026-11-19 SGT)

Owner: "10000, max 105", stop "Below $83 IPO price", then "go". Research shown first (IPO priced $83, ~$81B, thin
float; derivatives traders pricing +20-25% day 1; SpaceX June 2026 comparison; big-IPO history). Disclosed that the
assistant is made by Anthropic and gave no buy/sell view.

- `owner_picks` config + `sleeves.owner_picks(now)` (fail closed: notional ≤ $20k, stop < cap, date window).
  `execution.owner_proposals`: one-shot entry from a completed 30m bar of today, limit = min($105, close × 1.005)
  (inside the 1% stale-price check, which is not relaxed), qty = floor($10,000 / limit); no chasing above the cap; no
  entry if already below the stop or on a flatten day; stop = market sell when a completed 30m bar closes below $83.
  Strategy key OWNER; every ticket goes through the normal deterministic checks.
- Held overnight inside 2026-11-19..2026-11-25 (`overnight_symbols(now)` includes it); Nov 25 is a flatten day, so
  the close flatten sells it and the watchdog escalates if it stays open. ANT is in `static_symbols()`, so the scout
  cannot double-trade it. The signal runner refreshes ANT 30m bars every run.
- Tests `tests/test_owner_pick.py` (9), incl. a full cycle producing an `approved_pending_dispatch` limit ticket.
  322 passed.

## Session 36 — ANT sizing and placeholder bars (2026-11-19/20 SGT)

- PR #29 (owner: "ant 7k"): `owner_picks.ANT.notional` $10k → $7k. At $10k, a $105 fill stopped at $83 loses about
  $2,095, more than the 2% daily loss limit; at $7k it is about $1,470. Test: worst case ≤ 75% of the daily loss limit.
- PR #30: before the IPO opened, moomoo emitted zero-volume $83 placeholder bars. Ticket 18 was priced from one and
  the broker rejected it (0 filled). `_latest_traded_bar` now ignores zero-volume bars, and a failed ticket does not
  use up the one-shot entry. Test with a placeholder bar. ANT then filled 69 @ $100.831 (ticket 19).

## Session 37 — Buy-to-cover no longer needs free cash; carryover exits (2026-11-20 SGT)

Incident (2026-11-19 close): the 15:33 ET overnight-sleeve top-ups left $19.2k cash. The Strategy A QQQ short (-39,
about $25k) then failed the execution `buying_power` check at 15:42 ET (it treated the cover as a purchase needing
$25.4k cash). The 15:45/15:50/15:55 retries also failed `data_freshness`, because the newest completed 30m bar
(15:30) was over 900s old. The short was held overnight. Owner: "Fix it".

- `ExecutionEngine.evaluate`: a buy that shrinks a short without flipping it long is exempt from `buying_power`
  (the short's proceeds already sit in the account). A buy that flips to a long still needs cash (test). risk.py is
  unchanged.
- `carryover_exits` (first in each regular-session cycle, outside the flatten window): any short, or a long outside
  the overnight sleeves and owner picks, with no fill on that symbol since NY midnight, gets a market exit capped at
  the open quantity. One key per bar (`carry-<date>-<symbol>-<bar ts>`), so a failed exit retries on the next cycle.
  Normal `submit` checks apply.
- Not changed: the 900s freshness limit (a mandatory check). Retries after 15:45 ET cannot pass it with 30m bars,
  so the first flatten slot (15:42 ET) is the one that must succeed. Open follow-up: a fresher close-window price.
- Tests: 5 new; 329 passed. No frontend change (`npx tsc -b` not run: no TypeScript installed in this checkout).

## Session 38 — Advisor run 1 follow-ups: scout scoring, fresh close-window prices (2026-11-20 SGT)

The Desk Advisor's first run (1.6 credits) made three recommendations. Owner: "Fix alll".

- #1 (QQQ short held overnight): fixed in Session 37 (buy-to-cover cash exemption, carryover exits). Overnight
  sleeve sizing already caps each overnight position at 0.15 of basis. The QQQ position was an intraday Strategy A
  trade that failed to flatten, not an overnight-sizing breach.
- #2 (scout picks stored with bars=0): root cause: the signal runner only fetched bars for picks that pass the SIP gate
  (confidence ≥ 0.6), so 6 of 7 picks were never scored. `memory.unscored_picks` + `signal_runner._refresh_scout_outcome_bars`:
  after the regular close (the 16:01 and 16:31 ET runs) it fetches one page of 30m bars for every pick of the last
  14 days, from both research arms, that has none (max 12 symbols per run, because of moomoo historical-quote
  quota). A pick still unscored afterwards raises a `scout_bars_missing` warning event. This also feeds the live vs
  shadow A/B.
- Close-window freshness (Session 37 open item): the flatten watchdog (every 5 min) now fetches last-trade prices
  through the quote-only CLI for positions it will close (`flatten_watch.refresh_live_quotes`), stored as
  `quote.live.<SYMBOL>`. `execution.reference_quote` uses the newer of that quote and the latest completed bar, for
  order checks and flatten pricing only. Strategy decisions still use bars. The 900s limit is unchanged (test).
  Quotes older than the bar, or stamped in the future, are ignored.
- #3 (NVDA lesson, n=1): approved as a watch-only lesson; no setting change.
- Tests: 6 new; 335 passed.

## Session 39 — Market regime detector (2026-11-20 SGT)

Owner: "if market is falling why doesnt the system adjust", then "go". Full research and reasons in
`docs/market-regime.md`.

- `app/regime.py`: price-only regime (majority of SPY/QQQ/IWM with close < SMA50 and SMA20 < SMA50). Completed data
  only (no-lookahead test: today's mid-session daily bar and an unfinished 30m bar are ignored). UNKNOWN fails
  closed. `daily_sleeve_proposals` blocks DIP entries and top-ups while RISK-OFF/UNKNOWN; exits are never blocked
  (test). `GET /api/regime`; the agents' desk brief carries a regime line. The signal runner now also imports QQQ
  daily bars (the regime needs them; QQQ is not an overnight symbol).
- Research (2001-2026, moomoo daily, script in `docs/research/`): the entry filter kept DIP's Sharpe (0.58 → 0.60) at
  lower volatility. Hedges, shorts and selling holdings all lowered Sharpe, so they are not built.
- Found while researching: the stored daily bar for "today" is the 10:01 ET mid-session value until the next
  morning's import corrects it. DIP never reads it (prior sessions only), but anything reading the latest daily close
  after hours sees a partial value. The regime avoids it the same way.
- Tests: 5 new; 340 passed.

## Session 40 — Owner exit order for ANT (2026-11-21 SGT)

Owner: "Fkkkk just sell" (written authorization to exit ANT). ANT closed Fri Nov 20 at $88.91 against a $100.83
entry (69 sh, -$822 unrealized; intraday low $83.05, five cents above the $83 stop). Market closed for the weekend.

- New optional owner-pick field `sell_from` (YYYY-MM-DD inside [from, until], else the pick fails closed). From that
  date `owner_proposals` proposes a market sell of the whole holding on each completed 30m bar (one key per bar, so a
  failed exit retries next cycle) and never re-enters. The ticket goes through the same `submit` checks as every
  other ticket (cycle test: approved_pending_dispatch).
- Why not just shorten `until`: that would also stop the owner bar refresh (stale-price block on the exit) and
  `carryover_exits` judges owner picks without dates, so the holding would not be picked up as a carryover.
- Config: ANT `sell_from` = 2026-11-23, so the first cycle after the first completed bar on Monday (10:03 ET,
  11:03pm SGT) sells it. The $83 stop and the Nov 25 flatten stay as backstops.
- Tests: 6 new; 346 passed. No frontend change (`npx tsc -b` not run: TypeScript is not installed on this host).

## Session 41 — Qoder credits, schedules, research movers check, ledger, learning page, dream (2026-11-23 SGT)

Owner: "is my credit amount still ok", "fix schedules + pause shadow", "change it for tmr", then "do it all".

- **Credits.** Session usage (GET /cloud/sessions) showed 1,737 credits over 103 sessions; the owner's console showed
  1,805 plan credits left and add-on credits used up. Unchanged, the run rate would have exhausted credits around Wed
  Nov 25 and stopped the execution agent before the mandatory final flatten.
- **Cron bug.** `3,33 10-15 1-25,28-31 * 1-5` fires when the day-of-month OR the day-of-week matches, so the execution
  deployments ran all weekend (~330 credits) and would have run on Thanksgiving, after the competition and into
  December. All schedules now list explicit dates (execution/advisor Nov 23-25, research Nov 23-25 and 27). The shadow
  no-memory research arm (about 230 credits per run) is paused. Cron has no year: archive every deployment after Nov 27.
- **Token hygiene.** The PAT file ends in `\r`; an HTTP library traceback echoed the header into the operator's session
  output (not logged by the desk, not sent anywhere). Reads now strip it and errors report the type only. Rotate the PAT.
- **Research agent v7** (missed NVDA CEO-reinstatement 8-K over the weekend: it saw NVDA moving premarket but never
  searched NVDA's own news). New Step 3a "movers check": search each large liquid premarket mover's own news, the
  whole weekend/holiday window included (press releases, 8-K, board changes); never write "no fresh catalyst" for an
  unsearched mover. It only finds catalysts; skeptic, confidence and risk rules are unchanged.
- **Qoder ledger** (`app/qoder_ledger.py`, `trading-desk-qoder-ledger.timer`): every Qoder session upserted into
  `agent_runs` (agent, role, status, times, credits, title, deployment, agent version). Never env vars, resources or
  content. Token via systemd LoadCredential. `GET /api/qoder/runs`.
- **Learning view** (`app/learning.py`, `GET /api/qoder/learning`): lessons linked to their recommendation, owner
  decision and evidence, plus agent notes that cite memory. Dashboard page "Qoder Loop".
- **Dream** (`app/dream.py`, `GET /api/dream`): nightly deterministic what-if replay from stored data only: exits vs
  holding, regime-blocked DIP entries vs latest price (recorded from today), scout picks by confidence band, new
  evidence per lesson. In the Advisor context and in `desk/dream.md`. **Desk Advisor v3** adds Step 3b "dream review":
  notes with n; may propose revising/retiring a lesson only with >= 5 contradicting picks; never relaxes a limit.
- **Execution report.** The broker reports `avg_price` 0 for an unfilled order; the desk now treats that as no price
  instead of a 422 (the recurring error in the agent logs). A fill at price 0 is still rejected.
- Not done on purpose: attaching the runbook skill to the live execution agent (the order path) three sessions before
  the end; it is documented as the next step instead.
- Tests: 9 new; 355 passed. `npx tsc -b` and `npm run build` pass.
