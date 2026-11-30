import { useEffect, useState } from "react";
import { api, type AgentsView } from "../api";
import { Badge, Card, Empty, Notice, Row } from "../components";

const STATE_TONE: Record<string, "green" | "red" | "amber" | "blue" | "gray"> = {
  cloud_verified_read_only: "green",
  local_engine_only: "blue",
  not_deployed: "gray",
  disabled: "red",
};

const STATUS_TONE: Record<string, "green" | "red" | "amber" | "blue" | "gray"> = {
  succeeded: "green",
  failed: "red",
  running: "blue",
  queued: "amber",
};

export default function Agents() {
  const [data, setData] = useState<AgentsView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [runMessage, setRunMessage] = useState<string | null>(null);

  const load = () =>
    api
      .agents()
      .then(setData)
      .catch((exc) => setError(exc instanceof Error ? exc.message : String(exc)));

  useEffect(() => {
    load();
  }, []);

  const runIntelligence = () => {
    setRunning(true);
    setRunMessage(null);
    api
      .runIntelligence()
      .then((result) => {
        setRunMessage(`${result.status}${result.run_id ? ` · ${result.run_id}` : ""}${result.detail ? ` · ${result.detail}` : ""}`);
        return load();
      })
      .catch((exc) => setRunMessage(exc instanceof Error ? exc.message : String(exc)))
      .finally(() => setRunning(false));
  };

  const latest = data?.latest_intelligence ?? null;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <span className="eyebrow">Qoder Cloud Agents</span>
          <h1>Agent Operations</h1>
          <p>
            Two operational roles. The Market Intelligence Agent is read-only cloud and local; the Paper Execution Agent verifies
            approved tickets, places them on the paper account and reports fills (Nov 17–27, 2026). The deterministic risk engine
            remains the only approval authority.
          </p>
        </div>
        <Badge tone={data?.deployments.length ? "blue" : "gray"}>{data?.deployments.length ? `${data.deployments.length} deployments` : "no recurring deployments"}</Badge>
      </header>

      {error && <Notice tone="error">{error}</Notice>}

      <div className="grid grid-3">
        {(data?.roster ?? []).map((member) => (
          <Card key={member.name} title={member.name} action={<Badge tone={STATE_TONE[member.state] ?? "gray"}>{member.state.replaceAll("_", " ")}</Badge>}>
            <p className="small muted" style={{ margin: 0, lineHeight: 1.6 }}>{member.role}</p>
          </Card>
        ))}
        {!data && <Card><Empty title="Loading roster">Fetching agent state…</Empty></Card>}
      </div>

      <div className="grid grid-2-1">
        <Card title="Cloud connections" action={<span className="sub">server-side only</span>}>
          {data ? (
            <>
              {Object.entries(data.connections).map(([key, value]) => (
                <Row key={key} label={key.replaceAll("_", " ")} value={<span className="mono small">{value}</span>} />
              ))}
              <Notice>
                Credentials live in the Qoder OAuth vault. The desktop app stores no moomoo password, and local code reads data through the
                official CLI with a read-only guard.
              </Notice>
            </>
          ) : (
            <Empty title="Connections unavailable" />
          )}
        </Card>

        <Card title="Scheduling">
          <Row label="Cloud trigger" value={<span className="small">{String(data?.scheduling.cloud_trigger ?? "5-field cron + timezone")}</span>} />
          <Row label="Overlap policy" value={<span className="small">{String(data?.scheduling.concurrency ?? "max_concurrent_runs=1")}</span>} />
          <Row label="Local cron minimum" value={`${data?.scheduling.local_qoder_cron_min_seconds ?? 60} s`} />
          <Row label="Cloud schedule" value={<span className="small">{String(data?.scheduling.cloud_schedule_state ?? "prepared_disabled")} · {String(data?.scheduling.competition_grid_runs ?? "—")} runs in competition window · {String(data?.scheduling.measured_credits_per_run ?? "—")} credits/run measured</span>} />
          <Row label="Pull automation" value={<span className="small">{String(data?.scheduling.local_pull_automation ?? "unknown")}</span>} />
          <p className="small muted" style={{ lineHeight: 1.65 }}>{String(data?.scheduling.note ?? "")}</p>
          <Notice>
            The owner-approved Qoder cron deployments ran Nov 17–27, 2026 and were archived after the final close. Every session is
            on the Qoder Loop page.
          </Notice>
        </Card>
      </div>

      <Card
        title="Latest market-intelligence run"
        action={
          <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
            {latest && (
              <Badge tone={latest.source === "qca-pull" ? "blue" : "gray"}>
                {latest.source === "qca-pull" ? "cloud pull" : "local"}
              </Badge>
            )}
            <button className="btn" onClick={runIntelligence} disabled={running}>
              {running ? "Running…" : "Run intelligence pass"}
            </button>
          </span>
        }
      >
        {runMessage && <Notice tone={runMessage.startsWith("completed") ? "info" : "warn"}>{runMessage}</Notice>}
        {latest ? (
          <>
            <div className="grid grid-3">
              <div className="band-cell">
                <span>Status</span>
                <strong>{latest.status}</strong>
              </div>
              <div className="band-cell">
                <span>Bar (ET)</span>
                <strong className="mono small">{latest.bar_time_et ?? "—"}</strong>
              </div>
              <div className="band-cell">
                <span>Proposals</span>
                <strong>{latest.proposals.length}</strong>
              </div>
            </div>
            <p className="small muted" style={{ lineHeight: 1.6 }}>{latest.summary}</p>
            {latest.source === "qca-pull" && (
              <p className="mono small muted" style={{ marginTop: 0 }}>
                Pulled from QCA session {latest.session_id ?? "unknown"}
                {latest.credits != null ? ` · ${latest.credits} credits` : ""} · no manual copy
              </p>
            )}
            {latest.proposals.length ? (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Symbol</th>
                      <th>Side</th>
                      <th className="num">Price</th>
                      <th className="num">Band</th>
                      <th className="num">Age</th>
                      <th>Rationale</th>
                    </tr>
                  </thead>
                  <tbody>
                    {latest.proposals.map((p) => (
                      <tr key={`${p.symbol}-${p.bar_ts}`}>
                        <td className="mono small">{p.symbol}</td>
                        <td>
                          <Badge tone={p.side === "long" ? "green" : "red"}>{p.side}</Badge>
                        </td>
                        <td className="num">{p.price}</td>
                        <td className="num mono small">
                          {p.band_lower != null && p.band_upper != null ? `${p.band_lower} / ${p.band_upper}` : "—"}
                        </td>
                        <td className="num">{p.data_age_seconds ?? "—"} s</td>
                        <td className="small" style={{ maxWidth: 420, lineHeight: 1.55 }}>{p.rationale}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty title="No proposal on this bar">
                Bars that are stale, inside the band or at the session close produce no proposal. Rejections are recorded.
              </Empty>
            )}
            {latest.rejected.length > 0 && (
              <p className="mono small muted" style={{ marginBottom: 0 }}>
                Not proposed: {latest.rejected.map((r) => `${r.symbol}:${r.reason}`).join(" · ")}
              </p>
            )}
            <Notice>
              Proposals are not tickets. The next step is the deterministic risk engine; the execution engine only creates tickets
              behind a control token.
            </Notice>
          </>
        ) : (
          <Empty title="No intelligence run recorded">Run a pass to collect fresh bars, news context and proposals.</Empty>
        )}
      </Card>

      <Card title="Recorded agent runs" action={<span className="sub">cloud sessions and local signal passes</span>}>
        {data?.runs.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Role</th>
                  <th>Status</th>
                  <th className="num">Credits</th>
                  <th>Session</th>
                  <th>Summary</th>
                  <th>Source</th>
                </tr>
              </thead>
              <tbody>
                {data.runs.map((run) => (
                  <tr key={run.id}>
                    <td>
                      <div className="small">{run.role}</div>
                      <div className="mono small muted">{run.agent}</div>
                    </td>
                    <td>
                      <Badge tone={STATUS_TONE[run.status] ?? "gray"}>{run.status}</Badge>
                    </td>
                    <td className="num">{run.credits ?? "—"}</td>
                    <td className="mono small">{run.session_id ?? "—"}</td>
                    <td className="small" style={{ maxWidth: 420, lineHeight: 1.55 }}>{run.summary}</td>
                    <td className="mono small muted">{run.source}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="No agent runs recorded">Runs appear here when cloud sessions are executed and imported.</Empty>
        )}
        <p className="mono small muted" style={{ marginBottom: 0 }}>
          Cloud-imported runs carry session metadata at date-level precision. Local signal passes (`signal-runner`) are fully
          timestamped and never place orders.
        </p>
      </Card>

      <Card title="Separation of duties">
        <div className="grid grid-3">
          <div className="band-cell">
            <span>Research / news agents</span>
            <strong>Read-only</strong>
          </div>
          <div className="band-cell">
            <span>Risk auditor</span>
            <strong>Advisory + deterministic engine</strong>
          </div>
          <div className="band-cell">
            <span>Execution component</span>
            <strong>Paper only · approved tickets</strong>
          </div>
        </div>
        <Notice>
          An LLM may explain or summarize, but it cannot approve an order or override a failed risk check. Trade decisions require the
          deterministic gate, and paper routing additionally requires explicit human approval.
        </Notice>
      </Card>
    </div>
  );
}
