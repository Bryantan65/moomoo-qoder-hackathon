import { useCallback, useEffect, useState } from "react";
import {
  api,
  type AccountVerifyResult,
  type Health,
  type ImportResult,
  type Overview as OverviewData,
  type StrategyMeta,
} from "../api";
import { Badge, Card, Empty, LineChart, Notice, Row, Stat } from "../components";
import { compactMoney, money, pct, relative, signedPct, tsDateTime } from "../format";

export default function Overview({ navigate }: { navigate: (route: string) => void }) {
  const [data, setData] = useState<OverviewData | null>(null);
  const [strategies, setStrategies] = useState<StrategyMeta[]>([]);
  const [health, setHealth] = useState<Health | null>(null);
  const [verify, setVerify] = useState<AccountVerifyResult | null>(null);
  const [imports, setImports] = useState<ImportResult[] | null>(null);
  const [syncNote, setSyncNote] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [overview, metas, h] = await Promise.all([api.overview(), api.strategies(), api.health()]);
      setData(overview);
      setStrategies(metas);
      setHealth(h);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(load, 30_000);
    return () => window.clearInterval(timer);
  }, [load]);

  const runVerify = async () => {
    setBusy("verify");
    setError(null);
    try {
      setVerify(await api.accountVerify());
      await load();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
    }
  };

  const runImport = async () => {
    setBusy("import");
    setError(null);
    try {
      const result = await api.importData();
      setImports(result.results);
      await load();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
    }
  };

  const runBrokerSync = async () => {
    setBusy("broker");
    setError(null);
    setSyncNote(null);
    try {
      const result = await api.brokerSync();
      const recon = result.reconciliation;
      setSyncNote(
        `${result.orders.seen} broker order(s) observed, ${result.orders.new} new · ${result.fills.seen} fill(s) · ` +
          `account ${result.snapshot}${recon ? ` · reconciliation ${recon.status}` : ""}` +
          (result.errors.length ? ` · errors: ${result.errors.join("; ")}` : ""),
      );
      await load();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
    }
  };

  const curve = (data?.equity_curve ?? []).map((p) => ({ ts: Math.round(new Date(p.ts).getTime() / 1000), value: p.equity }));
  const loggedIn = Boolean(health?.moomoo_cli.logged_in);
  const dataReady = Boolean(health?.latest_bar);
  const brokerVerified = data?.account.source === "moomoo-broker-sync";

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <span className="eyebrow">Competition paper desk</span>
          <h1>Desk Overview</h1>
          <p>
            Moomoo × Qoder AI Trading Agent Challenge · account <span className="mono">{data?.account.account_id ?? "5829922"}</span> · paper only.
            Strategy results shown as backtests are simulations and never mixed with account performance.
          </p>
        </div>
        <div className="row">
          <Badge tone={data?.kill_switch ? "red" : "green"}>{data?.kill_switch ? "Kill switch on" : "Kill switch clear"}</Badge>
          <Badge tone="blue">Paper trading ended Nov 27</Badge>
        </div>
      </header>

      {error && <Notice tone="error">{error}</Notice>}

      <div className="grid grid-4">
        <Stat
          label="Paper equity"
          value={money(data?.account.total_asset)}
          hint={
            data?.account.as_of
              ? `${brokerVerified ? "broker-verified, read-only · " : "snapshot "}${relative(data.account.as_of)}`
              : (data?.account.reason ?? "no account snapshot yet")
          }
        />
        <Stat
          label="Cumulative P&L"
          value={data?.pnl.cumulative !== null && data?.pnl.cumulative !== undefined ? money(data.pnl.cumulative) : "—"}
          hint={data?.pnl.cumulative_pct !== null && data?.pnl.cumulative_pct !== undefined ? signedPct(data.pnl.cumulative_pct) : "vs US$100,000 start"}
          tone={(data?.pnl.cumulative ?? 0) > 0 ? "positive" : (data?.pnl.cumulative ?? 0) < 0 ? "negative" : "neutral"}
        />
        <Stat
          label="Drawdown from peak"
          value={data?.pnl.drawdown !== null && data?.pnl.drawdown !== undefined ? pct(data.pnl.drawdown) : "—"}
          hint="halt new risk beyond 15%"
          tone={(data?.pnl.drawdown ?? 0) < 0 ? "negative" : "neutral"}
        />
        <Stat
          label="Open risk alerts"
          value={data?.open_risk_events ?? 0}
          hint={`${data?.agent_health.failed ?? 0} failed session(s)`}
          tone={(data?.open_risk_events ?? 0) > 0 ? "warning" : "neutral"}
        />
      </div>

      <div className="grid grid-2-1">
        <Card
          title="Account equity"
          action={<span className="sub">{brokerVerified ? "broker-verified · read-only" : "paper snapshots only"}</span>}
        >
          {curve.length > 1 ? (
            <LineChart points={curve} initial={100_000} formatValue={(v) => compactMoney(v)} />
          ) : (
            <Empty title={brokerVerified ? "One broker snapshot captured" : "No equity history yet"}>
              {brokerVerified
                ? "The chart grows as new broker observations differ from the last one. Repeated syncs never duplicate a point."
                : "Sync the broker account read-only (funds, positions and orders) to capture a verified equity point. Values chart from real moomoo data only — nothing is estimated."}
            </Empty>
          )}
          <div className="row" style={{ marginTop: 14 }}>
            <button className="btn btn-primary" onClick={runVerify} disabled={busy !== null}>
              {busy === "verify" ? "Verifying…" : "Verify competition account"}
            </button>
            <button className="btn" onClick={runBrokerSync} disabled={busy !== null}>
              {busy === "broker" ? "Syncing broker…" : "Sync broker (read-only)"}
            </button>
            <button className="btn" onClick={runImport} disabled={busy !== null}>
              {busy === "import" ? "Importing…" : "Import market data"}
            </button>
            <span className="small muted">{loggedIn ? "moomoo CLI linked" : "moomoo CLI not authenticated"}</span>
          </div>
          {syncNote && (
            <p className="small muted" style={{ marginTop: 10 }}>
              {syncNote}
            </p>
          )}
          {verify && (
            <div className="check-list" style={{ marginTop: 14 }}>
              {verify.checks.map((c) => (
                <div className="check-row" key={c.rule}>
                  <span className={`check-idx ${c.passed ? "check-ok" : "check-fail"}`}>{c.passed ? "OK" : "X"}</span>
                  <span className="check-body">
                    <b>{c.rule.replaceAll("_", " ")}</b>
                    <span>{c.detail}</span>
                  </span>
                </div>
              ))}
            </div>
          )}
          {imports && (
            <div style={{ marginTop: 14 }}>
              <table>
                <thead>
                  <tr>
                    <th>Symbol</th>
                    <th className="num">Daily</th>
                    <th className="num">30m</th>
                    <th>Result</th>
                  </tr>
                </thead>
                <tbody>
                  {imports.map((r) => (
                    <tr key={r.symbol}>
                      <td className="mono">{r.symbol}</td>
                      <td className="num">{r.daily_rows ?? "—"}</td>
                      <td className="num">{r.intraday_rows ?? "—"}</td>
                      <td className={r.status === "ok" ? "pos" : "neg"}>{r.status === "ok" ? "imported" : r.error?.slice(0, 120) ?? "failed"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="bandbar" style={{ marginTop: 16, gridTemplateColumns: "repeat(5, minmax(0, 1fr))" }}>
            {[
              ["01", "Verify account", "competition 5829922"],
              ["02", "Import bars", "1d + 30m history"],
              ["03", "Backtest", "simulation only"],
              ["04", "Shadow", "no capital"],
              ["05", "Paper", "locked · approval"],
            ].map(([step, title, hint]) => (
              <div className="band-cell" key={step}>
                <span>{step}</span>
                <strong style={{ fontSize: 12 }}>{title}</strong>
                <span style={{ textTransform: "none", letterSpacing: 0 }}>{hint}</span>
              </div>
            ))}
          </div>
        </Card>

        <Card title="Desk state">
          <Row label="Account" value={data?.account.label || "—"} />
          <Row label="Account ID" value={<span className="mono">{data?.account.account_id ?? "—"}</span>} />
          <Row label="Buying power" value={money(data?.account.buying_power, 0)} />
          <Row label="Cash" value={money(data?.account.cash, 0)} />
          <Row label="Positions value" value={money(data?.account.market_value, 0)} />
          <Row
            label="Equity source"
            value={brokerVerified ? <Badge tone="green">broker sync · read-only</Badge> : <span className="small muted">account snapshot</span>}
          />
          <Row label="Latest bar" value={health?.latest_bar ? relative(health.latest_bar) : "none ingested"} />
          <Row label="Execution mode" value={<span className="mono">{health?.execution.mode ?? "dry_run"}</span>} />
          <Row label="Order routing" value={<span className="small">risk-approved tickets → Qoder Execution Agent (paper)</span>} />
          <div style={{ marginTop: 14 }}>
            {dataReady ? (
              <Notice>The pipeline has bar data. Backtests can run from the Strategies page.</Notice>
            ) : (
              <Notice tone="warn">
                Market data is not ingested yet. The local moomoo CLI session must be authorized before SPY/QQQ/IWM history can be
                imported. All strategy screens will state this explicitly.
              </Notice>
            )}
          </div>
        </Card>
      </div>

      <Card title="Data coverage" action={<span className="sub">history-kline · America/New_York sessions</span>}>
        {health ? (
          <div className="table-wrap" style={{ maxHeight: 260 }}>
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Timeframe</th>
                  <th className="num">Bars</th>
                  <th>From</th>
                  <th>To</th>
                  <th>State</th>
                </tr>
              </thead>
              <tbody>
                {health.coverage.map((row) => (
                  <tr key={`${row.symbol}-${row.timeframe}`}>
                    <td className="mono">{row.symbol}</td>
                    <td className="mono">{row.timeframe}</td>
                    <td className="num">{row.bars.toLocaleString()}</td>
                    <td className="mono">{row.from ? tsDateTime(row.from) : "—"}</td>
                    <td className="mono">{row.to ? tsDateTime(row.to) : "—"}</td>
                    <td>
                      {row.bars > 0 ? <Badge tone="green">ready</Badge> : <Badge tone="amber">missing</Badge>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="Coverage unavailable">The backend has not answered yet.</Empty>
        )}
      </Card>

      <div className="grid grid-3">
        {(strategies.length ? strategies : []).map((s) => (
          <Card key={s.key} title={`${s.key} · ${s.short}`} action={<Badge tone={s.status === "BACKTEST" ? "blue" : "gray"}>{s.status.replaceAll("_", " ")}</Badge>}>
            <p className="small muted" style={{ margin: "0 0 12px", lineHeight: 1.6 }}>{s.description}</p>
            {s.latest_runs.length ? (
              <table>
                <thead>
                  <tr>
                    <th>Symbol</th>
                    <th>Mode</th>
                    <th className="num">Return</th>
                    <th className="num">Sharpe</th>
                  </tr>
                </thead>
                <tbody>
                  {s.latest_runs.map((r) => (
                    <tr key={`${r.symbol}-${r.run_id}`}>
                      <td className="mono">{r.symbol}</td>
                      <td className="small muted">{r.mode?.replaceAll("_", " ") ?? "—"}</td>
                      <td className={`num ${(r.total_return ?? 0) >= 0 ? "pos" : "neg"}`}>{signedPct(r.total_return)}</td>
                      <td className="num">{r.sharpe?.toFixed(2) ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <div className="small muted">{s.key === "A" ? "No backtests executed yet." : "No signal engine implemented yet."}</div>
            )}
            <div style={{ marginTop: 12 }}>
              <button className="linkish" onClick={() => navigate("strategies")}>
                Open strategy →
              </button>
            </div>
          </Card>
        ))}
        {!strategies.length && (
          <Card>
            <Empty title="Strategy registry unavailable">Waiting for the backend.</Empty>
          </Card>
        )}
      </div>

      <Card title="Recent decisions" action={<button className="linkish" onClick={() => navigate("journal")}>Full journal →</button>}>
        {data?.recent_decisions.length ? (
          <div className="list-stack">
            {data.recent_decisions.map((d, i) => (
              <div className="decision" key={`${d.ts}-${i}`}>
                <time>{tsDateTime(d.ts)}</time>
                <div className="body">
                  <b>
                    {d.actor} · {d.kind}
                  </b>
                  <span>{d.summary}</span>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <Empty title="No decisions logged yet">
            Every risk evaluation, account verification and strategy action is appended to the decision journal once it happens.
          </Empty>
        )}
      </Card>
    </div>
  );
}
