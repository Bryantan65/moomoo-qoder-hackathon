import { useEffect, useMemo, useState } from "react";
import { api, controlToken, setControlToken, type Config, type Health, type Overview } from "./api";
import OverviewPage from "./pages/Overview";
import StrategiesPage from "./pages/Strategies";
import IntelligencePage from "./pages/Intelligence";
import AgentsPage from "./pages/Agents";
import QoderLoopPage from "./pages/QoderLoop";
import AdvisorPage from "./pages/Advisor";
import RiskPage from "./pages/Risk";
import ExecutionPage from "./pages/Execution";
import JournalPage from "./pages/Journal";

const NAV = [
  { key: "overview", index: "01", label: "Overview" },
  { key: "strategies", index: "02", label: "Strategies" },
  { key: "intelligence", index: "03", label: "Market Intelligence" },
  { key: "agents", index: "04", label: "Agent Operations" },
  { key: "qoder", index: "05", label: "Qoder Loop" },
  { key: "advisor", index: "06", label: "Advisor" },
  { key: "risk", index: "07", label: "Risk Center" },
  { key: "execution", index: "08", label: "Execution Desk" },
  { key: "journal", index: "09", label: "Trade Journal" },
];

function readRoute(): string {
  return window.location.hash.replace(/^#\/?/, "").split("?")[0] || "overview";
}

function useHashRoute(): [string, (route: string) => void] {
  const [route, setRoute] = useState(readRoute);
  useEffect(() => {
    const onChange = () => setRoute(readRoute());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  const navigate = (next: string) => {
    window.location.hash = `/${next}`;
    setRoute(next);
    window.scrollTo({ top: 0 });
  };
  return [route, navigate];
}

function useClock(): string {
  const [now, setNow] = useState(new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const et = now.toLocaleTimeString("en-US", { timeZone: "America/New_York", hour12: false });
  const utc = now.toISOString().slice(11, 19);
  return `${utc}Z · ${et} ET`;
}

function ControlTokenChip({ configured }: { configured: boolean }) {
  const [stored, setStored] = useState(controlToken());
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState("");

  const save = () => {
    const next = draft.trim();
    if (!next) return;
    setControlToken(next);
    setStored(next);
    setDraft("");
    setOpen(false);
  };

  const clear = () => {
    setControlToken("");
    setStored("");
    setOpen(false);
  };

  return (
    <span className="control-chip">
      <button
        type="button"
        className={`chip chip-button ${stored ? "ok" : "warn"}`}
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
      >
        <span className="dot" />
        {stored ? "Control ready" : "Control locked"}
      </button>
      {open && (
        <form
          className="control-pop"
          onSubmit={(event) => {
            event.preventDefault();
            save();
          }}
        >
          <span className="small muted">
            {configured
              ? "Operator token required for order gates, flatten, reconcile, heartbeat, advisor decisions and the kill switch."
              : "The server has no CONTROL_TOKEN configured; operator endpoints answer 503 until it is set."}
          </span>
          <input
            type="password"
            autoComplete="off"
            placeholder="X-Control-Token"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
          <div className="row">
            <button className="btn" type="submit" disabled={!draft.trim()}>
              Save
            </button>
            {stored && (
              <button className="btn" type="button" onClick={clear}>
                Clear
              </button>
            )}
          </div>
        </form>
      )}
    </span>
  );
}

export default function App() {
  const [route, navigate] = useHashRoute();
  const [config, setConfig] = useState<Config | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  const clock = useClock();

  useEffect(() => {
    const pull = async () => {
      try {
        const [cfg, h, o] = await Promise.all([api.config(), api.health(), api.overview()]);
        setConfig(cfg);
        setHealth(h);
        setOverview(o);
      } catch {
        /* the banner keeps the last known state */
      }
    };
    void pull();
    const timer = window.setInterval(pull, 30_000);
    return () => window.clearInterval(timer);
  }, []);

  const active = useMemo(() => NAV.find((n) => n.key === route) ?? NAV[0], [route]);

  const page = (() => {
    switch (route) {
      case "strategies":
        return <StrategiesPage navigate={navigate} />;
      case "intelligence":
        return <IntelligencePage />;
      case "agents":
        return <AgentsPage />;
      case "qoder":
        return <QoderLoopPage />;
      case "advisor":
        return <AdvisorPage />;
      case "risk":
        return <RiskPage />;
      case "execution":
        return <ExecutionPage />;
      case "journal":
        return <JournalPage />;
      default:
        return <OverviewPage navigate={navigate} />;
    }
  })();

  const loggedIn = Boolean(health?.moomoo_cli.logged_in);
  const killSwitch = Boolean(overview?.kill_switch);
  const delivery = Boolean(health?.execution?.delivery_enabled);

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">M×Q</div>
          <div className="brand-text">
            <strong>Regime-Aware Desk</strong>
            <span>Trading Intelligence</span>
          </div>
        </div>

        <nav className="nav" aria-label="Primary">
          <span className="nav-label">Workspace</span>
          {NAV.map((item) => (
            <button key={item.key} className={active.key === item.key ? "active" : ""} onClick={() => navigate(item.key)}>
              <span className="nav-index">{item.index}</span>
              <span className="nav-name">{item.label}</span>
            </button>
          ))}
        </nav>

        <div className="sidebar-foot">
          <div className="status-line">
            <span>Account</span>
            <b>{config?.account.account_id ?? "5829922"}</b>
          </div>
          <div className="status-line">
            <span>Capital</span>
            <b>$100,000</b>
          </div>
          <div className="status-line">
            <span>Execution</span>
            <b>{delivery ? "paper armed" : "disabled"}</b>
          </div>
          <div className="status-line">
            <span>Data link</span>
            <b>{loggedIn ? "CLI linked" : "unauthorized"}</b>
          </div>
          <div className="status-line">
            <span>Mode</span>
            <b>paper only</b>
          </div>
        </div>
      </aside>

      <div className="main">
        <header className="topbar">
          <span className="chip">Paper only</span>
          <span className="chip">Competition 5829922</span>
          <span className={`chip ${killSwitch ? "danger" : "ok"}`}>
            <span className="dot" />
            {killSwitch ? "Kill switch on" : "Kill switch off"}
          </span>
          <span className={`chip ${loggedIn ? "ok" : "warn"}`}>
            <span className="dot" />
            {loggedIn ? "moomoo linked" : "moomoo offline"}
          </span>
          <span className={`chip ${delivery ? "warn" : "ok"}`}>
            <span className="dot" />
            {delivery ? "Paper delivery armed" : "Orders disabled"}
          </span>
          <ControlTokenChip configured={Boolean(health?.execution?.control_token_configured)} />
          <span className="spacer" />
          <span className="clock">{clock}</span>
        </header>
        {page}
      </div>
    </div>
  );
}
