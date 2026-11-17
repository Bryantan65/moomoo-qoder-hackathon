import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api,
  type IntelligenceView,
  type Metrics,
  type RunDetail,
  type RunSummary,
  type StrategyADetail,
  type StrategyMeta,
} from "../api";
import { Badge, Card, Empty, LineChart, Notice, Row, Stat } from "../components";
import { compactMoney, money, num, pct, signedPct, tsDate, tsDateTime } from "../format";

const SYMBOLS = ["SPY", "QQQ", "IWM"];

function metricTone(value: number | null | undefined): "positive" | "negative" | "neutral" {
  if (value === null || value === undefined) return "neutral";
  return value > 0 ? "positive" : value < 0 ? "negative" : "neutral";
}

function RunsTable({
  runs,
  selected,
  onSelect,
}: {
  runs: RunSummary[];
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  if (!runs.length) return <Empty title="No runs for this selection">Run a backtest matrix to produce simulated results.</Empty>;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Created</th>
            <th>Symbol</th>
            <th>Mode</th>
            <th>State</th>
            <th className="num">Return</th>
            <th className="num">Sharpe</th>
            <th className="num">Max DD</th>
            <th className="num">Trades</th>
            <th className="num">Buy &amp; hold</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => (
            <tr key={run.id} style={selected === run.id ? { background: "rgba(79,195,247,0.06)" } : undefined}>
              <td className="mono">{tsDateTime(run.created_at)}</td>
              <td className="mono">{run.symbol}</td>
              <td className="mono">{String(run.config.mode ?? "")}</td>
              <td>
                {run.legacy ? (
                  <span title={run.superseded_reason ?? undefined}>
                    <Badge tone="amber">legacy v{run.engine_version ?? 1}</Badge>
                  </span>
                ) : run.validation ? (
                  <Badge tone="blue">validation</Badge>
                ) : (
                  <Badge tone="green">current</Badge>
                )}
              </td>
              <td className={`num ${(run.metrics.total_return ?? 0) >= 0 ? "pos" : "neg"}`}>{signedPct(run.metrics.total_return)}</td>
              <td className="num">{num(run.metrics.sharpe)}</td>
              <td className="num neg">{pct(run.metrics.max_drawdown)}</td>
              <td className="num">{run.metrics.trades ?? "—"}</td>
              <td className="num">{(run.metrics.buy_hold as Metrics | null | undefined)?.total_return !== undefined ? signedPct((run.metrics.buy_hold as Metrics).total_return) : "—"}</td>
              <td>
                <button className="linkish" onClick={() => onSelect(run.id)}>
                  inspect
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function tabFromHash(): string {
  const match = window.location.hash.match(/[?&]tab=([ABC])\b/);
  return match ? match[1] : "A";
}

export default function Strategies({ navigate }: { navigate: (route: string) => void }) {
  const [metas, setMetas] = useState<StrategyMeta[]>([]);
  const [tab, setTab] = useState(tabFromHash);
  const selectTab = (key: string) => {
    setTab(key);
    window.history.replaceState(null, "", `#/strategies?tab=${key}`);
  };
  const [symbol, setSymbol] = useState("SPY");
  const [detail, setDetail] = useState<StrategyADetail | null>(null);
  const [cDetail, setCDetail] = useState<StrategyADetail | null>(null);
  const [intel, setIntel] = useState<IntelligenceView | null>(null);
  const [mode, setMode] = useState<"long_short" | "long_only">("long_short");
  const [selectedRun, setSelectedRun] = useState<RunDetail | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadStrategy = useCallback(async (sym: string) => {
    try {
      const [list, a, c, intelligence] = await Promise.all([
        api.strategies(),
        api.strategyA(sym),
        api.strategyC(sym),
        api.intelligence(),
      ]);
      setMetas(list);
      setDetail(a);
      setCDetail(c);
      setIntel(intelligence);
      setSelectedRun(null);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }, []);

  useEffect(() => {
    void loadStrategy(symbol);
  }, [symbol, loadStrategy]);

  const meta = metas.find((m) => m.key === tab);

  const activeDetail = tab === "C" ? cDetail : detail;

  const runs = useMemo(() => {
    const all = activeDetail?.runs ?? [];
    return [...all].sort((a, b) => (a.created_at < b.created_at ? 1 : -1));
  }, [activeDetail]);

  const filteredRuns = useMemo(() => runs.filter((r) => String(r.config.mode) === mode), [runs, mode]);

  const snapshot = detail?.snapshot;
  const hasData = Boolean(activeDetail?.coverage && activeDetail.coverage.bars > 0);
  const cHasData = Boolean(cDetail?.coverage && cDetail.coverage.bars > 0);

  const comparison = useMemo(() => {
    const rows: {
      key: string;
      label: string;
      symbol: string;
      kind: "backtest" | "shadow";
      total_return: number | null | undefined;
      sharpe: number | null | undefined;
      max_drawdown: number | null | undefined;
      trades: number | null | undefined;
      buy_hold: number | null | undefined;
    }[] = [];
    for (const m of metas) {
      if (m.key !== "A" && m.key !== "C") continue;
      for (const run of m.latest_runs) {
        rows.push({
          key: m.key,
          label: `${m.key} · ${m.short}`,
          symbol: run.symbol,
          kind: "backtest",
          total_return: run.total_return,
          sharpe: run.sharpe,
          max_drawdown: run.max_drawdown,
          trades: run.trades,
          buy_hold: run.buy_hold,
        });
      }
      if (m.portfolio) {
        rows.push({
          key: m.key,
          label: `${m.key} · portfolio`,
          symbol: "SPY+QQQ+IWM",
          kind: "backtest",
          total_return: m.portfolio.total_return,
          sharpe: m.portfolio.sharpe,
          max_drawdown: m.portfolio.max_drawdown,
          trades: null,
          buy_hold: m.portfolio.buy_hold,
        });
      }
    }
    if (intel?.shadow) {
      rows.push({
        key: "B",
        label: "B · News Hunter",
        symbol: "shadow ledger",
        kind: "shadow",
        total_return: intel.shadow.metrics.total_return,
        sharpe: intel.shadow.metrics.sharpe,
        max_drawdown: intel.shadow.metrics.max_drawdown,
        trades: intel.shadow.metrics.trades,
        buy_hold: null,
      });
    }
    return rows;
  }, [metas, intel]);

  const runMatrix = async (symbols: string[]) => {
    setBusy(symbols.join(","));
    setError(null);
    try {
      if (tab === "C") {
        await api.runEnhanced(symbols, mode);
      } else {
        await api.runMatrix(symbols, [mode]);
      }
      await loadStrategy(symbol);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
    }
  };

  const openRun = async (id: string) => {
    try {
      setSelectedRun(await api.run(id));
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  };

  const equityPoints = (selectedRun?.equity ?? []).map((p) => ({ ts: p.ts, value: p.equity }));
  const costModel = selectedRun?.diagnostics.cost_model as { label?: string; slippage_per_share?: number } | undefined;
  const costLabel = costModel?.label
    ? `${costModel.label}`
    : "moomoo US retail fees + $0.001/sh slippage";

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <span className="eyebrow">Independent strategy evaluation</span>
          <h1>Strategies</h1>
          <p>
            Three separately scored strategies. A is the primary competition paper candidate; B and C stay in shadow until validated.
            Backtest output is simulated research and is never presented as paper-account performance.
          </p>
        </div>
        <div className="seg">
          {["A", "B", "C"].map((key) => (
            <button key={key} className={tab === key ? "active" : ""} onClick={() => selectTab(key)}>
              Strategy {key}
            </button>
          ))}
        </div>
      </header>

      {error && <Notice tone="error">{error}</Notice>}

      <Card
        title="Strategy comparison"
        action={<span className="sub">simulated only · backtest and shadow kept separate</span>}
      >
        {comparison.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Strategy</th>
                  <th>Window</th>
                  <th>Class</th>
                  <th className="num">Return</th>
                  <th className="num">Sharpe</th>
                  <th className="num">Max DD</th>
                  <th className="num">Trades</th>
                  <th className="num">Buy &amp; hold</th>
                </tr>
              </thead>
              <tbody>
                {comparison.map((row) => (
                  <tr key={`${row.key}-${row.label}-${row.symbol}`}>
                    <td>{row.label}</td>
                    <td className="mono">{row.symbol}</td>
                    <td>
                      <Badge tone={row.kind === "shadow" ? "blue" : "gray"}>{row.kind}</Badge>
                    </td>
                    <td className={`num ${(row.total_return ?? 0) >= 0 ? "pos" : "neg"}`}>{signedPct(row.total_return)}</td>
                    <td className="num">{num(row.sharpe)}</td>
                    <td className="num neg">{pct(row.max_drawdown)}</td>
                    <td className="num">{row.trades ?? "—"}</td>
                    <td className="num">{row.buy_hold === null || row.buy_hold === undefined ? "—" : signedPct(row.buy_hold)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="No strategy results yet">Run a backtest or refresh the news pipeline to populate the comparison.</Empty>
        )}
        <Notice>
          Backtest rows replay historical bars; the B row is a separate simulated shadow ledger gated by catalyst news. Neither is
          competition paper performance, and no row was tuned to beat another.
        </Notice>
      </Card>

      {tab === "A" && (
        <>
          <div className="grid grid-4">
            <Stat
              label="Latest return"
              value={signedPct(filteredRuns[0]?.metrics.total_return)}
              hint={filteredRuns[0] ? `${filteredRuns[0].symbol} · ${String(filteredRuns[0].config.mode)}` : "no run yet"}
              tone={metricTone(filteredRuns[0]?.metrics.total_return)}
            />
            <Stat label="Sharpe" value={num(filteredRuns[0]?.metrics.sharpe)} hint="daily returns · √252" />
            <Stat
              label="Max drawdown"
              value={pct(filteredRuns[0]?.metrics.max_drawdown)}
              hint="close-to-close equity"
              tone="negative"
            />
            <Stat label="Trades" value={filteredRuns[0]?.metrics.trades ?? "—"} hint={`exposure ${pct(filteredRuns[0]?.metrics.exposure)}`} />
          </div>

          <div className="row-between">
            <div className="seg">
              {SYMBOLS.map((sym) => (
                <button key={sym} className={symbol === sym ? "active" : ""} onClick={() => setSymbol(sym)}>
                  {sym}
                </button>
              ))}
            </div>
            <div className="row">
              <div className="seg">
                <button className={mode === "long_short" ? "active" : ""} onClick={() => setMode("long_short")}>
                  long / short
                </button>
                <button className={mode === "long_only" ? "active" : ""} onClick={() => setMode("long_only")}>
                  long only
                </button>
              </div>
              <button className="btn btn-primary" disabled={!hasData || busy !== null} onClick={() => runMatrix([symbol])}>
                {busy === symbol ? "Running…" : `Backtest ${symbol}`}
              </button>
              <button className="btn" disabled={!hasData || busy !== null} onClick={() => runMatrix(SYMBOLS)}>
                {busy === "SPY,QQQ,IWM" ? "Running matrix…" : "Run SPY + QQQ + IWM"}
              </button>
            </div>
          </div>

          <div className="grid grid-2-1">
            <Card
              title={`${symbol} band snapshot`}
              action={
                hasData ? (
                  <span className={`location ${snapshot?.location ?? ""}`}>{snapshot?.location?.replaceAll("_", " ") ?? "warming up"}</span>
                ) : (
                  <Badge tone="amber">no data</Badge>
                )
              }
            >
              {snapshot && snapshot.status === "ready" ? (
                <>
                  <div className="bandbar">
                    <div className="band-cell upper">
                      <span>Upper band</span>
                      <strong>{num(snapshot.band_upper)}</strong>
                    </div>
                    <div className="band-cell">
                      <span>VWAP</span>
                      <strong>{num(snapshot.vwap)}</strong>
                    </div>
                    <div className="band-cell">
                      <span>Close</span>
                      <strong>{num(snapshot.close)}</strong>
                    </div>
                    <div className="band-cell">
                      <span>Sigma</span>
                      <strong>{snapshot.sigma !== undefined ? `${(snapshot.sigma * 100).toFixed(3)}%` : "—"}</strong>
                    </div>
                    <div className="band-cell lower">
                      <span>Lower band</span>
                      <strong>{num(snapshot.band_lower)}</strong>
                    </div>
                  </div>
                  <div className="grid grid-3" style={{ marginTop: 14 }}>
                    <Row label="Session" value={snapshot.session ?? "—"} />
                    <Row label="Time of day" value={snapshot.tod ?? "—"} />
                    <Row label="Implied" value={<span className="mono">{snapshot.implied_signal?.toUpperCase()}</span>} />
                    <Row label="Long stop" value={num(snapshot.long_stop)} />
                    <Row label="Short stop" value={num(snapshot.short_stop)} />
                    <Row label="Bar" value={snapshot.ts ? tsDateTime(snapshot.ts) : "—"} />
                  </div>
                  <Notice>
                    Snapshot derived from stored 30-minute bars. It is a monitoring aid — order routing stays disabled.
                  </Notice>
                </>
              ) : snapshot?.status === "warming_up" ? (
                <Empty title="Warming up">
                  The 14-session band requires at least {snapshot.required_sessions ?? 14} complete prior sessions of 30-minute bars.
                </Empty>
              ) : (
                <>
                  <Empty title={`No ${symbol} bars ingested`}>
                    Import market data from the Overview page after authorizing the local moomoo CLI. Bands, VWAP and signals are computed
                    from real bars only.
                  </Empty>
                  <div className="bandbar" style={{ marginTop: 16, gridTemplateColumns: "repeat(3, minmax(0, 1fr))" }}>
                    <div className="band-cell">
                      <span>Entry</span>
                      <strong style={{ fontSize: 12 }}>close outside band</strong>
                    </div>
                    <div className="band-cell">
                      <span>Trailing stop</span>
                      <strong style={{ fontSize: 12 }}>band / VWAP</strong>
                    </div>
                    <div className="band-cell">
                      <span>Forced exit</span>
                      <strong style={{ fontSize: 12 }}>session close</strong>
                    </div>
                  </div>
                </>
              )}
            </Card>

            <Card title="Methodology" action={<Badge tone="blue">published rules</Badge>}>
              <p className="small muted" style={{ lineHeight: 1.65, marginTop: 0 }}>
                {meta?.methodology ?? detail?.methodology}
              </p>
              <Row label="Source" value={<span className="small">{meta?.source ?? "Zarattini, Aziz & Barbon (2025)"}</span>} />
              <Row label="Lookback" value="14 sessions" />
              <Row label="Evaluation" value="every 30 minutes" />
              <Row label="Exit" value="trailing band/VWAP stop · flat at close" />
              <Row label="Costs" value={<span className="small">{costLabel}</span>} />
              <Row label="Leverage" value="none (≤100% gross)" />
              {selectedRun && (
                <div style={{ marginTop: 12 }}>
                  <span className="stat-label">Approximations</span>
                  <ul className="small muted" style={{ margin: "6px 0 0", paddingLeft: 18, lineHeight: 1.7 }}>
                    {((selectedRun.diagnostics.approximations as string[] | undefined) ?? []).map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </div>
              )}
            </Card>
          </div>

          <Card
            title="Backtest runs"
            action={
              <span className="sub">
                {filteredRuns.length} {filteredRuns.length === 1 ? "run" : "runs"} · mode {mode.replaceAll("_", " ")}
              </span>
            }
          >
            <RunsTable runs={filteredRuns} selected={selectedRun?.id ?? null} onSelect={openRun} />
          </Card>

          {selectedRun && (
            <div className="grid grid-2-1">
              <Card
                title={`${selectedRun.symbol} equity — ${String(selectedRun.config.mode)}`}
                action={<span className="sub">{tsDate(selectedRun.data_from)} → {tsDate(selectedRun.data_to)}</span>}
              >
                <LineChart points={equityPoints} initial={100_000} formatValue={(v) => compactMoney(v)} />
                <div className="grid grid-4" style={{ marginTop: 12 }}>
                  <Row label="End equity" value={money(selectedRun.equity.at(-1)?.equity ?? null, 0)} />
                  <Row label="Fees" value={money(selectedRun.metrics.fees_paid ?? null, 0)} />
                  <Row label="Hit ratio" value={pct(selectedRun.metrics.hit_ratio, 1)} />
                  <Row label="Profit factor" value={num(selectedRun.metrics.profit_factor)} />
                </div>
              </Card>
              <Card title="Run diagnostics">
                <Row label="Run id" value={<span className="mono small">{selectedRun.id}</span>} />
                <Row label="Bars used" value={selectedRun.bars_used.toLocaleString()} />
                <Row label="Sessions" value={String(selectedRun.diagnostics.sessions ?? "—")} />
                <Row label="Warmup dropped" value={String(selectedRun.diagnostics.warmup_sessions_dropped ?? "—")} />
                <Row label="Exposure" value={pct(selectedRun.metrics.exposure)} />
                <Row label="CAGR" value={pct(selectedRun.metrics.cagr)} />
                <Row label="Ann. vol" value={pct(selectedRun.metrics.ann_vol as number | null | undefined)} />
              </Card>
            </div>
          )}

          {selectedRun && (
            <Card title="Simulated trades" action={<span className="sub">research output · not paper fills</span>}>
              {selectedRun.trades.length ? (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Side</th>
                        <th className="num">Qty</th>
                        <th>Entry</th>
                        <th className="num">Entry px</th>
                        <th>Exit</th>
                        <th className="num">Exit px</th>
                        <th className="num">P&amp;L</th>
                        <th className="num">Return</th>
                        <th>Exit reason</th>
                      </tr>
                    </thead>
                    <tbody>
                      {selectedRun.trades.map((t, i) => (
                        <tr key={`${t.entry_ts}-${i}`}>
                          <td>
                            <Badge tone={t.side === "long" ? "green" : "red"}>{t.side}</Badge>
                          </td>
                          <td className="num">{t.qty}</td>
                          <td className="mono">{tsDateTime(t.entry_ts)}</td>
                          <td className="num">{t.entry_price.toFixed(2)}</td>
                          <td className="mono">{tsDateTime(t.exit_ts)}</td>
                          <td className="num">{t.exit_price.toFixed(2)}</td>
                          <td className={`num ${t.pnl >= 0 ? "pos" : "neg"}`}>{money(t.pnl)}</td>
                          <td className={`num ${t.return_pct >= 0 ? "pos" : "neg"}`}>{signedPct(t.return_pct)}</td>
                          <td className="mono">{t.exit_reason.replaceAll("_", " ")}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <Empty title="No trades in this run">The bands never triggered, or the data window was too short.</Empty>
              )}
            </Card>
          )}
        </>
      )}

      {tab === "C" && meta && (
        <>
          <div className="grid grid-4">
            <Stat
              label="Latest enhanced return"
              value={signedPct(filteredRuns[0]?.metrics.total_return)}
              hint={filteredRuns[0] ? `${filteredRuns[0].symbol} · ${String(filteredRuns[0].config.mode)}` : "no run yet"}
              tone={metricTone(filteredRuns[0]?.metrics.total_return)}
            />
            <Stat label="Sharpe" value={num(filteredRuns[0]?.metrics.sharpe)} hint="daily returns · √252" />
            <Stat label="Max drawdown" value={pct(filteredRuns[0]?.metrics.max_drawdown)} hint="close-to-close equity" tone="negative" />
            <Stat
              label="Trades"
              value={filteredRuns[0]?.metrics.trades ?? "—"}
              hint={`exposure ${pct(filteredRuns[0]?.metrics.exposure)} · gates cut most bars`}
            />
          </div>

          <div className="row-between">
            <div className="seg">
              {SYMBOLS.map((sym) => (
                <button key={sym} className={symbol === sym ? "active" : ""} onClick={() => setSymbol(sym)}>
                  {sym}
                </button>
              ))}
            </div>
            <div className="row">
              <div className="seg">
                <button className={mode === "long_short" ? "active" : ""} onClick={() => setMode("long_short")}>
                  long / short
                </button>
                <button className={mode === "long_only" ? "active" : ""} onClick={() => setMode("long_only")}>
                  long only
                </button>
              </div>
              <button className="btn btn-primary" disabled={!cHasData || busy !== null} onClick={() => runMatrix([symbol])}>
                {busy === symbol ? "Running…" : `Enhanced ${symbol}`}
              </button>
              <button className="btn" disabled={!cHasData || busy !== null} onClick={() => runMatrix(SYMBOLS)}>
                {busy === "SPY,QQQ,IWM" ? "Running matrix…" : "Run enhanced matrix"}
              </button>
            </div>
          </div>

          <div className="grid grid-2-1">
            <Card title={`${symbol} band snapshot`} action={<span className="sub">shared with Strategy A</span>}>
              {cDetail?.snapshot && cDetail.snapshot.status === "ready" ? (
                <>
                  <div className="bandbar">
                    <div className="band-cell upper">
                      <span>Upper band</span>
                      <strong>{num(cDetail.snapshot.band_upper)}</strong>
                    </div>
                    <div className="band-cell">
                      <span>VWAP</span>
                      <strong>{num(cDetail.snapshot.vwap)}</strong>
                    </div>
                    <div className="band-cell">
                      <span>Close</span>
                      <strong>{num(cDetail.snapshot.close)}</strong>
                    </div>
                    <div className="band-cell lower">
                      <span>Lower band</span>
                      <strong>{num(cDetail.snapshot.band_lower)}</strong>
                    </div>
                  </div>
                  <Notice>
                    Bands, VWAP and exits are reused unchanged from Strategy A; C only adds confirmation gates before an entry.
                  </Notice>
                </>
              ) : (
                <Empty title="Warming up or no bars">Strategy C needs the same 14 complete prior sessions as Strategy A.</Empty>
              )}
            </Card>

            <Card title="Confirmation gates" action={<Badge tone="blue">deterministic</Badge>}>
              <Row label="Time-of-day relative volume" value={`≥ ${num(cDetail?.gates?.min_rel_volume ?? 1.5, 1)}×`} />
              <Row label="Volatility regime" value={`percentile ≥ ${pct(cDetail?.gates?.min_vol_rank ?? 0.6, 0)} of prior 60`} />
              <Row label="Breadth for long" value={`≥ ${pct(cDetail?.gates?.long_breadth ?? 0.66, 0)} above VWAP`} />
              <Row label="Breadth for short" value={`≤ ${pct(cDetail?.gates?.short_breadth ?? 0.34, 0)} above VWAP`} />
              <Row label="Breadth universe" value="SPY + QQQ + IWM (ETF proxy)" />
              <Notice tone="warn">
                Defaults were fixed before the first run and are not tuned per symbol. Gates cut exposure sharply; that
                trade-off is reported, not hidden.
              </Notice>
            </Card>
          </div>

          <Card title="Strategy C runs" action={<span className="sub">{filteredRuns.length} {filteredRuns.length === 1 ? "run" : "runs"} · mode {mode.replaceAll("_", " ")}</span>}>
            <RunsTable runs={filteredRuns} selected={selectedRun?.id ?? null} onSelect={openRun} />
          </Card>

          {selectedRun && (
            <div className="grid grid-2-1">
              <Card
                title={`${selectedRun.symbol} equity — ${String(selectedRun.config.mode)}`}
                action={<span className="sub">{tsDate(selectedRun.data_from)} → {tsDate(selectedRun.data_to)}</span>}
              >
                <LineChart points={equityPoints} initial={100_000} formatValue={(v) => compactMoney(v)} />
                <div className="grid grid-4" style={{ marginTop: 12 }}>
                  <Row label="End equity" value={money(selectedRun.equity.at(-1)?.equity ?? null, 0)} />
                  <Row label="Fees" value={money(selectedRun.metrics.fees_paid ?? null, 0)} />
                  <Row label="Hit ratio" value={pct(selectedRun.metrics.hit_ratio, 1)} />
                  <Row label="Profit factor" value={num(selectedRun.metrics.profit_factor)} />
                </div>
              </Card>
              <Card title="Run diagnostics">
                <Row label="Run id" value={<span className="mono small">{selectedRun.id}</span>} />
                <Row label="Bars used" value={selectedRun.bars_used.toLocaleString()} />
                <Row label="Sessions" value={String(selectedRun.diagnostics.sessions ?? "—")} />
                <Row label="Exposure" value={pct(selectedRun.metrics.exposure)} />
                <Row label="CAGR" value={pct(selectedRun.metrics.cagr)} />
                <Row label="Ann. vol" value={pct(selectedRun.metrics.ann_vol as number | null | undefined)} />
              </Card>
            </div>
          )}

          {selectedRun && (
            <Card title="Simulated trades" action={<span className="sub">research output · not paper fills</span>}>
              {selectedRun.trades.length ? (
                <div className="table-wrap" style={{ maxHeight: 360 }}>
                  <table>
                    <thead>
                      <tr>
                        <th>Side</th>
                        <th className="num">Qty</th>
                        <th>Entry</th>
                        <th className="num">Entry px</th>
                        <th>Exit</th>
                        <th className="num">Exit px</th>
                        <th className="num">P&amp;L</th>
                        <th>Exit reason</th>
                      </tr>
                    </thead>
                    <tbody>
                      {selectedRun.trades.map((t, i) => (
                        <tr key={`${t.entry_ts}-${i}`}>
                          <td>
                            <Badge tone={t.side === "long" ? "green" : "red"}>{t.side}</Badge>
                          </td>
                          <td className="num">{t.qty}</td>
                          <td className="mono">{tsDateTime(t.entry_ts)}</td>
                          <td className="num">{t.entry_price.toFixed(2)}</td>
                          <td className="mono">{tsDateTime(t.exit_ts)}</td>
                          <td className="num">{t.exit_price.toFixed(2)}</td>
                          <td className={`num ${t.pnl >= 0 ? "pos" : "neg"}`}>{money(t.pnl)}</td>
                          <td className="mono">{t.exit_reason.replaceAll("_", " ")}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <Empty title="No trades in this run">The gates or bands never aligned in this window.</Empty>
              )}
            </Card>
          )}
        </>
      )}

      {tab === "B" && meta && (
        <div className="grid grid-2-1">
          <Card
            title="AI News Hunter — shadow ledger"
            action={<Badge tone={intel?.status === "active_shadow" ? "green" : "gray"}>{(intel?.status ?? "unavailable").replaceAll("_", " ")}</Badge>}
          >
            {intel?.shadow ? (
              <>
                <div className="grid grid-4">
                  <Stat label="Shadow return" value={signedPct(intel.shadow.metrics.total_return)} hint="simulated capital" />
                  <Stat label="Sharpe" value={num(intel.shadow.metrics.sharpe)} hint="daily shadow equity" />
                  <Stat label="Trades" value={intel.shadow.metrics.trades ?? 0} hint="closed shadow trades" />
                  <Stat label="News considered" value={intel.news.filter((n) => (n.catalyst ?? "none") !== "none").length} hint="catalyst-classified" />
                </div>
                <Notice>{intel.shadow.note}</Notice>
                {intel.shadow.trades.length ? (
                  <div className="table-wrap" style={{ maxHeight: 260 }}>
                    <table>
                      <thead>
                        <tr>
                          <th>Symbol</th>
                          <th>Side</th>
                          <th className="num">Qty</th>
                          <th>Entry</th>
                          <th className="num">P&amp;L</th>
                        </tr>
                      </thead>
                      <tbody>
                        {intel.shadow.trades.slice(0, 40).map((trade, index) => (
                          <tr key={`${trade.symbol}-${trade.entry_ts}-${index}`}>
                            <td className="mono">{trade.symbol}</td>
                            <td>{trade.side}</td>
                            <td className="num">{num(trade.qty, 0)}</td>
                            <td className="small">{tsDateTime(trade.entry_ts)}</td>
                            <td className={`num ${(trade.pnl ?? 0) >= 0 ? "pos" : "neg"}`}>{money(trade.pnl)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <Empty title="Shadow ledger empty">
                    {intel.shadow.status === "no_news"
                      ? "No catalyst news was available, so no entry could be gated. The ledger stays empty by design."
                      : "Catalyst news existed but no price/volume confirmation occurred."}
                  </Empty>
                )}
              </>
            ) : (
              <Empty title="No shadow run yet">Open Market Intelligence and refresh the news pipeline to create the first shadow run.</Empty>
            )}
            <div style={{ marginTop: 14 }}>
              <button className="btn" onClick={() => navigate("intelligence")}>
                Open Market Intelligence →
              </button>
            </div>
          </Card>
          <Card title="Guardrails">
            <Row label="News items stored" value={intel?.news.length ?? 0} />
            <Row label="Watchlist names" value={intel?.watchlist.length ?? 0} />
            <Row label="Trading mode" value="shadow only" />
            <Row label="Orders placed" value="0" />
            <Row label="Capital allocated" value={money(0, 0)} />
            <Row label="News triggers trades" value={<Badge tone="red">never</Badge>} />
            <Notice tone="warn">
              Sentiment never triggers a trade. Promotion to paper requires evidence from the shadow ledger, not assumptions.
            </Notice>
          </Card>
        </div>
      )}
    </div>
  );
}
