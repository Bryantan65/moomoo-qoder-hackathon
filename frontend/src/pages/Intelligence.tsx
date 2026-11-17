import { useCallback, useEffect, useState } from "react";
import { api, type IntelligenceRefreshResult, type IntelligenceView, type NewsItem } from "../api";
import { Badge, Card, Empty, Notice, Row, Stat } from "../components";
import { money, num, pct, relative, signedPct, tsDateTime } from "../format";

function catalystTone(catalyst: string | null | undefined): "green" | "red" | "amber" | "blue" | "gray" {
  if (!catalyst || catalyst === "none") return "gray";
  if (catalyst === "regulatory") return "red";
  if (catalyst === "earnings" || catalyst === "guidance") return "blue";
  if (catalyst === "mna" || catalyst === "analyst") return "green";
  return "amber";
}

function statusTone(status: string): "green" | "red" | "amber" | "blue" | "gray" {
  if (status === "active_shadow") return "green";
  if (status === "news_only" || status === "no_signals") return "amber";
  if (status === "unavailable") return "gray";
  return "blue";
}

function NewsLine({ item }: { item: NewsItem }) {
  const body = (
    <>
      <b>{item.headline}</b>
      <span>
        {item.source}
        {item.precision === "day" ? " · date only" : ""}
      </span>
    </>
  );
  return (
    <div className="decision">
      <time>{tsDateTime(item.ts)}</time>
      <div className="body">
        {item.url ? (
          <a
            href={item.url}
            target="_blank"
            rel="noreferrer"
            style={{ display: "flex", flexDirection: "column", gap: 2 }}
          >
            {body}
          </a>
        ) : (
          body
        )}
      </div>
      <div className="row" style={{ gap: 6 }}>
        <Badge tone={catalystTone(item.catalyst)}>{item.catalyst ?? "none"}</Badge>
        {item.confidence ? <span className="small muted">{pct(item.confidence, 0)}</span> : null}
        {item.sentiment ? (
          <span className={`small ${item.sentiment > 0 ? "pos" : "neg"}`}>{num(item.sentiment, 2)}</span>
        ) : null}
      </div>
    </div>
  );
}

export default function Intelligence() {
  const [data, setData] = useState<IntelligenceView | null>(null);
  const [refresh, setRefresh] = useState<IntelligenceRefreshResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await api.intelligence());
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const runRefresh = async () => {
    setBusy(true);
    setError(null);
    try {
      const result = await api.refreshIntelligence();
      setRefresh(result);
      setData(result.view);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  };

  const news = data?.news ?? [];
  const watch = data?.watchlist ?? [];
  const community = data?.community?.symbols ?? [];
  const alerts = data?.unusual_activity ?? [];
  const confirmations = data?.confirmations ?? [];
  const shadow = data?.shadow ?? null;
  const source = data?.source ?? null;
  const live = (data?.status ?? "unavailable") === "active_shadow";

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <span className="eyebrow">Strategy B · shadow only</span>
          <h1>AI News Hunter</h1>
          <p>
            Catalyst news builds a dynamic watchlist; entries and exits stay Strategy A price/volume rules. Sentiment is
            context and never triggers a trade. Simulated fills live in a separate shadow ledger — nothing here is a
            competition paper fill.
          </p>
        </div>
        <div className="row">
          <Badge tone={statusTone(data?.status ?? "unavailable")}>{(data?.status ?? "unavailable").replaceAll("_", " ")}</Badge>
          <button className="btn btn-primary" onClick={runRefresh} disabled={busy}>
            {busy ? "Collecting…" : "Refresh news"}
          </button>
        </div>
      </header>

      {error && <Notice tone="error">{error}</Notice>}
      {refresh?.collection.reason && <Notice tone="warn">{refresh.collection.reason}</Notice>}
      {refresh && !refresh.collection.reason && (
        <Notice>
          Collected {refresh.collection.fetched} headline(s), {refresh.collection.inserted} new
          {refresh.collection.sources?.length ? ` via ${refresh.collection.sources.join(" + ")}` : ""}. Community
          feeds: {refresh.community.filter((row) => row.status === "ok").length}/{refresh.community.length}. Discovery:{" "}
          {refresh.discovery.status}. Shadow run: {refresh.shadow?.status ?? "skipped"}.
        </Notice>
      )}

      <div className="grid grid-4">
        <Stat label="News items" value={news.length} hint={source?.ts ? `last pull ${relative(source.ts)}` : "no pull yet"} />
        <Stat label="Watchlist" value={watch.length} hint="catalyst names awaiting price confirmation" />
        <Stat
          label="Volume alerts"
          value={alerts.length}
          hint="time-of-day volume ≥ 2× prior 20 sessions"
          tone={alerts.length ? "warning" : "neutral"}
        />
        <Stat
          label="Shadow trades"
          value={shadow?.trades.length ?? 0}
          hint={shadow ? `run ${shadow.run_id.slice(-8)} · ${relative(shadow.created_at)}` : "no shadow run yet"}
          tone={(shadow?.metrics.total_return ?? 0) > 0 ? "positive" : (shadow?.metrics.total_return ?? 0) < 0 ? "negative" : "neutral"}
        />
      </div>

      <div className="grid grid-2-1">
        <Card
          title="News feed"
          action={<Badge tone="gray">{news.length} items · catalyst tagged</Badge>}
        >
          {news.length ? (
            <div className="list-stack" style={{ maxHeight: 420, overflowY: "auto" }}>
              {news.map((item) => (
                <NewsLine item={item} key={`${item.id}-${item.headline}`} />
              ))}
            </div>
          ) : (
            <Empty title="No news collected yet">
              {source?.collection.reason ??
                "Press “Refresh news” to pull the moomoo news-search skill feed. If the feed returns nothing the page says so instead of inventing headlines."}
            </Empty>
          )}
        </Card>

        <Card title="Source status">
          <Row label="Last pull" value={source ? relative(source.ts) : "never"} />
          <Row
            label="Collection"
            value={
              <Badge tone={source?.collection.status === "ok" ? "green" : source?.collection.status === "partial" ? "amber" : "gray"}>
                {source?.collection.status ?? "not run"}
              </Badge>
            }
          />
          <Row label="Symbols queried" value={source?.collection.symbols ?? 0} />
          <Row label="New this pull" value={source?.collection.inserted ?? 0} />
          <Row
            label="Sources"
            value={
              source?.collection.sources?.length ? (
                <span className="row" style={{ gap: 6 }}>
                  {source.collection.sources.map((label) => (
                    <Badge key={label} tone="blue">
                      {label}
                    </Badge>
                  ))}
                </span>
              ) : (
                "—"
              )
            }
          />
          <Row label="Discovery" value={<span className="mono">{source?.discovery.status ?? "not run"}</span>} />
          <Row label="Shadow run" value={<span className="mono">{source?.shadow_run?.slice(-8) ?? "—"}</span>} />
          {source && Object.keys(source.collection.errors).length > 0 && (
            <Notice tone="warn">
              {Object.entries(source.collection.errors)
                .slice(0, 3)
                .map(([symbol, detail]) => `${symbol}: ${detail}`)
                .join(" · ")}
            </Notice>
          )}
          {!source && (
            <Notice tone="warn">
              No collection attempt recorded yet. Press “Refresh news” to pull quotes and headlines from the read-only
              moomoo skill feeds.
            </Notice>
          )}
          <Notice>News is read-only. Research never calls a trade endpoint.</Notice>
        </Card>
      </div>

      <Card
        title="Community sentiment"
        action={
          <Badge tone="gray">
            {community.filter((row) => row.status === "ok").length}/{community.length} feeds · lexicon-scored
          </Badge>
        }
      >
        {community.length ? (
          <div className="grid grid-3">
            {community.map((row) => (
              <div className="check-row" key={row.symbol} style={{ alignItems: "flex-start" }}>
                <span className={`check-idx ${row.status === "ok" ? "check-ok" : "check-fail"}`}>{row.symbol}</span>
                <span className="check-body">
                  {row.status === "ok" ? (
                    <>
                      <b>
                        {row.posts} post(s) · {row.positive} pos / {row.negative} neg / {row.neutral} neutral
                      </b>
                      <span>
                        Mean score{" "}
                        <b className={(row.score ?? 0) > 0.05 ? "pos" : (row.score ?? 0) < -0.05 ? "neg" : ""}>
                          {num(row.score, 3)}
                        </b>
                        {row.samples?.[0]?.headline ? ` · latest: “${row.samples[0].headline.slice(0, 110)}”` : ""}
                      </span>
                    </>
                  ) : (
                    <>
                      <b>{row.status === "no_posts" ? "No community posts" : "Feed unavailable"}</b>
                      <span>
                        {row.error ??
                          "The moomoo comment-sentiment feed returned no posts for this symbol; nothing is inferred."}
                      </span>
                    </>
                  )}
                </span>
              </div>
            ))}
          </div>
        ) : (
          <Empty title="No sentiment pull yet">
            Press “Refresh news” to score community posts from the public moomoo comment-sentiment skill feed. It needs
            no OAuth scope and never reads an account.
          </Empty>
        )}
        <Notice tone="warn">
          Sentiment is deterministic lexicon scoring of public posts — context only, never a trade trigger.
        </Notice>
      </Card>

      <div className="grid grid-2-1">
        <Card title="Dynamic watchlist" action={<Badge tone="gray">{watch.length} active</Badge>}>
          {watch.length ? (
            <div className="table-wrap" style={{ maxHeight: 280 }}>
              <table>
                <thead>
                  <tr>
                    <th>Symbol</th>
                    <th>Catalyst reason</th>
                    <th className="num">Conf.</th>
                    <th>Updated</th>
                  </tr>
                </thead>
                <tbody>
                  {watch.map((row) => (
                    <tr key={row.id}>
                      <td className="mono">{row.symbol}</td>
                      <td className="small">{row.reason}</td>
                      <td className="num">{pct(row.confidence, 0)}</td>
                      <td className="small muted">{relative(row.updated_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty title="Watchlist empty">
              Names are promoted only from catalyst-classified headlines with confidence ≥ 50% and expire after five
              days. A watchlist name still needs a price/volume breakout before anything is simulated.
            </Empty>
          )}
        </Card>

        <Card title="Price confirmation" action={<span className="sub">Strategy A bands</span>}>
          <div className="list-stack">
            {confirmations.map((row) => (
              <div className="check-row" key={row.symbol}>
                <span className={`check-idx ${row.state === "long" || row.state === "short" ? "check-ok" : "check-fail"}`}>
                  {row.symbol}
                </span>
                <span className="check-body">
                  <b>
                    {row.state === "long"
                      ? "close above upper band"
                      : row.state === "short"
                        ? "close below lower band"
                        : row.state === "none"
                          ? "inside the band"
                          : row.state.replaceAll("_", " ")}
                  </b>
                  <span>
                    {row.close !== undefined
                      ? `close ${num(row.close)} · band ${num(row.band_lower)}–${num(row.band_upper)}${
                          row.is_session_close ? " · 16:00 close, entry only on the next session" : ""
                        }`
                      : row.detail}
                  </span>
                </span>
                <Badge tone={row.state === "long" ? "green" : row.state === "short" ? "red" : "gray"}>{row.state}</Badge>
              </div>
            ))}
            {!confirmations.length && (
              <Empty title="No bars to confirm against">Import 30m bars for the universe first.</Empty>
            )}
          </div>
        </Card>
      </div>

      <Card
        title="Unusual activity"
        action={<Badge tone={alerts.length ? "amber" : "gray"}>{alerts.length} alert(s)</Badge>}
      >
        {alerts.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>As of</th>
                  <th className="num">Volume</th>
                  <th className="num">20-session median</th>
                  <th className="num">Ratio</th>
                  <th className="num">Day move</th>
                </tr>
              </thead>
              <tbody>
                {alerts.map((alert) => (
                  <tr key={alert.symbol}>
                    <td className="mono">{alert.symbol}</td>
                    <td>{tsDateTime(alert.ts)}</td>
                    <td className="num">{alert.volume.toLocaleString()}</td>
                    <td className="num">{alert.median_volume.toLocaleString()}</td>
                    <td className="num">{num(alert.ratio, 2)}×</td>
                    <td className={`num ${(alert.price_change_pct ?? 0) >= 0 ? "pos" : "neg"}`}>
                      {signedPct(alert.price_change_pct)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="No volume spike in the imported bars">
            Time-of-day volume is compared with the same cumulative bar across the prior 20 sessions. Nothing crosses
            the 2× threshold right now; no market-wide options or block-print feed is connected.
          </Empty>
        )}
      </Card>

      <Card
        title="Shadow ledger"
        action={shadow ? <Badge tone="blue">simulated · {shadow.status.replaceAll("_", " ")}</Badge> : <Badge tone="gray">empty</Badge>}
      >
        {shadow ? (
          <>
            <div className="grid grid-4">
              <Stat label="Shadow return" value={signedPct(shadow.metrics.total_return)} hint={`on ${money(shadow.metrics.capital, 0)} simulated`} />
              <Stat label="Sharpe" value={num(shadow.metrics.sharpe, 2)} hint="daily shadow equity" />
              <Stat label="Hit ratio" value={pct(shadow.metrics.hit_ratio, 0)} hint={`${shadow.metrics.trades ?? 0} closed trade(s)`} />
              <Stat label="Fees paid" value={money(shadow.metrics.fees_paid, 2)} hint="commission + slippage model" />
            </div>
            <Notice>{shadow.note}</Notice>
            {shadow.trades.length ? (
              <div className="table-wrap" style={{ maxHeight: 320 }}>
                <table>
                  <thead>
                    <tr>
                      <th>Symbol</th>
                      <th>Side</th>
                      <th className="num">Qty</th>
                      <th>Entry</th>
                      <th>Exit</th>
                      <th className="num">P&amp;L</th>
                      <th>Exit reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shadow.trades.map((trade, index) => (
                      <tr key={trade.id ?? `${trade.symbol}-${trade.entry_ts}-${index}`}>
                        <td className="mono">{trade.symbol}</td>
                        <td className="small">{trade.side}</td>
                        <td className="num">{num(trade.qty, 0)}</td>
                        <td className="small">
                          {tsDateTime(trade.entry_ts)} · {num(trade.entry_price)}
                        </td>
                        <td className="small">
                          {trade.exit_ts ? `${tsDateTime(trade.exit_ts)} · ${num(trade.exit_price)}` : "open"}
                        </td>
                        <td className={`num ${(trade.pnl ?? 0) >= 0 ? "pos" : "neg"}`}>{money(trade.pnl, 2)}</td>
                        <td className="small muted">{trade.reason ?? trade.exit_reason ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty title="Ledger empty">
                The replay found catalyst news but no price/volume confirmation, so it deliberately recorded no trades.
              </Empty>
            )}
          </>
        ) : (
          <Empty title="No shadow run yet">
            Press “Refresh news” to collect catalysts and replay Strategy A rules behind a catalyst gate. Without
            authenticated news the replay has nothing to gate on and stays empty.
          </Empty>
        )}
        <Notice tone="warn">
          Shadow results are simulated and kept apart from competition paper performance. No order was placed, modified
          or cancelled.
        </Notice>
      </Card>

      <div className="grid grid-2-1">
        <Card title="Planned intelligence pipeline">
          <div className="list-stack">
            {[
              ["1", "Ingest", "Authoritative moomoo headlines keyed to the symbol universe."],
              ["2", "Classify", "Deterministic catalyst lexicon and sentiment context — no LLM trade authority."],
              ["3", "Watchlist", "Promote names with catalyst confidence ≥ 50%, five-day expiry."],
              ["4", "Confirm", "Only a close outside the Strategy A band can create a shadow entry."],
              ["5", "Shadow", "Simulated next-open fill, paper costs, forced flat into the close."],
            ].map(([step, title, body]) => (
              <div className="check-row" key={step}>
                <span className={`check-idx ${live ? "check-ok" : "check-fail"}`}>{step}</span>
                <span className="check-body">
                  <b>{title}</b>
                  <span>{body}</span>
                </span>
              </div>
            ))}
          </div>
          <Notice>{data?.note ?? "Strategy B has no data yet."}</Notice>
        </Card>

        <Card title="Guardrails">
          <Row label="News → trade" value={<Badge tone="gray">never direct</Badge>} />
          <Row label="Research agents" value={<Badge tone="gray">no execution</Badge>} />
          <Row label="Capital allocated" value={money(0, 0)} />
          <Row label="Orders placed" value="0" />
          <Row label="Authority" value="deterministic risk gate" />
          <Notice tone="warn">
            Sentiment never triggers a trade. Empty means empty — no headline, fill or timestamp is synthesized.
          </Notice>
        </Card>
      </div>
    </div>
  );
}
