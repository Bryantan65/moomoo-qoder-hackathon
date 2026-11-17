# Project handoff: Moomoo × Qoder AI Trading Desk

**Updated:** 2026-11-18 (SGT)  
**Baseline:** GitHub `main` at `db1724c` (native deployment PR #3 merged)  
**Audience:** Qoder, Claude Code, Hermes, and other reviewers working on this private repository.

This note preserves the **intent, decisions, cross-agent context, and next questions** from the project conversations. It is not a live operations report, deployment runbook, or standing authorization. Read the authoritative [implementation log](IMPLEMENTATION_LOG.md), [native deployment README](../deploy/native/README.md), and [agent operating rules](../AGENTS.md) before making changes. Those documents and current running state supersede this dated summary.

## Goal and priorities

Build an AI-assisted **paper-only** trading agent for the Moomoo × Qoder AI Trading Agent Challenge (Nov 17–28, 2026), with the owner aiming to submit by Nov 30. A visible P&L leaderboard means the owner wants a system that actually **watches the market, makes explainable decisions, and can eventually execute verified paper trades while their PC is off**, rather than only a dashboard or backtester.

The workshop rubric shared by the owner emphasized:
- **25%** risk-adjusted return (Sharpe).
- **30%** trading-strategy rationale and deterministic risk controls.
- **30%** Qoder usage, cloud-agent orchestration, automation, dashboards, and reusable skills.
- **15%** reusability and submission documentation.

The rubric may change; recheck event materials. More paid agent invocations do not intrinsically improve trading performance or judging results.

**Current order of priorities:** reliable fresh market monitoring, accurate broker observation, a proved end-to-end supervised *Strategy A* order lifecycle, and only then separately approved unattended paper execution. Avoid optimizing for leaderboard P&L at the cost of correctness.

## Who does what

- **Qoder:** primary engineering platform and hackathon centerpiece. Owns multi-agent architecture, Moomoo MCP integration, research orchestration, and documented demonstrations.
- **Claude Code on the existing VPS:** reviews and deploys via SSH, operates native services, and can work in parallel on clearly scoped branches and PRs.
- **Hermes and other projects:** already share the VPS. Never treat it as a disposable, empty host.
- **ChatGPT:** context, planning, coordination, research/code review. Can review GitHub, but cannot directly communicate with the VPS SSH-based agents or execute Moomoo paper orders.

Prefer parallel, reviewable branches rather than concurrent edits to the same checkout. Keep Qoder's meaningful contributions documented for the event. The owner values concise, directly actionable proposals, but safety changes, deployments, and trade permissions need explicit approval.

## Trading and strategy concepts

**Strategy A: ETF Noise-Band Momentum.** This is a deterministic Python strategy, **not itself an LLM agent**. For each completed 30-minute regular-session bar, calculate time-of-day movement bands from the previous 14 sessions; evaluate breakouts for SPY, QQQ, and IWM; use band/VWAP-based exits and flatten by the session close. The implementation and parameter variants are in `backend/app/strategy_noise_band.py`; see the full methodology and backtests in `docs/strategy-a.md`. A merged fix corrected premature last-bar classification during a still-open session. Confirm that any live signal uses the latest completed bar and the session calendar, not a partially formed future bar.

**Strategy B: AI News Hunter.** Read-only/shadow catalyst and sentiment research. News context must not independently trigger or veto execution.

**Strategy C: Enhanced Momentum.** Research/backtest or shadow role, not an independently authorized trading strategy.

**Evidence quality matters.** Over roughly Sep 2025–Nov 2026, the documented equal-capital Strategy A portfolio backtest reported **+5.62% / Sharpe 0.88** under a retail cost model, versus **+4.68% / Sharpe 0.74** under a competition-style paper fee model; same-window buy-and-hold was around **+10.56%** but had different exposure. Long-only variants performed poorly, making the unverified end-to-end short/cover lifecycle important. These historical simulations are **not a prediction** of competition P&L or Sharpe. The current short competition window can produce unstable Sharpe estimates.

The 30-minute candle cadence is appropriate for Strategy A's signal methodology. A manually approved **broker-connectivity smoke test** is a separate workflow and does not inherently need a strategy candle. Both workflows must still honor fresh quotes, broker-state checks, and relevant deterministic risk gates.

## Important broker milestone

The first supervised simulated SPY round trip was completed on Nov 17 using the competition paper account:
- **BUY:** 1 SPY at **USD 738.790**, broker order **3326747**.
- **SELL:** 1 SPY at **USD 737.954**, broker order **3326755**.
- Reported after verification: flat position, zero open orders, two total filled orders, final paper account equity about **USD 99,997.174**. Gross result **-USD 0.836**, approximately **USD 1.99** in virtual fees, net about **-USD 2.826**.

Each leg received separate approval and was submitted once. This is **evidence of supervised simulated broker connectivity**, not proof of autonomous Strategy A execution. The original internal order-delivery gate remained off, so those fills were intentionally absent from the engine's automated-order ledger. A later change added a **separate read-only broker order/fill observation and dashboard import**. Never invent entries in the automated ledger to make the views agree; distinguish observed broker fills from engine-routed fills.

The fee observation is useful for calibrating model assumptions, but one round trip does not prove every future fee component.

## Runtime architecture and deployment status

The architectural split is intentional:
1. **VPS:** deterministic Strategy A 30-minute evaluation, risk engine, FastAPI, persistent SQLite, read-only broker observation, dashboard and operations checks.
2. **Qoder Cloud Market Intelligence Agent:** independent read-only market/news research and auditable outputs, potentially at a limited paid cadence.
3. **Qoder Paper Execution Agent:** future supervised/controlled order delivery, with permissions separate from market intelligence. Do not infer that a broker smoke-test approval activated autonomous order routing.

The owner already has an **OVHcloud VPS-1 (Ubuntu 24.04, 2 vCores, 4 GB RAM, 40 GB disk)**, shared with Hermes and several other applications. After resource and security review, the team chose **native Python 3.12 venv + systemd + existing Caddy** rather than Docker. This avoids an additional daemon and avoids interfering with the existing HTTPS site. The native implementation was merged in **PR #3** and the implementation log records **an actual VPS deployment**, not merely prepared files. For exact configuration, unit status, safety gating, updates, authentication, backups, and caveats, use [deploy/native/README.md](../deploy/native/README.md).

**Latest documented operations snapshot:** native API and HTTPS dashboard were deployed; post-PR #2 fixes were deployed; read-only broker synchronization worked; backup timer was enabled; signal cadence was gated on independently observed Moomoo token refresh. See the latest [implementation log](IMPLEMENTATION_LOG.md) for whether that watcher actually enabled the signal timer. **Do not assume the desk is continuously monitoring or trading without checking the current systemd timers, recent runs, freshness, and broker/account state.**

The VPS is a shared machine. Earlier audit found resource pressure, stale development sessions, and authentication exposure concerns. Do not overwrite its existing web-server configuration, disrupt other services, delete working files, or alter SSH/firewall access without separately scoped permission. Never put deployed endpoint details or secrets into this handoff.

## Qoder Cloud economics and skill opportunities

A measured Market Intelligence Agent cloud demonstration used **17.51 credits** including MCP calls. A few cloud intelligence sessions per day can give real Qoder Cloud Agent participation and independent audits without paying for an LLM evaluation on every half-hour candle. Every recurring paid schedule requires an explicit budget and approval; confirm actual current Qoder schedules and credit usage rather than relying on plans.

The project has consumed Moomoo MCP market data and some official news/sentiment feed endpoints, though initially it had not installed the corresponding Qoder skills. The owner pointed to Moomoo's **Skill Hub** as an area to explore. Good research candidates include Stock Digest and unusual activity, after checking availability, OAuth scope, data freshness, and usefulness. Read-only additions must never silently expand trade or real-account permissions.

## Decisions still awaiting proof

- **Always-on read-only signals:** prove the actual native signal timer has fired without manual intervention across completed bars, token refresh, a reboot, and the owner's PC being off. Flag missing runs and stale feeds; verify US regular-session calendar, holidays, and early closes.
- **Strategy A parity:** verify signal, position sizing, risk evaluation and entry/exit behavior match the tested deterministic rules; handle current-session and future-bar edge cases. A paper BUY/SELL smoke test alone cannot prove parity.
- **Broker reconciliation:** verify that observed orders, fees, positions, account equity, internal ledger differences, and stale/unknown states are faithfully displayed from the deployed instance.
- **Order lifecycle:** before considering automation, prove a specifically approved Strategy A signal flows from fresh market data through deterministic risk evaluation, ticket creation, approved simulated order, broker fill, idempotent import, and dashboard. Test unknown order status and duplicate prevention.
- **Short/cover and end-of-day exits:** test separately before relying on backtests whose returns benefited from short exposure.
- **Operations:** check missed-run alerts, least-privilege OAuth refresh, monitoring, backups and restore, reverse-proxy trust boundary, and authentication for all sensitive routes.
- **Costs:** verify actual paper fees, ongoing Qoder credit charges, and how Strategy A's risk-limited sizing differs from unconstrained backtests.
- **Judging:** capture verifiable Qoder agent activity, reproducible skill/templates, independent risk decisions, limitations, and measured return/Sharpe honestly.

## Working agreement for future agents

Always begin by checking **current GitHub `main`, open PRs, local uncommitted work, actual service state, broker state, and recent tests**. This note is a dated context summary, not an instruction to act. Preserve the hard boundaries in [AGENTS.md](../AGENTS.md), consult the current evidence in [docs/IMPLEMENTATION_LOG.md](IMPLEMENTATION_LOG.md), and use [deploy/native/README.md](../deploy/native/README.md) for the live deployment.

**This file authorizes no new broker order, automated delivery, paid cloud run, installation, credential scope, VPS mutation, or change to trading risk limits.** Obtain explicit fresh owner approval for each controlled change.
