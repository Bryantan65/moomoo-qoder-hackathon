import { useEffect, useState } from "react";
import { api, type JournalView } from "../api";
import { Badge, Card, Empty, Notice } from "../components";
import { money, signedPct, tsDateTime } from "../format";

type TabKey = "decisions" | "backtest" | "shadow" | "paper" | "broker" | "checks";

const TABS: { key: TabKey; label: string }[] = [
  { key: "decisions", label: "Decisions" },
  { key: "backtest", label: "Backtest trades" },
  { key: "shadow", label: "Shadow trades" },
  { key: "paper", label: "Paper orders" },
  { key: "broker", label: "Broker trades" },
  { key: "checks", label: "Account checks" },
];

export default function Journal() {
  const [data, setData] = useState<JournalView | null>(null);
  const [tab, setTab] = useState<TabKey>("decisions");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .journal()
      .then(setData)
      .catch((exc) => setError(exc instanceof Error ? exc.message : String(exc)));
  }, []);

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <span className="eyebrow">Complete audit trail</span>
          <h1>Trade Journal</h1>
          <p>
            Every decision, simulated fill, broker-confirmed trade and account check is appended server-side. Simulated backtest
            trades, engine paper orders and read-only broker observations each keep their own ledger so they can never be conflated.
          </p>
        </div>
        <Badge tone="blue">append-only records</Badge>
      </header>

      {error && <Notice tone="error">{error}</Notice>}

      <Notice tone="warn">
        {data?.note ??
          "Backtest trades are simulated research output. The competition paper account has placed no orders: execution routing is disabled pending explicit authorization."}
      </Notice>

      <div className="seg" style={{ alignSelf: "flex-start" }}>
        {TABS.map((t) => (
          <button key={t.key} className={tab === t.key ? "active" : ""} onClick={() => setTab(t.key)}>
            {t.label}
          </button>
        ))}
      </div>

      <Card>
        {tab === "decisions" && (
          data?.decisions.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Actor</th>
                    <th>Kind</th>
                    <th>Summary</th>
                  </tr>
                </thead>
                <tbody>
                  {data.decisions.map((d, i) => (
                    <tr key={`${d.ts}-${i}`}>
                      <td className="mono">{tsDateTime(d.ts)}</td>
                      <td className="mono small">{d.actor}</td>
                      <td className="mono small">{d.kind}</td>
                      <td className="small">{d.summary}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty title="No decisions logged">Risk checks, verifications and kill-switch changes appear here.</Empty>
          )
        )}

        {tab === "backtest" && (
          data?.backtest_trades.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Run</th>
                    <th>Symbol</th>
                    <th>Side</th>
                    <th className="num">Qty</th>
                    <th>Entry</th>
                    <th className="num">Entry px</th>
                    <th>Exit</th>
                    <th className="num">Exit px</th>
                    <th className="num">P&amp;L</th>
                    <th className="num">Return</th>
                    <th>Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {data.backtest_trades.map((t, i) => (
                    <tr key={`${t.run_id}-${t.entry_ts}-${i}`}>
                      <td className="mono small">{t.run_id?.replace("bt_", "")}</td>
                      <td className="mono">{t.run_symbol ?? t.symbol}</td>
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
                      <td className="mono small">{t.exit_reason.replaceAll("_", " ")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty title="No simulated trades">Run Strategy A backtests to populate this ledger.</Empty>
          )
        )}

        {tab === "shadow" && (
          data?.shadow_trades.length ? (
            <pre className="mono small">{JSON.stringify(data.shadow_trades, null, 2)}</pre>
          ) : (
            <Empty title="Shadow ledger empty">
              Strategies B and C have no signal engine yet, so no shadow candidates exist. Shadow fills would be recorded here separately
              from paper orders.
            </Empty>
          )
        )}

        {tab === "paper" && (
          data?.paper_orders.length ? (
            <>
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
                    {data.paper_orders.map((o) => (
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
                          <Badge tone={o.status === "filled" ? "green" : o.status === "rejected" || o.status === "failed" ? "red" : "gray"}>
                            {o.status.replaceAll("_", " ")}
                          </Badge>
                        </td>
                        <td className="mono small">{o.broker_order_id ?? "—"}</td>
                        <td className="small muted">{o.error ?? o.idempotency}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {data.paper_fills.length ? (
                <>
                  <p className="small muted" style={{ marginTop: 16 }}>
                    Broker-reported fills
                  </p>
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Time</th>
                          <th>Order key</th>
                          <th className="num">Qty</th>
                          <th className="num">Price</th>
                          <th className="num">Commission</th>
                        </tr>
                      </thead>
                      <tbody>
                        {data.paper_fills.map((f) => (
                          <tr key={f.id}>
                            <td className="mono">{tsDateTime(f.ts)}</td>
                            <td className="mono small">{f.idempotency}</td>
                            <td className="num">{f.qty}</td>
                            <td className="num">{money(f.price)}</td>
                            <td className="num">{money(f.commission)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              ) : null}
            </>
          ) : (
            <Empty title="No paper orders">
              The competition account has placed zero orders. Delivery stays disabled until you explicitly authorize it.
            </Empty>
          )
        )}

        {tab === "broker" && (
          data?.broker_orders.length ? (
            <>
              <Notice tone="warn">
                Broker-confirmed orders imported read-only from moomoo. These were supervised/manual (not routed by the automated
                execution engine), so they are stored separately from paper orders and never counted as engine fills.
                {data.broker_sync ? ` Last sync ${tsDateTime(data.broker_sync.ts)} (${data.broker_sync.status}).` : ""}
              </Notice>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Filled / updated</th>
                      <th>Broker id</th>
                      <th>Symbol</th>
                      <th>Side</th>
                      <th className="num">Qty</th>
                      <th className="num">Filled qty</th>
                      <th className="num">Avg fill</th>
                      <th>Status</th>
                      <th>Type</th>
                      <th>Remark</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.broker_orders.map((o) => (
                      <tr key={o.broker_order_id}>
                        <td className="mono">{tsDateTime(o.update_ts ?? o.create_ts)}</td>
                        <td className="mono small">{o.broker_order_id}</td>
                        <td className="mono">{o.symbol}</td>
                        <td>
                          <Badge tone={o.side === "buy" ? "green" : "red"}>{o.side}</Badge>
                        </td>
                        <td className="num">{o.qty}</td>
                        <td className="num">{o.cum_qty}</td>
                        <td className="num">{o.avg_fill_price !== null ? money(o.avg_fill_price) : "—"}</td>
                        <td>
                          <Badge tone={o.status === "filled" ? "green" : o.status === "failed" ? "red" : "gray"}>
                            {o.status.replaceAll("_", " ")}
                          </Badge>
                        </td>
                        <td className="mono small">{o.order_type}</td>
                        <td className="mono small">{o.remark || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="small muted" style={{ marginTop: 12 }}>
                Aggregate fills as reported by the simulation API (one row per order, cumulative quantity). Fees are not reported by the
                simulation API, so no fee is shown rather than an estimate.
              </p>
            </>
          ) : (
            <Empty title="No broker-observed orders">
              Sync the broker from the Execution Desk to import read-only order history for the competition account. Supervised trades
              appear here, separately from engine paper orders.
            </Empty>
          )
        )}

        {tab === "checks" && (
          data?.account_checks.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Account</th>
                    <th>Result</th>
                    <th>Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {data.account_checks.map((c, i) => (
                    <tr key={`${c.ts}-${i}`}>
                      <td className="mono">{tsDateTime(c.ts)}</td>
                      <td className="mono">{c.account_id}</td>
                      <td>{c.passed ? <Badge tone="green">passed</Badge> : <Badge tone="red">failed</Badge>}</td>
                      <td className="small muted">{c.detail || "all checks passed"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty title="No account checks">Verify the competition paper account from the Overview page.</Empty>
          )
        )}
      </Card>

      <div className="grid grid-3">
        <Card title="Provenance">
          <p className="small muted" style={{ lineHeight: 1.65, margin: 0 }}>
            Decisions come from the risk engine and desk operations. Backtest trades carry their run id and strategy config. Paper orders,
            when enabled, will record broker ids and raw responses.
          </p>
        </Card>
        <Card title="Immutability">
          <p className="small muted" style={{ lineHeight: 1.65, margin: 0 }}>
            Records are insert-only in normal operation; nothing on this page is editable from the UI. Corrections are new entries, not
            rewrites.
          </p>
        </Card>
        <Card title="Separation">
          <p className="small muted" style={{ lineHeight: 1.65, margin: 0 }}>
            Simulated strategy performance is never merged with the competition paper account P&amp;L. Each has its own ledger and its own
            labels.
          </p>
        </Card>
      </div>
    </div>
  );
}
