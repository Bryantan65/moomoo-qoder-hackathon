import { useCallback, useEffect, useState } from "react";
import {
  api,
  type BrokerReconciliation,
  type BrokerView,
  type ExecutionEvaluation,
  type ExecutionIntentPayload,
  type ExecutionProposal,
  type ExecutionProposalsResult,
  type ExecutionReconcile,
  type ExecutionStatus,
} from "../api";
import { Badge, Card, Empty, Notice, Row } from "../components";
import { money, relative, tsDateTime } from "../format";

const TONES: Record<string, "green" | "red" | "amber" | "blue" | "gray"> = {
  filled: "green",
  submitted: "blue",
  pending: "blue",
  partially_filled: "amber",
  unknown: "amber",
  blocked: "gray",
  blocked_disabled: "gray",
  duplicate: "gray",
  rejected: "red",
  failed: "red",
  cancelled: "gray",
};

function statusTone(status: string) {
  return TONES[status] ?? "gray";
}

function payload(p: ExecutionProposal): ExecutionIntentPayload {
  return {
    strategy: p.strategy,
    symbol: p.symbol,
    side: p.side,
    qty: p.qty,
    price: p.price,
    idempotency: p.idempotency,
    order_type: p.order_type,
  };
}

export default function Execution() {
  const [data, setData] = useState<ExecutionStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [proposals, setProposals] = useState<ExecutionProposalsResult | null>(null);
  const [evaluation, setEvaluation] = useState<{ key: string; result: ExecutionEvaluation } | null>(null);
  const [recon, setRecon] = useState<ExecutionReconcile | null>(null);
  const [broker, setBroker] = useState<BrokerView | null>(null);
  const [brokerRecon, setBrokerRecon] = useState<BrokerReconciliation | null>(null);
  const [brokerNote, setBrokerNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const [status, brokerView] = await Promise.all([api.execution(), api.broker()]);
      setData(status);
      setBroker(brokerView);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(load, 30_000);
    return () => window.clearInterval(timer);
  }, [load]);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  };

  const loadProposals = () =>
    run(async () => {
      setProposals(await api.executionProposals());
      setEvaluation(null);
    });

  const evaluate = (proposal: ExecutionProposal) =>
    run(async () => {
      setEvaluation({ key: proposal.idempotency, result: await api.executionEvaluate(payload(proposal)) });
    });

  const reconcile = () =>
    run(async () => {
      setRecon(await api.executionReconcile());
      await load();
    });

  const beat = () =>
    run(async () => {
      await api.executionHeartbeat();
      await load();
    });

  const syncBroker = () =>
    run(async () => {
      setBrokerNote(null);
      const result = await api.brokerSync();
      setBrokerRecon(result.reconciliation);
      setBrokerNote(
        `Read-only sync ${result.status}: ${result.orders.seen} order(s), ${result.fills.seen} fill(s), snapshot ${result.snapshot}` +
          (result.errors.length ? ` · ${result.errors.join("; ")}` : ""),
      );
      await load();
    });

  const recompareBroker = () =>
    run(async () => {
      const result = await api.brokerReconcile();
      setBrokerRecon(result);
      setBrokerNote("Recompared the last stored broker book with the engine ledger.");
      await load();
    });

  const brokerAccount = broker?.account;
  const brokerR = brokerRecon ?? broker?.reconciliation ?? null;
  const brokerTone =
    brokerR?.status === "match" ? "green" : brokerR?.status === "mismatch" ? "red" : brokerR ? "amber" : "gray";

  const config = data?.config;
  const failing = data?.preflight.checks.filter((c) => !c.passed) ?? [];
  const openOrders = data?.orders.filter((o) => ["pending", "submitted", "partially_filled", "unknown"].includes(o.status)) ?? [];

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <span className="eyebrow">Paper execution · competition account</span>
          <h1>Execution Desk</h1>
          <p>
            A deterministic engine evaluates every proposed trade, records it, and — only when the delivery gate is open — hands it to the
            Qoder agent as an approved ticket. Risk approval is never delegated to a model.
          </p>
        </div>
        <Badge tone={config?.delivery_enabled ? "amber" : "green"}>
          {config?.delivery_enabled ? "PAPER DELIVERY ARMED" : "DELIVERY DISABLED"}
        </Badge>
      </header>

      {error && <Notice tone="error">{error}</Notice>}
      {data && <Notice tone={config?.delivery_enabled ? "warn" : "info"}>{data.note}</Notice>}

      <div className="grid grid-2-1" style={{ alignItems: "start" }}>
        <div className="grid grid-2">
          <Card title="Trading gate" action={<Badge tone={config?.delivery_enabled ? "amber" : "green"}>{config?.delivery_enabled ? "armed" : "off"}</Badge>}>
            <Row label="Account" value={<span className="mono">{config?.account_id ?? "—"}</span>} />
            <Row label="Market" value={<span className="mono">US · {config?.market_id ?? "—"}</span>} />
            <Row label="Mode" value={<span className="mono">{config?.mode ?? "—"}</span>} />
            <Row label="Adapter" value={<span className="mono">{config?.adapter ?? "—"}</span>} />
            <Row label="Automation" value={config?.automation_enabled ? <Badge tone="amber">enabled</Badge> : <Badge tone="gray">disabled</Badge>} />
            <Row label="Order delivery" value={config?.delivery_enabled ? <Badge tone="amber">paper only</Badge> : <Badge tone="gray">blocked</Badge>} />
            <Row label="Open orders" value={<span className="mono">{openOrders.length}</span>} />
          </Card>

          <Card
            title="Account & permission checks"
            action={<Badge tone={data?.preflight.passed ? "green" : "red"}>{data?.preflight.passed ? "all pass" : `${failing.length} failing`}</Badge>}
          >
            {data?.preflight.checks.length ? (
              <div className="check-list">
                {data.preflight.checks.map((check) => (
                  <div className="check-row" key={check.rule}>
                    <span className={`check-idx ${check.passed ? "check-ok" : "check-fail"}`}>{check.passed ? "OK" : "X"}</span>
                    <span className="check-body">
                      <b>{check.rule.replaceAll("_", " ")}</b>
                      <span>{check.detail}</span>
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <Empty title="No preflight result">The execution engine has not reported yet.</Empty>
            )}
            <Notice tone={data?.preflight.passed ? "info" : "warn"}>
              Failing any check blocks new entries. A verified state arrives from the Qoder agent reporting MCP results for {config?.account_id}.
            </Notice>
          </Card>
        </div>

        <div className="list-stack">
          <Card title="Scheduler & watchdog" action={<Badge tone={data?.scheduler.status === "ok" ? "green" : data?.scheduler.status === "late" ? "amber" : "gray"}>{data?.scheduler.status ?? "—"}</Badge>}>
            <Row label="Last tick" value={<span className="mono">{data?.scheduler.last_tick ? tsDateTime(data.scheduler.last_tick) : "never"}</span>} />
            <Row label="Age" value={data?.scheduler.age_seconds !== undefined ? `${Math.round(data.scheduler.age_seconds / 60)} min` : "—"} />
            <Row label="Cadence" value={`${data?.scheduler.cadence_minutes ?? 30} min`} />
            <div className="row" style={{ marginTop: 12 }}>
              <button className="btn" disabled={busy} onClick={beat}>
                Record heartbeat
              </button>
              <button className="btn" disabled={busy} onClick={reconcile}>
                Reconcile now
              </button>
            </div>
            <p className="small muted" style={{ lineHeight: 1.6 }}>
              Missed ticks block automated entries. Reconciliation compares the broker book with the engine ledger and resolves unknown
              fills without resubmitting. Both actions require the operator control token from the top-bar control chip.
            </p>
          </Card>

          <Card
            title="Broker reconciliation"
            action={<Badge tone={brokerTone}>{brokerR ? `${brokerR.status} · read-only` : "no sync yet"}</Badge>}
          >
            <Row
              label="Last broker sync"
              value={<span className="mono">{broker?.sync ? `${relative(broker.sync.ts)} (${broker.sync.status})` : "never"}</span>}
            />
            <Row label="Source" value={<span className="mono small">{brokerAccount?.source ?? "moomoo-cli:sim-read"}</span>} />
            <Row
              label="Broker orders"
              value={<span className="mono">{broker?.orders.length ?? 0} observed · {brokerR?.detail.counts.supervised_unrouted ?? 0} not engine-routed</span>}
            />
            <Row
              label="Cash drift"
              value={
                brokerR?.detail.cash_drift !== null && brokerR?.detail.cash_drift !== undefined
                  ? <span className={`mono ${Math.abs(brokerR.detail.cash_drift) > 0.01 ? "neg" : "pos"}`}>{money(brokerR.detail.cash_drift)}</span>
                  : <span className="small muted">no agent snapshot to compare</span>
              }
            />
            {brokerR?.detail.position_mismatches.length ? (
              <div className="list-stack" style={{ marginTop: 8 }}>
                {brokerR.detail.position_mismatches.map((m) => (
                  <div className="row-between small" key={m.symbol}>
                    <span className="mono">{m.symbol}</span>
                    <span className="neg">broker {m.broker_qty} · ledger {m.ledger_qty}</span>
                  </div>
                ))}
              </div>
            ) : (
              <p className="small muted" style={{ margin: "8px 0 0", lineHeight: 1.6 }}>
                {brokerR
                  ? `Broker book and engine ledger agree${brokerR.detail.broker_positions.length ? "" : " (both flat)"}. Checked ${relative(brokerR.ts)}.`
                  : "Sync the broker read-only to compare its book and order history with the app."}
              </p>
            )}
            <div className="row" style={{ marginTop: 12 }}>
              <button className="btn" disabled={busy} onClick={syncBroker}>
                Sync broker
              </button>
              <button className="btn" disabled={busy || !broker?.sync} onClick={recompareBroker}>
                Recompare
              </button>
            </div>
            {brokerNote && <p className="small muted" style={{ marginTop: 8 }}>{brokerNote}</p>}
            <p className="small muted" style={{ marginBottom: 0, lineHeight: 1.6 }}>
              Read-only: funds, positions and order history are pulled through the allowlisted moomoo CLI. Supervised/manual
              orders are stored separately and never become engine tickets. Nothing is auto-healed.
            </p>
          </Card>

          <Card title="Engine reconciliation (operator)" action={<Badge tone={recon?.status === "match" ? "green" : recon ? "amber" : "gray"}>{recon?.status ?? data?.reconciliation?.status ?? "not run"}</Badge>}>
            {recon?.mismatches?.length ? (
              <div className="list-stack">
                {recon.mismatches.map((m) => (
                  <div className="row-between small" key={m.symbol}>
                    <span className="mono">{m.symbol}</span>
                    <span className="neg">
                      broker {m.broker_qty} · ledger {m.ledger_qty}
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <p className="small muted" style={{ margin: 0, lineHeight: 1.6 }}>
                {recon?.checked_at
                  ? `Checked ${relative(recon.checked_at)}. ${recon.resolved_orders?.length ?? 0} unknown fill(s) resolved.`
                  : data?.reconciliation?.ts
                    ? `Last run ${tsDateTime(data.reconciliation.ts)} — ${data.reconciliation.status}.`
                    : "No reconciliation has run. Mismatches are reported, never auto-healed."}
              </p>
            )}
          </Card>

          <Card title="Record separation">
            <p className="small muted" style={{ margin: 0, lineHeight: 1.6 }}>
              Orders here belong to the competition paper account only. Backtest trades and shadow trades live on their own ledgers and are
              never mixed with these records.
            </p>
          </Card>
        </div>
      </div>

      <Card
        title="Strategy proposals"
        action={
          <button className="btn" disabled={busy} onClick={loadProposals}>
            Load proposals
          </button>
        }
      >
        {proposals?.status === "unavailable" || proposals?.status === "stale" ? (
          <Notice tone="warn">{proposals.reason}</Notice>
        ) : proposals?.proposals.length ? (
          <>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Strategy</th>
                    <th>Symbol</th>
                    <th>Action</th>
                    <th className="num">Qty</th>
                    <th className="num">Price</th>
                    <th>Reason</th>
                    <th>Idempotency</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {proposals.proposals.map((p) => (
                    <tr key={p.idempotency}>
                      <td className="mono">{p.strategy}</td>
                      <td className="mono">{p.symbol}</td>
                      <td>
                        <Badge tone={p.side === "buy" ? "green" : "red"}>{p.action}</Badge>
                      </td>
                      <td className="num">{p.qty}</td>
                      <td className="num">{money(p.price)}</td>
                      <td className="mono small">{p.reason}</td>
                      <td className="mono small">{p.idempotency}</td>
                      <td>
                        <button className="btn" disabled={busy} onClick={() => evaluate(p)}>
                          Evaluate
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Notice>
              Proposals replay Strategy A's tested rules — entries, trailing stop at max(band, VWAP), same-bar reversal and the
              session-close flatten — from the ledger position. Evaluation is read-only. Submitting additionally requires the
              delivery gate, automation opt-in and an approved ticket executed by the agent.
            </Notice>
          </>
        ) : proposals ? (
          <Empty title="No action right now">{proposals.reason ?? "Strategy A has no action on the latest bar."}</Empty>
        ) : (
          <Empty title="Proposals not loaded">Proposals replay Strategy A's bar rules and require a verified account equity.</Empty>
        )}

        {evaluation && (
          <div style={{ marginTop: 16 }}>
            <div className="row-between">
              <Badge tone={evaluation.result.allowed ? "green" : "red"}>{evaluation.result.allowed ? "WOULD PASS" : "WOULD DENY"}</Badge>
              <span className="mono small muted">
                {evaluation.key} · {evaluation.result.checks.filter((c) => c.passed).length}/{evaluation.result.checks.length} checks
              </span>
            </div>
            <div className="check-list" style={{ marginTop: 8 }}>
              {evaluation.result.checks.map((c) => (
                <div className="check-row" key={`${evaluation.key}-${c.rule}`}>
                  <span className={`check-idx ${c.passed ? "check-ok" : "check-fail"}`}>{c.passed ? "OK" : "X"}</span>
                  <span className="check-body">
                    <b>{c.rule.replaceAll("_", " ")}</b>
                    <span>{c.detail}</span>
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}
      </Card>

      <div className="grid grid-2-1" style={{ alignItems: "start" }}>
        <Card title="Paper orders" action={<span className="sub">{data?.orders.length ?? 0} recorded</span>}>
          {data?.orders.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Strategy</th>
                    <th>Symbol</th>
                    <th>Side</th>
                    <th className="num">Qty</th>
                    <th className="num">Filled</th>
                    <th className="num">Avg px</th>
                    <th>Status</th>
                    <th>Broker id</th>
                    <th>Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {data.orders.map((o) => (
                    <tr key={o.id}>
                      <td className="mono">{tsDateTime(o.created_at)}</td>
                      <td className="mono">{o.strategy}</td>
                      <td className="mono">{o.symbol}</td>
                      <td>
                        <Badge tone={o.side === "buy" ? "green" : "red"}>{o.side}</Badge>
                      </td>
                      <td className="num">{o.qty}</td>
                      <td className="num">{o.filled_qty}</td>
                      <td className="num">{o.avg_fill_price !== null ? money(o.avg_fill_price) : "—"}</td>
                      <td>
                        <Badge tone={statusTone(o.status)}>{o.status.replaceAll("_", " ")}</Badge>
                      </td>
                      <td className="mono small">{o.broker_order_id ?? "—"}</td>
                      <td className="small muted">{o.error ?? o.idempotency}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty title="No paper orders">No order has been recorded. Delivery stays disabled until explicitly authorized.</Empty>
          )}
        </Card>

        <Card title="Ledger positions" action={<span className="sub">engine book</span>}>
          {data?.positions.length ? (
            <div className="list-stack">
              {data.positions.map((p) => (
                <div className="row-between" key={p.symbol}>
                  <span className="mono">{p.symbol}</span>
                  <span className="mono">
                    {p.qty} @ {money(p.avg_price)}
                  </span>
                  <span className="small muted">{relative(p.updated_at)}</span>
                </div>
              ))}
            </div>
          ) : (
            <Empty title="Flat">The engine ledger holds no open paper position.</Empty>
          )}
          <p className="small muted" style={{ marginBottom: 0, lineHeight: 1.6 }}>
            Reconciliation compares this book with the broker-reported book; differences are surfaced, never auto-corrected.
          </p>
        </Card>
      </div>

      <div className="grid grid-2-1" style={{ alignItems: "start" }}>
        <Card title="Fills" action={<span className="sub">{data?.fills.length ?? 0} reported</span>}>
          {data?.fills.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Order key</th>
                    <th>Broker id</th>
                    <th className="num">Qty</th>
                    <th className="num">Price</th>
                    <th className="num">Commission</th>
                  </tr>
                </thead>
                <tbody>
                  {data.fills.map((f) => (
                    <tr key={f.id}>
                      <td className="mono">{tsDateTime(f.ts)}</td>
                      <td className="mono small">{f.idempotency}</td>
                      <td className="mono small">{f.broker_order_id ?? "—"}</td>
                      <td className="num">{f.qty}</td>
                      <td className="num">{money(f.price)}</td>
                      <td className="num">{money(f.commission)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty title="No fills">Fills reported by the agent appear here with broker identifiers.</Empty>
          )}
        </Card>

        <Card title="Recent execution decisions" action={<span className="sub">latest 15</span>}>
          {data?.recent_decisions.length ? (
            <div className="list-stack" style={{ maxHeight: 360, overflow: "auto" }}>
              {data.recent_decisions.map((d) => (
                <div className="decision" key={d.id}>
                  <time>{tsDateTime(d.ts)}</time>
                  <div className="body">
                    <b>{d.summary}</b>
                    <span className="mono small">{d.actor}</span>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <Empty title="No decisions">Allow/deny records appear here with the deterministic reason trail.</Empty>
          )}
        </Card>
      </div>
    </div>
  );
}
