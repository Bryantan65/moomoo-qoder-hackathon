import { useCallback, useEffect, useState } from "react";
import { api, type OrderCheck, type RiskView } from "../api";
import { Badge, Card, Empty, Notice, Row } from "../components";
import { pct, tsDateTime } from "../format";

const LIMIT_LABELS: Record<string, { label: string; format: (v: number | string) => string }> = {
  max_symbol_weight: { label: "Max single-symbol weight", format: (v) => `< ${pct(Number(v))}` },
  max_gross_exposure: { label: "Max gross exposure", format: (v) => `${pct(Number(v))}` },
  max_leverage: { label: "Max leverage", format: (v) => `${Number(v).toFixed(1)}x` },
  daily_loss_limit: { label: "Daily loss limit", format: (v) => `-${pct(Number(v))}` },
  drawdown_reduce: { label: "Drawdown size reduction", format: (v) => `-${pct(Number(v))}` },
  drawdown_halt: { label: "Drawdown halt", format: (v) => `-${pct(Number(v))}` },
  max_data_age_seconds_intraday: { label: "Intraday data staleness", format: (v) => `${Math.round(Number(v) / 60)} min` },
  max_data_age_seconds_daily: { label: "Daily data staleness", format: (v) => `${Math.round(Number(v) / 3600)} h` },
  eod_liquidation_time: { label: "EOD liquidation (ET)", format: (v) => String(v) },
  max_orders_per_day: { label: "Competition order cap", format: (v) => `${Number(v)} / day` },
  max_open_positions: { label: "Competition position cap", format: (v) => `${Number(v)} open` },
};

export default function Risk() {
  const [data, setData] = useState<RiskView | null>(null);
  const [reason, setReason] = useState("manual risk review");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [order, setOrder] = useState({
    strategy: "A",
    symbol: "SPY",
    side: "buy",
    qty: 100,
    price: 600,
    mode: "shadow",
    idempotency: `ui-${Date.now().toString(36)}`,
  });
  const [check, setCheck] = useState<OrderCheck | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await api.risk());
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const toggleKill = async (engaged: boolean) => {
    if (engaged && !window.confirm("Engage the global kill switch? All new order intents will be denied.")) return;
    setBusy(true);
    setError(null);
    try {
      await api.killSwitch(engaged, reason || (engaged ? "manual review" : "released"));
      await load();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  };

  const submitOrder = async (event: React.FormEvent) => {
    event.preventDefault();
    setError(null);
    try {
      setCheck(await api.checkOrder(order));
      await load();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  };

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <span className="eyebrow">Deterministic · fail-closed</span>
          <h1>Risk Center</h1>
          <p>
            The LLM never decides risk. Every order intent passes this deterministic engine, which denies on stale data, loss limits,
            concentration, leverage, duplicates or a closed execution gate. Only tickets it approves can be placed.
          </p>
        </div>
        {data && <Badge tone={data.kill_switch ? "red" : "green"}>{data.kill_switch ? "KILL SWITCH ON" : "Kill switch clear"}</Badge>}
      </header>

      {error && <Notice tone="error">{error}</Notice>}

      <div className="grid grid-2-1" style={{ alignItems: "start" }}>
        <div className="grid grid-2">
          <Card title="Execution gate" action={<Badge tone={data?.execution_gate.allow_order_submission ? "amber" : "gray"}>{data?.execution_gate.allow_order_submission ? "paper armed" : "closed"}</Badge>}>
            <Row label="Mode" value={<span className="mono">{data?.execution_gate.mode ?? "dry_run"}</span>} />
            <Row label="Order submission" value={<Badge tone={data?.execution_gate.allow_order_submission ? "red" : "green"}>{data?.execution_gate.allow_order_submission ? "enabled" : "disabled"}</Badge>} />
            <Row label="Human approval" value={data?.execution_gate.human_approval_required ? "required" : "not required"} />
            <Row
              label="Routing"
              value={<span className="small">Qoder Paper Execution Agent · approved tickets only</span>}
            />
            <Notice>
              Orders leave only as tickets this engine approved, claimed by the Qoder Paper Execution Agent and placed with moomoo
              sim_trade (paper). Real-money order tools are denied by Qoder tool policy. Trading ran Nov 17–27, 2026.
            </Notice>
          </Card>

          <Card title="Kill switch" action={<Badge tone={data?.kill_switch ? "red" : "gray"}>{data?.kill_switch ? "engaged" : "released"}</Badge>}>
            <p className="small muted" style={{ marginTop: 0 }}>
              The kill switch is checked before every evaluation and is stored in the database, not in memory — it survives restarts.
            </p>
            <div className="field" style={{ marginBottom: 12 }}>
              <label>Reason (recorded)</label>
              <input value={reason} onChange={(e) => setReason(e.target.value)} />
            </div>
            <div className="row">
              <button className="btn btn-danger" disabled={busy || data?.kill_switch} onClick={() => toggleKill(true)}>
                Engage
              </button>
              <button className="btn" disabled={busy || !data?.kill_switch} onClick={() => toggleKill(false)}>
                Release
              </button>
            </div>
            <p className="small muted" style={{ marginBottom: 0 }}>
              Both actions require the operator control token from the top-bar control chip.
            </p>
          </Card>
        </div>

        <div className="list-stack">
        <Card title="EOD liquidation">
          <Row label="Time (ET)" value={String(data?.eod_liquidation.time_et ?? "15:55")} />
          <Row label="Status" value={<span className="mono">{data?.eod_liquidation.status ?? "—"}</span>} />
          <p className="small muted" style={{ lineHeight: 1.6 }}>{data?.eod_liquidation.note}</p>
          <Row label="Reconciliation" value={<span className="mono">{data?.reconciliation.status ?? "—"}</span>} />
          <p className="small muted" style={{ lineHeight: 1.6 }}>{data?.reconciliation.note}</p>
        </Card>

        <Card title="Data watchdog" action={<span className="sub">read-only · local bars</span>}>
          <Row
            label="Status"
            value={
              <Badge tone={data?.data_watchdog.status === "ok" ? "green" : data?.data_watchdog.status === "stale" ? "amber" : "gray"}>
                {data?.data_watchdog.status ?? "not run"}
              </Badge>
            }
          />
          <Row label="Phase" value={<span className="mono">{data?.data_watchdog.phase ?? "—"}</span>} />
          <Row label="Stale / missing streams" value={`${data?.data_watchdog.stale_streams ?? 0} / ${data?.data_watchdog.missing_streams ?? 0}`} />
          <p className="small muted" style={{ lineHeight: 1.6 }}>{data?.data_watchdog.note}</p>
          {data?.data_watchdog.streams.length ? (
            <div className="list-stack">
              {data.data_watchdog.streams.slice(0, 6).map((stream) => (
                <div className="row small" key={`${stream.symbol}-${stream.timeframe}`} style={{ justifyContent: "space-between" }}>
                  <span className="mono">
                    {stream.symbol} · {stream.timeframe}
                  </span>
                  <span className={stream.status === "ok" ? "muted" : "neg"}>
                    {stream.status}
                    {stream.age_seconds !== undefined ? ` · ${Math.round(stream.age_seconds / 60)} min` : ""}
                  </span>
                </div>
              ))}
            </div>
          ) : null}
          <Notice>Intraday streams are judged only during regular hours; pre-open and closed markets are not flagged. No broker call is made.</Notice>
        </Card>
        </div>
      </div>

      <Card title="Hard limits" action={<span className="sub">applied to every intent</span>}>
        <div className="grid grid-3">
          {Object.entries(data?.limits ?? {}).map(([key, value]) => {
            const meta = LIMIT_LABELS[key];
            return (
              <div className="band-cell" key={key}>
                <span>{meta?.label ?? key.replaceAll("_", " ")}</span>
                <strong>{meta ? meta.format(value) : String(value)}</strong>
              </div>
            );
          })}
        </div>
      </Card>

      <div className="grid grid-2-1">
        <Card title="Order intent simulator" action={<span className="sub">evaluation only · no order is sent</span>}>
          <form onSubmit={submitOrder}>
            <div className="form-grid">
              <div className="field">
                <label>Symbol</label>
                <select value={order.symbol} onChange={(e) => setOrder({ ...order, symbol: e.target.value })}>
                  {["SPY", "QQQ", "IWM"].map((s) => (
                    <option key={s}>{s}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Side</label>
                <select value={order.side} onChange={(e) => setOrder({ ...order, side: e.target.value })}>
                  <option value="buy">buy</option>
                  <option value="sell">sell</option>
                </select>
              </div>
              <div className="field">
                <label>Quantity</label>
                <input type="number" min={1} value={order.qty} onChange={(e) => setOrder({ ...order, qty: Number(e.target.value) })} />
              </div>
              <div className="field">
                <label>Price</label>
                <input type="number" step="0.01" value={order.price} onChange={(e) => setOrder({ ...order, price: Number(e.target.value) })} />
              </div>
              <div className="field">
                <label>Mode</label>
                <select value={order.mode} onChange={(e) => setOrder({ ...order, mode: e.target.value })}>
                  <option value="shadow">shadow</option>
                  <option value="paper">paper</option>
                  <option value="backtest">backtest</option>
                  <option value="live">live</option>
                </select>
              </div>
              <div className="field">
                <label>Idempotency key</label>
                <input value={order.idempotency} onChange={(e) => setOrder({ ...order, idempotency: e.target.value })} />
              </div>
            </div>
            <div className="row" style={{ marginTop: 14 }}>
              <button className="btn btn-primary" type="submit">
                Evaluate intent
              </button>
              <span className="small muted">Try mode “live” to see the gate deny it.</span>
            </div>
          </form>

          {check && (
            <div style={{ marginTop: 16 }}>
              <div className="row-between">
                <Badge tone={check.allowed ? "green" : "red"}>{check.allowed ? "ALLOWED" : "DENIED"}</Badge>
                <span className="mono small muted">{check.checks.filter((c) => c.passed).length}/{check.checks.length} checks passed</span>
              </div>
              <div className="check-list" style={{ marginTop: 8 }}>
                {check.checks.map((c) => (
                  <div className="check-row" key={c.rule}>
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

        <Card title="Risk events" action={<span className="sub">{data?.events.length ?? 0} recorded</span>}>
          {data?.events.length ? (
            <div className="list-stack" style={{ maxHeight: 380, overflow: "auto" }}>
              {data.events.map((e) => (
                <div className="decision" key={e.id}>
                  <time>{tsDateTime(e.ts)}</time>
                  <div className="body">
                    <b>
                      <span className={e.severity === "critical" ? "neg" : "muted"}>{e.severity.toUpperCase()}</span> · {e.rule.replaceAll("_", " ")}
                    </b>
                    <span>{e.detail}</span>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <Empty title="No risk events">
              Denials and kill-switch changes are appended here with timestamps. Try the order intent simulator to record one.
            </Empty>
          )}
        </Card>
      </div>
    </div>
  );
}
