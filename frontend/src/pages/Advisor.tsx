import { useCallback, useEffect, useState, type CSSProperties, type ReactNode } from "react";
import {
  api,
  controlToken,
  type AdvisorKind,
  type AdvisorOverride,
  type AdvisorRecommendation,
  type AdvisorSetting,
  type AdvisorStatus,
  type AdvisorView,
  type MemoryRollup,
  type MemoryStats,
  type ScoutOutcome,
} from "../api";
import { Badge, Card, Empty, Notice, Row } from "../components";
import { money, num, tsDateTime } from "../format";

type Tone = "green" | "red" | "amber" | "blue" | "gray";

const MIN_SAMPLE = 30;

const KIND_TONE: Record<AdvisorKind, Tone> = {
  setting: "blue",
  lesson: "green",
  instruction: "amber",
  code: "amber",
};

const STATUS_TONE: Record<AdvisorStatus, Tone> = {
  pending: "amber",
  approved: "green",
  approved_for_build: "blue",
  rejected: "red",
  reverted: "gray",
};

const PRE_STYLE: CSSProperties = {
  margin: 0,
  padding: "10px 12px",
  maxHeight: 280,
  overflow: "auto",
  whiteSpace: "pre-wrap",
  wordBreak: "break-word",
  fontFamily: "var(--mono)",
  fontSize: 11,
  lineHeight: 1.55,
  color: "var(--text)",
  background: "var(--bg-elev)",
  border: "1px solid var(--line-soft)",
  borderRadius: 7,
};

const message = (exc: unknown) => (exc instanceof Error ? exc.message : String(exc));

function showValue(value: unknown): string {
  if (value === null || value === undefined) return "unset";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

function showJson(raw: string | null): string {
  if (raw === null || raw === undefined) return "unset";
  try {
    return showValue(JSON.parse(raw));
  } catch {
    return raw;
  }
}

function signedNum(value: number | null | undefined, digits = 2, suffix = ""): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${value > 0 ? "+" : ""}${value.toFixed(digits)}${suffix}`;
}

function tone(value: number | null | undefined): string {
  if (value === null || value === undefined || value === 0) return "";
  return value > 0 ? "pos" : "neg";
}

function Section({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div style={{ marginTop: 12, display: "flex", flexDirection: "column", gap: 5 }}>
      <span className="stat-label">{label}</span>
      {children}
    </div>
  );
}

function Prose({ children }: { children: ReactNode }) {
  return (
    <p className="small" style={{ margin: 0, lineHeight: 1.6, whiteSpace: "pre-wrap" }}>
      {children}
    </p>
  );
}

function PendingCard({
  rec,
  settings,
  hasToken,
  onDecided,
}: {
  rec: AdvisorRecommendation;
  settings: AdvisorSetting[];
  hasToken: boolean;
  onDecided: (text: string) => void;
}) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const p = rec.payload;
  const forBuild = rec.kind === "instruction" || rec.kind === "code";
  const current = p.setting ? settings.find((s) => s.path === p.setting?.path) : undefined;

  const decide = async (action: "approve" | "reject") => {
    if (action === "approve" && rec.kind === "setting" && !window.confirm(`Approve "${rec.title}"? The new value applies from the next session that has not opened.`))
      return;
    setBusy(true);
    setError(null);
    try {
      const result = await api.advisorDecide(rec.id, action, note.trim());
      if (result.status === "rejected") onDecided(`#${rec.id} rejected.`);
      else if (result.status === "approved_for_build")
        onDecided(`#${rec.id} approved for build. It is stored for a human build; nothing is applied automatically.`);
      else if (rec.kind === "setting")
        onDecided(`#${rec.id} approved. ${p.setting?.path ?? "Setting"} applies from session ${result.effective_from ?? "—"}.`);
      else onDecided(`#${rec.id} approved. The lesson is now part of the agents' memory brief.`);
    } catch (exc) {
      setError(message(exc));
      setBusy(false);
    }
  };

  return (
    <Card
      title={rec.title}
      action={
        <span className="row" style={{ gap: 6 }}>
          <Badge tone={KIND_TONE[rec.kind] ?? "gray"}>{rec.kind}</Badge>
        </span>
      }
    >
      <p className="small muted" style={{ margin: 0, fontFamily: "var(--mono)" }}>
        #{rec.id} · {rec.run_id} · received {tsDateTime(rec.received_at)} ET
      </p>

      {rec.kind === "setting" && p.setting && (
        <Section label="Proposed change">
          <div className="band-cell">
            <span>{p.setting.path}</span>
            <strong>
              <span className="muted">{current ? showValue(current.value) : "unknown"}</span> → {showValue(p.setting.value)}
            </strong>
          </div>
          {current && <span className="small muted">Allowed: {current.allowed}</span>}
        </Section>
      )}

      {rec.kind === "lesson" && p.lesson_text && (
        <Section label="Lesson text">
          <div className="band-cell">
            <Prose>{p.lesson_text}</Prose>
          </div>
        </Section>
      )}

      {forBuild && (
        <>
          <Section label="Target">
            <span className="small" style={{ fontFamily: "var(--mono)" }}>{p.target ?? "—"}</span>
          </Section>
          <Section label="Proposal">
            <pre style={PRE_STYLE}>{p.proposal ?? "—"}</pre>
          </Section>
        </>
      )}

      <Section label="Rationale">
        <Prose>{p.rationale}</Prose>
      </Section>

      <Section label="Evidence">
        {p.evidence?.length ? (
          <div className="list-stack">
            {p.evidence.map((e, i) => (
              <div className="decision" key={`${e.metric}-${i}`}>
                <div className="body">
                  <b>
                    {e.metric}: <span style={{ fontFamily: "var(--mono)", color: "var(--text)", fontSize: 11.5 }}>{e.value}</span>
                  </b>
                  <span>
                    n={e.n ?? "not given"} · {e.source}{" "}
                    {e.n !== null && e.n !== undefined && e.n < MIN_SAMPLE && <Badge tone="amber">low sample</Badge>}
                  </span>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <span className="small muted">No evidence attached.</span>
        )}
      </Section>

      <Section label="Risk">
        <Prose>{p.risk}</Prose>
      </Section>

      <Section label="Expected effect">
        <Prose>{p.expected_effect || "—"}</Prose>
      </Section>

      {forBuild && (
        <div style={{ marginTop: 12 }}>
          <Notice>Approving marks this “approved for build”. A human implements it later; nothing is applied automatically.</Notice>
        </div>
      )}

      <div style={{ marginTop: 14, display: "flex", flexDirection: "column", gap: 10 }}>
        <div className="field">
          <label htmlFor={`note-${rec.id}`}>Decision note (optional, recorded)</label>
          <input
            id={`note-${rec.id}`}
            value={note}
            maxLength={500}
            placeholder="Why you approved or rejected"
            onChange={(event) => setNote(event.target.value)}
            disabled={busy}
          />
        </div>
        <div className="row">
          <button className="btn btn-primary" disabled={busy || !hasToken} onClick={() => decide("approve")}>
            {forBuild ? "Approve for build" : "Approve"}
          </button>
          <button className="btn btn-danger" disabled={busy || !hasToken} onClick={() => decide("reject")}>
            Reject
          </button>
          {busy && <span className="small muted">Sending…</span>}
        </div>
        {!hasToken && <Notice tone="warn">Set the operator control token from the top-bar chip to approve or reject.</Notice>}
        {error && <Notice tone="error">{error}</Notice>}
      </div>
    </Card>
  );
}

function RollupRow({ label, r }: { label: ReactNode; r: MemoryRollup }) {
  if (!r.n) {
    return (
      <tr>
        <td className="mono">{label}</td>
        <td className="num">0</td>
        <td colSpan={9} className="small muted">
          No closed round trips.
        </td>
      </tr>
    );
  }
  const ci = r.return_pct_95ci;
  return (
    <tr>
      <td className="mono">{label}</td>
      <td className="num">{r.n}</td>
      <td className="num">{r.win_rate !== undefined ? `${(r.win_rate * 100).toFixed(1)}%` : "—"}</td>
      <td className={`num ${tone(r.net_pnl)}`}>{money(r.net_pnl)}</td>
      <td className={`num ${tone(r.avg_net_pnl)}`}>{money(r.avg_net_pnl)}</td>
      <td className={`num ${tone(r.avg_return_pct)}`}>{signedNum(r.avg_return_pct, 3, "%")}</td>
      <td className="num">{ci ? `${signedNum(ci[0], 2)} … ${signedNum(ci[1], 2)}%` : "—"}</td>
      <td className="num">{money(r.fees)}</td>
      <td className="num">{num(r.avg_slippage_bp, 1)}</td>
      <td className="num">{num(r.avg_holding_hours, 1)}</td>
      <td>{r.low_sample ? <Badge tone="amber">low sample</Badge> : <Badge tone="green">n ≥ {MIN_SAMPLE}</Badge>}</td>
    </tr>
  );
}

function OverridesTable({ overrides }: { overrides: AdvisorOverride[] }) {
  return (
    <div className="table-wrap" style={{ maxHeight: 280 }}>
      <table>
        <thead>
          <tr>
            <th>Path</th>
            <th>Value</th>
            <th>Previous</th>
            <th>Effective from</th>
            <th className="num">Rec</th>
            <th>State</th>
          </tr>
        </thead>
        <tbody>
          {overrides.map((o) => (
            <tr key={o.id}>
              <td className="mono">{o.path}</td>
              <td className="small" style={{ fontFamily: "var(--mono)" }}>{showJson(o.value_json)}</td>
              <td className="small muted" style={{ fontFamily: "var(--mono)" }}>{showJson(o.previous_json)}</td>
              <td className="mono">{o.effective_from}</td>
              <td className="num">{o.recommendation_id != null ? `#${o.recommendation_id}` : "—"}</td>
              <td>
                <Badge tone={o.active ? "green" : "gray"}>{o.active ? "active" : "reverted"}</Badge>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function Advisor() {
  const [view, setView] = useState<AdvisorView | null>(null);
  const [stats, setStats] = useState<MemoryStats | null>(null);
  const [scout, setScout] = useState<ScoutOutcome[] | null>(null);
  const [brief, setBrief] = useState<string | null>(null);
  const [errors, setErrors] = useState<Record<"advisor" | "stats" | "scout" | "brief", string | null>>({
    advisor: null,
    stats: null,
    scout: null,
    brief: null,
  });
  const [flash, setFlash] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [reverting, setReverting] = useState<number | null>(null);
  const [hasToken, setHasToken] = useState(Boolean(controlToken()));

  // The control token is entered in the top bar (sessionStorage, same tab): re-check it periodically.
  useEffect(() => {
    const timer = window.setInterval(() => setHasToken(Boolean(controlToken())), 1500);
    return () => window.clearInterval(timer);
  }, []);

  const loadAdvisor = useCallback(async () => {
    try {
      setView(await api.advisorRecommendations());
      setErrors((prev) => ({ ...prev, advisor: null }));
    } catch (exc) {
      setErrors((prev) => ({ ...prev, advisor: message(exc) }));
    }
  }, []);

  const loadMemory = useCallback(async () => {
    const [s, sc, b] = await Promise.allSettled([api.memoryStats(), api.memoryScout(), api.memoryBrief()]);
    if (s.status === "fulfilled") setStats(s.value);
    if (sc.status === "fulfilled") setScout(sc.value.picks);
    if (b.status === "fulfilled") setBrief(b.value.markdown);
    setErrors((prev) => ({
      ...prev,
      stats: s.status === "rejected" ? message(s.reason) : null,
      scout: sc.status === "rejected" ? message(sc.reason) : null,
      brief: b.status === "rejected" ? message(b.reason) : null,
    }));
  }, []);

  useEffect(() => {
    void loadAdvisor();
    void loadMemory();
  }, [loadAdvisor, loadMemory]);

  const onDecided = (text: string) => {
    setFlash(text);
    setActionError(null);
    void loadAdvisor();
    void loadMemory();
  };

  const revert = async (rec: AdvisorRecommendation) => {
    const what = rec.kind === "setting" ? "deactivates the setting override immediately" : "retires the lesson from the memory brief";
    if (!window.confirm(`Revert #${rec.id} "${rec.title}"? This ${what}.`)) return;
    setReverting(rec.id);
    setActionError(null);
    try {
      await api.advisorRevert(rec.id);
      setFlash(`#${rec.id} reverted.`);
      await Promise.all([loadAdvisor(), loadMemory()]);
    } catch (exc) {
      setActionError(message(exc));
    } finally {
      setReverting(null);
    }
  };

  const recs = view?.recommendations ?? [];
  const pending = recs.filter((r) => r.status === "pending");
  const decided = recs.filter((r) => r.status !== "pending");
  const settings = view?.settings ?? [];
  const overrides = view?.overrides ?? [];
  const activeOverrides = new Set(overrides.filter((o) => o.active).map((o) => o.path));
  const lessons = view?.lessons ?? [];
  const strategyRows = Object.entries(stats?.by_strategy ?? {});
  const minSample = stats?.min_sample ?? MIN_SAMPLE;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <span className="eyebrow">Qoder Desk Advisor</span>
          <h1>Advisor</h1>
          <p>
            The Desk Advisor proposes; you decide; the server enforces. Approved settings apply from the next session that has not
            opened; risk limits are not adjustable from here.
          </p>
        </div>
        {view && <Badge tone={pending.length ? "amber" : "gray"}>{pending.length ? `${pending.length} awaiting decision` : "nothing pending"}</Badge>}
      </header>

      {errors.advisor && <Notice tone="error">Recommendations unavailable: {errors.advisor}</Notice>}
      {flash && <Notice>{flash}</Notice>}
      {actionError && <Notice tone="error">{actionError}</Notice>}

      {/* 1. pending */}
      {pending.length ? (
        <div className="grid grid-2" style={{ alignItems: "start" }}>
          {pending.map((rec) => (
            <PendingCard key={rec.id} rec={rec} settings={settings} hasToken={hasToken} onDecided={onDecided} />
          ))}
        </div>
      ) : (
        <Card title="Pending recommendations">
          {view ? (
            <Empty title={recs.length ? "Nothing awaiting a decision" : "No recommendations yet"}>
              {recs.length
                ? "Every recommendation so far has been decided. New ones arrive after the Desk Advisor's next run, which follows the US close."
                : "No recommendations yet — the Desk Advisor runs after the US close and posts here."}
            </Empty>
          ) : errors.advisor ? (
            <Empty title="Recommendations unavailable">The advisor endpoint did not answer; see the error above.</Empty>
          ) : (
            <Empty title="Loading recommendations">Fetching the advisor queue…</Empty>
          )}
        </Card>
      )}

      {/* 2. history */}
      <Card title="Decision history" action={<span className="sub">{decided.length} decided · times in ET</span>}>
        {decided.length ? (
          <div className="table-wrap" style={{ maxHeight: 380 }}>
            <table>
              <thead>
                <tr>
                  <th className="num">#</th>
                  <th>Recommendation</th>
                  <th>Status</th>
                  <th>Effective from</th>
                  <th>Decided</th>
                  <th>Note</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {decided.map((rec) => (
                  <tr key={rec.id}>
                    <td className="num">{rec.id}</td>
                    <td>
                      <div className="small">{rec.title}</div>
                      <div className="small muted" style={{ fontFamily: "var(--mono)" }}>{rec.kind}</div>
                    </td>
                    <td>
                      <Badge tone={STATUS_TONE[rec.status] ?? "gray"}>{rec.status.replaceAll("_", " ")}</Badge>
                      {rec.reverted_at && (
                        <div className="small muted" style={{ marginTop: 4 }}>
                          reverted {tsDateTime(rec.reverted_at)}
                        </div>
                      )}
                    </td>
                    <td className="mono">{rec.effective_from ?? "—"}</td>
                    <td className="mono">{rec.decided_at ? tsDateTime(rec.decided_at) : "—"}</td>
                    <td className="small" style={{ maxWidth: 320, lineHeight: 1.55 }}>
                      {rec.decision_note || <span className="muted">—</span>}
                    </td>
                    <td>
                      {rec.status === "approved" && (
                        <button className="btn btn-sm" disabled={!hasToken || reverting !== null} onClick={() => revert(rec)}>
                          {reverting === rec.id ? "Reverting…" : "Revert"}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="No decisions yet">Approved, rejected and reverted recommendations are listed here once you decide one.</Empty>
        )}
        {decided.some((r) => r.status === "approved") && !hasToken && (
          <div style={{ marginTop: 12 }}>
            <Notice tone="warn">Revert needs the operator control token from the top-bar chip.</Notice>
          </div>
        )}
      </Card>

      {/* 3 + 4. settings, overrides, lessons */}
      <div className="grid grid-2-1" style={{ alignItems: "start" }}>
        <div className="list-stack" style={{ gap: 16 }}>
          <Card title="Adjustable settings" action={<span className="sub">allowlist · values in effect today</span>}>
            {settings.length ? (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Path</th>
                      <th>Value</th>
                      <th>Allowed</th>
                    </tr>
                  </thead>
                  <tbody>
                    {settings.map((s) => (
                      <tr key={s.path}>
                        <td className="mono">{s.path}</td>
                        <td className="small" style={{ fontFamily: "var(--mono)" }}>
                          {showValue(s.value)} {activeOverrides.has(s.path) && <Badge tone="blue">override</Badge>}
                        </td>
                        <td className="small muted">{s.allowed}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty title="No settings listed">
                {view ? "The server reported no adjustable settings." : "Settings load with the advisor queue."}
              </Empty>
            )}
            <div style={{ marginTop: 12 }}>
              <Notice>
                Only these paths can change through an approval, within the bounds shown. Risk limits, the kill switch and execution
                limits are not on this list.
              </Notice>
            </div>
          </Card>

          <Card title="Setting overrides" action={<span className="sub">{overrides.filter((o) => o.active).length} active</span>}>
            {overrides.length ? (
              <OverridesTable overrides={overrides} />
            ) : (
              <Empty title="No overrides">Overrides appear when you approve a setting recommendation; config values apply until then.</Empty>
            )}
          </Card>
        </div>

        <Card title="Approved lessons" action={<span className="sub">{lessons.filter((l) => l.active).length} in memory brief</span>}>
          {lessons.length ? (
            <div className="list-stack" style={{ maxHeight: 520, overflow: "auto" }}>
              {lessons.map((lesson) => (
                <div className="decision" key={lesson.id}>
                  <time>{tsDateTime(lesson.approved_at)}</time>
                  <div className="body">
                    <b style={{ whiteSpace: "pre-wrap", lineHeight: 1.55 }}>{lesson.text}</b>
                    <span>
                      {lesson.recommendation_id != null ? `from #${lesson.recommendation_id} · ` : ""}
                      <Badge tone={lesson.active ? "green" : "gray"}>{lesson.active ? "active" : "retired"}</Badge>
                    </span>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <Empty title="No lessons yet">Lessons appear here once you approve a lesson recommendation from the Desk Advisor.</Empty>
          )}
        </Card>
      </div>

      {/* 5. memory */}
      <Card
        title="Desk memory · per-strategy outcomes"
        action={<span className="sub">competition paper fills · closed round trips</span>}
      >
        {errors.stats && <Notice tone="error">Stats unavailable: {errors.stats}</Notice>}
        {stats && stats.all.n > 0 ? (
          <>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Strategy</th>
                    <th className="num">Trades</th>
                    <th className="num">Win rate</th>
                    <th className="num">Net P&amp;L</th>
                    <th className="num">Avg net</th>
                    <th className="num">Avg return</th>
                    <th className="num">Return 95% CI</th>
                    <th className="num">Fees</th>
                    <th className="num">Avg slip bp</th>
                    <th className="num">Avg hold h</th>
                    <th>Sample</th>
                  </tr>
                </thead>
                <tbody>
                  {strategyRows.map(([key, rollup]) => (
                    <RollupRow key={key} label={key} r={rollup} />
                  ))}
                  <RollupRow label={<b>All</b>} r={stats.all} />
                </tbody>
              </table>
            </div>
            <p className="small muted" style={{ marginBottom: 0 }}>
              Low sample means fewer than {minSample} closed round trips; treat those averages as anecdotes. Closing tickets inherit
              the opener's strategy. {stats.open_positions.length} open position{stats.open_positions.length === 1 ? "" : "s"} not
              counted.
            </p>
          </>
        ) : stats ? (
          <Empty title="No closed round trips yet">
            Stats are built from filled paper orders on the competition account. None have closed yet
            {stats.open_positions.length ? ` (${stats.open_positions.length} open)` : ""}.
          </Empty>
        ) : !errors.stats ? (
          <Empty title="Loading stats">Building the journal from filled orders…</Empty>
        ) : null}
      </Card>

      <Card title="Scout pick outcomes" action={<span className="sub">last 30 days · accepted stocks-in-play runs</span>}>
        {errors.scout && <Notice tone="error">Scout outcomes unavailable: {errors.scout}</Notice>}
        {scout && scout.length ? (
          <div className="table-wrap" style={{ maxHeight: 380 }}>
            <table>
              <thead>
                <tr>
                  <th>Session</th>
                  <th>Ticker</th>
                  <th>Bias</th>
                  <th className="num">Confidence</th>
                  <th>Judgement</th>
                  <th className="num">Pre-mkt gap</th>
                  <th className="num">First bar</th>
                  <th className="num">Open → close</th>
                  <th className="num">Bars</th>
                  <th>Traded</th>
                </tr>
              </thead>
              <tbody>
                {scout.map((pick, i) => (
                  <tr key={`${pick.session_date}-${pick.ticker}-${i}`}>
                    <td className="mono">{pick.session_date}</td>
                    <td className="mono" style={{ color: "var(--text)" }}>{pick.ticker}</td>
                    <td>
                      {pick.bias ? <Badge tone={pick.bias === "long" ? "green" : pick.bias === "short" ? "red" : "gray"}>{pick.bias}</Badge> : "—"}
                    </td>
                    <td className="num">{num(pick.confidence, 2)}</td>
                    <td className="small">{pick.judgement ?? <span className="muted">—</span>}</td>
                    <td className="num">{signedNum(pick.premarket_gap_pct, 2, "%")}</td>
                    <td className={`num ${tone(pick.first_bar_pct)}`}>{signedNum(pick.first_bar_pct, 2, "%")}</td>
                    <td className={`num ${tone(pick.open_to_close_pct)}`}>{signedNum(pick.open_to_close_pct, 2, "%")}</td>
                    <td className="num">{pick.bars ? pick.bars : <span className="muted">no bars</span>}</td>
                    <td>
                      <Badge tone={pick.traded ? "blue" : "gray"}>{pick.traded ? "traded" : "not traded"}</Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : scout ? (
          <Empty title="No scout picks in the last 30 days">
            Outcomes appear once the stocks-in-play scout has an accepted run; moves come from stored 30m bars and are never guessed.
          </Empty>
        ) : !errors.scout ? (
          <Empty title="Loading scout outcomes">Matching picks against stored bars…</Empty>
        ) : null}
      </Card>

      <Card title="Memory brief" action={<span className="sub">what the agents read before each run</span>}>
        {errors.brief && <Notice tone="error">Brief unavailable: {errors.brief}</Notice>}
        {brief ? (
          <details>
            <summary className="small" style={{ cursor: "pointer", color: "var(--accent)" }}>
              Show the brief ({brief.split("\n").length} lines)
            </summary>
            <pre style={{ ...PRE_STYLE, marginTop: 10, maxHeight: 520 }}>{brief}</pre>
          </details>
        ) : brief === "" ? (
          <Empty title="Brief is empty">The server returned an empty brief; there is no journal, lesson or decision to summarise yet.</Empty>
        ) : !errors.brief ? (
          <Empty title="Loading brief">Rendering the memory brief…</Empty>
        ) : null}
        <Row label="Source" value={<span className="small muted">GET /api/memory/brief · plain markdown, shown as text</span>} />
      </Card>
    </div>
  );
}
