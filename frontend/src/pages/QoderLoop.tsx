import { useEffect, useState } from "react";
import { api, type DreamView, type QoderLearningView, type QoderRunsView } from "../api";
import { Badge, Card, Empty, Notice, Stat } from "../components";
import { relative, tsDateTime } from "../format";

const STATUS_TONE: Record<string, "green" | "red" | "amber" | "blue" | "gray"> = {
  approved: "green",
  approved_for_build: "green",
  rejected: "red",
  pending: "amber",
  reverted: "gray",
};

const money = (x: number) => (x >= 0 ? `+$${x.toLocaleString(undefined, { maximumFractionDigits: 0 })}` : `-$${Math.abs(x).toLocaleString(undefined, { maximumFractionDigits: 0 })}`);

export default function QoderLoop() {
  const [runs, setRuns] = useState<QoderRunsView | null>(null);
  const [learning, setLearning] = useState<QoderLearningView | null>(null);
  const [dream, setDream] = useState<DreamView | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const fail = (exc: unknown) => setError(exc instanceof Error ? exc.message : String(exc));
    api.qoderRuns().then(setRuns).catch(fail);
    api.qoderLearning().then(setLearning).catch(fail);
    api.dream().then(setDream).catch(fail);
  }, []);

  const exits = (dream?.exits ?? []).filter((e) => e.kind === "exit");

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <span className="eyebrow">Qoder Cloud Agents</span>
          <h1>Qoder Loop</h1>
          <p>
            Every Qoder agent session the desk has run, what it cost, and how the desk learns: an outcome is scored, the Desk
            Advisor proposes a lesson, the owner approves it, and the next agent run cites it from Qoder memory. A nightly
            dream replays recent decisions as what-ifs. Agents never change a limit or place an order on their own.
          </p>
        </div>
        <Badge tone={runs?.last_sync?.status === "ok" ? "green" : "gray"}>
          {runs?.last_sync ? `ledger synced ${relative(runs.last_sync.at)}` : "ledger not synced yet"}
        </Badge>
      </header>

      {error && <Notice tone="error">{error}</Notice>}

      <div className="grid grid-3">
        <Stat label="Qoder sessions" value={runs ? runs.totals.runs.toLocaleString() : "…"} hint={runs?.source} />
        <Stat label="Credits used" value={runs ? runs.totals.credits.toLocaleString(undefined, { maximumFractionDigits: 0 }) : "…"} hint="from each session's usage record" />
        <Stat label="Lessons learned" value={learning ? learning.lessons.length : "…"} hint="owner-approved, stored in Qoder memory" />
      </div>

      <div className="grid grid-2" style={{ alignItems: "start" }}>
        <Card title="Agents by run count and cost">
          {runs?.by_agent.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Agent</th>
                    <th>Role</th>
                    <th className="num">Runs</th>
                    <th className="num">Scheduled</th>
                    <th className="num">Credits</th>
                    <th>Last run</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.by_agent.map((a) => (
                    <tr key={a.agent}>
                      <td>{a.agent}</td>
                      <td className="muted">{a.role}</td>
                      <td className="num">{a.runs}</td>
                      <td className="num">{a.scheduled}</td>
                      <td className="num">{a.credits.toFixed(1)}</td>
                      <td className="muted">{relative(a.last_run)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty title="No Qoder sessions recorded yet">The ledger timer pulls sessions hourly on trading days.</Empty>
          )}
        </Card>

        <Card title="Latest sessions">
          {runs?.recent.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Started</th>
                    <th>Agent</th>
                    <th>Run</th>
                    <th className="num">Credits</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.recent.slice(0, 14).map((r) => (
                    <tr key={r.id}>
                      <td className="mono small">{tsDateTime(r.started_at)}</td>
                      <td>{r.agent_name ?? r.agent}{r.agent_version != null ? <span className="muted"> v{r.agent_version}</span> : null}</td>
                      <td className="small muted">{r.summary}</td>
                      <td className="num">{r.credits != null ? r.credits.toFixed(1) : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty title="No sessions yet" />
          )}
        </Card>
      </div>

      <Card title="The learning loop: outcome → lesson → owner approval → memory → next run">
        {learning?.lessons.length ? (
          learning.lessons.map((l) => (
            <div key={l.id} style={{ borderLeft: "3px solid var(--accent, #4a7)", paddingLeft: 14, marginBottom: 18 }}>
              {l.recommendation && (
                <p className="small muted" style={{ margin: "0 0 6px" }}>
                  Advisor recommendation #{l.recommendation.id} · {tsDateTime(l.recommendation.received_at)} ·{" "}
                  <Badge tone={STATUS_TONE[l.recommendation.status] ?? "gray"}>{l.recommendation.status.replaceAll("_", " ")}</Badge>{" "}
                  by owner {l.recommendation.decided_at ? tsDateTime(l.recommendation.decided_at) : ""}
                </p>
              )}
              <strong>Lesson {l.id}</strong>
              <p style={{ margin: "4px 0" }}>{l.text}</p>
              {l.recommendation?.evidence.length ? (
                <ul className="small muted" style={{ margin: "4px 0 0 18px" }}>
                  {l.recommendation.evidence.map((e, i) => (
                    <li key={i}>
                      {e.metric}: {e.value} (n={e.n}, {e.source})
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ))
        ) : (
          <Empty title="No approved lessons yet" />
        )}
        {learning?.memory_citations.length ? (
          <>
            <h3 style={{ marginTop: 8 }}>Agent runs that cite memory</h3>
            {learning.memory_citations.map((c) => (
              <p key={`${c.role}-${c.session_date}`} className="small" style={{ margin: "6px 0" }}>
                <span className="mono">{c.session_date}</span> <Badge tone="blue">{c.role}</Badge> {c.lines.join(" · ")}
              </p>
            ))}
          </>
        ) : null}
      </Card>

      <div className="grid grid-2" style={{ alignItems: "start" }}>
        <Card title="Owner decisions on Advisor recommendations">
          {learning?.decisions.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>#</th>
                    <th>Kind</th>
                    <th>Recommendation</th>
                    <th>Decision</th>
                  </tr>
                </thead>
                <tbody>
                  {learning.decisions.map((d) => (
                    <tr key={d.id}>
                      <td className="num">{d.id}</td>
                      <td className="muted">{d.kind}</td>
                      <td className="small">{d.title}</td>
                      <td>
                        <Badge tone={STATUS_TONE[d.status] ?? "gray"}>{d.status.replaceAll("_", " ")}</Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty title="No recommendations yet" />
          )}
        </Card>

        <Card title="Nightly dream: what-if replay">
          {dream?.status === "error" ? (
            <Notice tone="warn">Dream unavailable ({dream.error}).</Notice>
          ) : (
            <>
              <p className="small muted" style={{ marginTop: 0 }}>
                Computed from stored fills and prices only (no AI, no orders). Fed to the Desk Advisor and Qoder memory each night.
              </p>
              <h3>Exits: if we had held instead</h3>
              {exits.length ? (
                <ul className="small" style={{ margin: "4px 0 0 18px" }}>
                  {exits.slice(-8).map((e) => (
                    <li key={`${e.at}-${e.symbol}`}>
                      {e.at.slice(0, 10)} {e.strategy} {e.side} {e.symbol} {e.qty} @ {e.exit_price.toFixed(2)} → now {e.latest.toFixed(2)}:{" "}
                      <strong>{money(e.holding_instead)}</strong>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="small muted">No exits in the window.</p>
              )}
              <h3>Entries the market-regime filter blocked</h3>
              {dream?.blocked?.length ? (
                <ul className="small" style={{ margin: "4px 0 0 18px" }}>
                  {dream.blocked.map((b) => (
                    <li key={`${b.day}-${b.symbol}`}>
                      {b.day} {b.sleeve} {b.kind} {b.symbol} at {b.close.toFixed(2)} → now {b.latest.toFixed(2)} ({b.move_pct >= 0 ? "+" : ""}
                      {b.move_pct.toFixed(2)}%): <strong>{money(b.entry_instead)}</strong>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="small muted">None recorded yet (recording started 2026-11-23).</p>
              )}
              <h3>Scout picks by confidence</h3>
              {dream?.scout_bands?.by_confidence.length ? (
                <ul className="small" style={{ margin: "4px 0 0 18px" }}>
                  {dream.scout_bands.by_confidence.map((g) => (
                    <li key={g.group}>
                      {g.group}: n={g.n}, right way {g.right_way}, avg {g.avg_signed_move_pct >= 0 ? "+" : ""}
                      {g.avg_signed_move_pct.toFixed(2)}%
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="small muted">No scored picks yet.</p>
              )}
            </>
          )}
        </Card>
      </div>
    </div>
  );
}
