export type Json = Record<string, unknown>;

export const controlToken = () => sessionStorage.getItem("controlToken") ?? "";

export const setControlToken = (token: string) => {
  if (token) sessionStorage.setItem("controlToken", token);
  else sessionStorage.removeItem("controlToken");
};

const controlHeaders = (): Record<string, string> =>
  controlToken() ? { "X-Control-Token": controlToken() } : {};

const withControl = (init: RequestInit): RequestInit => ({ ...init, headers: controlHeaders() });

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers as Record<string, string>) },
  });
  const text = await response.text();
  let body: unknown = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = text;
  }
  if (!response.ok) {
    throw new Error(errorDetail(body) ?? `HTTP ${response.status}`);
  }
  return body as T;
}

/** FastAPI `detail` (string or validation list), or the `error` / `errors` bodies some endpoints return. */
function errorDetail(body: unknown): string | null {
  if (!body || typeof body !== "object") return typeof body === "string" && body ? body : null;
  const record = body as Record<string, unknown>;
  const list = (value: unknown) =>
    Array.isArray(value)
      ? value.map((item) => (item && typeof item === "object" && "msg" in item ? String((item as Json).msg) : String(item))).join("; ")
      : null;
  if ("detail" in record) return list(record.detail) ?? String(record.detail);
  if ("errors" in record) return list(record.errors) ?? String(record.errors);
  if ("error" in record) return String(record.error);
  return null;
}

export const api = {
  overview: () => request<Overview>("/overview"),
  config: () => request<Config>("/config"),
  health: () => request<Health>("/health"),
  account: () => request<AccountView>("/account"),
  accountVerify: () => request<AccountVerifyResult>("/account/verify", { method: "POST" }),
  strategies: () => request<StrategyMeta[]>("/strategies"),
  strategyA: (symbol: string) => request<StrategyADetail>(`/strategies/A?symbol=${symbol}`),
  strategyC: (symbol: string) => request<StrategyADetail>(`/strategies/C?symbol=${symbol}`),
  runMatrix: (symbols: string[], modes: string[]) =>
    request<{ runs: { run_id: string; symbol: string; metrics: Metrics }[] }>("/backtests/run", {
      method: "POST",
      body: JSON.stringify({ symbols, modes }),
    }),
  runEnhanced: (symbols: string[], mode: string) =>
    request<{ runs: { run_id: string; symbol: string; metrics: Metrics }[] }>("/backtests/enhanced", {
      method: "POST",
      body: JSON.stringify({ symbols, mode }),
    }),
  runs: () => request<RunSummary[]>("/backtests"),
  run: (id: string) => request<RunDetail>(`/backtests/${id}`),
  importData: () => request<{ results: ImportResult[] }>("/data/import", { method: "POST" }),
  risk: () => request<RiskView>("/risk"),
  killSwitch: (engaged: boolean, reason: string) =>
    request<{ kill_switch: boolean }>(
      "/risk/kill-switch",
      withControl({ method: "POST", body: JSON.stringify({ engaged, reason }) }),
    ),
  checkOrder: (payload: OrderCheckPayload) =>
    request<OrderCheck>(`/risk/check-order`, { method: "POST", body: JSON.stringify(payload) }),
  journal: () => request<JournalView>("/journal"),
  broker: () => request<BrokerView>("/broker"),
  brokerSync: () => request<BrokerSyncResult>("/broker/sync", { method: "POST" }),
  brokerReconcile: () => request<BrokerReconciliation>("/broker/reconcile", { method: "POST" }),
  execution: () => request<ExecutionStatus>("/execution"),
  executionProposals: () => request<ExecutionProposalsResult>("/execution/proposals", { method: "POST" }),
  executionEvaluate: (intent: ExecutionIntentPayload) =>
    request<ExecutionEvaluation>("/execution/evaluate", { method: "POST", body: JSON.stringify(intent) }),
  executionReconcile: () => request<ExecutionReconcile>("/execution/reconcile", withControl({ method: "POST" })),
  executionHeartbeat: () =>
    request<ExecutionStatus["scheduler"]>("/execution/heartbeat", withControl({ method: "POST" })),
  agents: () => request<AgentsView>("/agents"),
  qoderRuns: () => request<QoderRunsView>("/qoder/runs?recent=30"),
  qoderLearning: () => request<QoderLearningView>("/qoder/learning"),
  dream: () => request<DreamView>("/dream"),
  runIntelligence: () =>
    request<IntelligenceRunResult>("/agents/intelligence/run", {
      method: "POST",
      body: JSON.stringify({ refresh: true, include_news: true, include_strategy_c: true }),
    }),
  intelligence: () => request<IntelligenceView>("/intelligence"),
  refreshIntelligence: () =>
    request<IntelligenceRefreshResult>("/intelligence/refresh", {
      method: "POST",
      body: JSON.stringify({ discover: true, page_size: 20, run_shadow: true }),
    }),
  advisorRecommendations: () => request<AdvisorView>("/advisor/recommendations"),
  advisorDecide: (id: number, action: "approve" | "reject", note: string) =>
    request<AdvisorDecisionResult>(
      `/advisor/recommendations/${id}/decision`,
      withControl({ method: "POST", body: JSON.stringify({ action, note }) }),
    ),
  advisorRevert: (id: number) =>
    request<{ status: string }>(`/advisor/recommendations/${id}/revert`, withControl({ method: "POST" })),
  memoryBrief: () => request<{ markdown: string }>("/memory/brief"),
  memoryStats: () => request<MemoryStats>("/memory/stats"),
  memoryScout: () => request<{ picks: ScoutOutcome[] }>("/memory/scout"),
};

// ------------------------------------------------------------------ desk advisor + memory
export type AdvisorKind = "setting" | "lesson" | "instruction" | "code";
export type AdvisorStatus = "pending" | "approved" | "approved_for_build" | "rejected" | "reverted";

export interface AdvisorEvidence {
  metric: string;
  value: string;
  n?: number | null;
  source: string;
}

export interface AdvisorPayload {
  rationale: string;
  evidence: AdvisorEvidence[];
  risk: string;
  expected_effect: string;
  setting?: { path: string; value: unknown } | null;
  lesson_text?: string | null;
  target?: string | null;
  proposal?: string | null;
}

export interface AdvisorRecommendation {
  id: number;
  run_id: string;
  received_at: string;
  kind: AdvisorKind;
  title: string;
  status: AdvisorStatus;
  decided_at: string | null;
  decision_note: string | null;
  effective_from: string | null;
  reverted_at: string | null;
  payload: AdvisorPayload;
}

export interface AdvisorLesson {
  id: number;
  text: string;
  recommendation_id: number | null;
  approved_at: string;
  active: number | boolean;
}

export interface AdvisorOverride {
  id: number;
  path: string;
  value_json: string;
  previous_json: string | null;
  effective_from: string;
  recommendation_id: number | null;
  created_at: string;
  active: number | boolean;
}

export interface AdvisorSetting {
  path: string;
  value: unknown;
  allowed: string;
}

export interface AdvisorView {
  recommendations: AdvisorRecommendation[];
  lessons: AdvisorLesson[];
  overrides: AdvisorOverride[];
  settings: AdvisorSetting[];
}

export interface AdvisorDecisionResult {
  status: AdvisorStatus;
  effective_from?: string | null;
}

export interface MemoryRollup {
  n: number;
  wins?: number;
  win_rate?: number;
  net_pnl?: number;
  avg_net_pnl?: number;
  avg_return_pct?: number;
  return_pct_95ci?: [number, number] | null;
  fees?: number;
  avg_slippage_bp?: number | null;
  avg_holding_hours?: number;
  low_sample?: boolean;
}

export interface MemoryOpenPosition {
  strategy: string;
  symbol: string;
  direction: string;
  qty: number;
  entry_price: number;
  entry_time: string;
  entry_reason?: string;
  entry_slippage_bp?: number | null;
  last_price?: number | null;
  unrealized_pnl?: number | null;
}

export interface MemoryStats {
  since?: string | null;
  min_sample?: number;
  all: MemoryRollup;
  by_strategy: Record<string, MemoryRollup>;
  by_symbol: Record<string, MemoryRollup>;
  open_positions: MemoryOpenPosition[];
}

export interface ScoutOutcome {
  session_date: string;
  run_id?: string;
  ticker: string;
  bias: string | null;
  confidence: number | null;
  judgement: string | null;
  premarket_gap_pct: number | null;
  open_to_close_pct: number | null;
  first_bar_pct: number | null;
  bars: number;
  traded: boolean;
}

export interface Metrics {
  total_return?: number | null;
  cagr?: number | null;
  sharpe?: number | null;
  max_drawdown?: number | null;
  hit_ratio?: number | null;
  trades?: number | null;
  exposure?: number | null;
  profit_factor?: number | null;
  fees_paid?: number | null;
  buy_hold?: { total_return?: number | null; max_drawdown?: number | null } | null;
  [key: string]: unknown;
}

export interface Coverage {
  symbol: string;
  timeframe: string;
  bars: number;
  from: string | null;
  to: string | null;
}

export interface Overview {
  account: {
    account_id: string;
    label: string;
    total_asset: number | null;
    cash: number | null;
    market_value: number | null;
    buying_power: number | null;
    as_of: string | null;
    source?: string | null;
    reason?: string | null;
    read_only?: boolean;
  };
  pnl: { cumulative: number | null; cumulative_pct: number | null; drawdown: number | null; note: string };
  equity_curve: { ts: string; equity: number }[];
  recent_decisions: Decision[];
  agent_health: Record<string, number>;
  open_risk_events: number;
  kill_switch: boolean;
}

export interface Config {
  account: {
    account_id: string;
    market_id: number;
    account_type: number;
    label: string;
    paper_only: boolean;
  };
  execution: {
    mode: string;
    allow_order_submission: boolean;
    require_human_approval: boolean;
    automation_enabled?: boolean;
    adapter?: string;
    delivery_enabled?: boolean;
    routing_implemented: boolean;
    control_token_configured?: boolean;
  };
  universe: string[];
  risk_limits: Record<string, number | string>;
}

export interface Health {
  status: string;
  db: boolean;
  execution: {
    mode: string;
    allow_order_submission: boolean;
    require_human_approval: boolean;
    automation_enabled?: boolean;
    adapter?: string;
    delivery_enabled?: boolean;
    control_token_configured?: boolean;
  };
  moomoo_cli: { logged_in: boolean; error: string | null; raw: Json };
  latest_bar: string | null;
  coverage: Coverage[];
}

export interface AccountView {
  latest: {
    ts?: string;
    total_asset?: number | null;
    cash?: number | null;
    market_value?: number | null;
    buying_power?: number | null;
  } | null;
  last_verification: { account_id: string; ts: string; passed: number; detail: string } | null;
  history: { ts: string; total_asset: number | null; cash: number | null; market_value: number | null; buying_power: number | null }[];
  paper_only: boolean;
}

export interface StrategyMeta {
  key: string;
  name: string;
  short: string;
  status: string;
  universe: string[];
  methodology: string;
  source?: string;
  description: string;
  latest_runs: RunLite[];
  portfolio?: PortfolioSummary | null;
  run_count: number;
  legacy_runs?: number;
}

export interface PortfolioSummary {
  run_id: string;
  total_return: number | null;
  sharpe: number | null;
  max_drawdown: number | null;
  buy_hold: number | null;
  matched_risk: number | null;
}

export interface RunLite {
  symbol: string;
  run_id: string;
  mode: string;
  total_return: number | null;
  sharpe: number | null;
  max_drawdown: number | null;
  trades: number | null;
  buy_hold: number | null;
  matched_risk: number | null;
  engine_version?: number;
  created_at: string;
}

export interface Snapshot {
  status?: string;
  required_sessions?: number;
  ts?: number;
  session?: string;
  tod?: string;
  close?: number;
  band_upper?: number;
  band_lower?: number;
  vwap?: number;
  sigma?: number;
  location?: string;
  long_stop?: number;
  short_stop?: number;
  implied_signal?: string;
  is_last_bar?: boolean;
}

export interface StrategyADetail extends StrategyMeta {
  symbol: string;
  coverage: Coverage;
  snapshot: Snapshot;
  runs: RunSummary[];
  validation_runs?: RunSummary[];
  gates?: Record<string, number>;
  open_positions: unknown[];
  shadow_positions: unknown[];
  status_detail: string;
}

export interface RunSummary {
  id: string;
  strategy: string;
  symbol: string;
  config: Record<string, unknown>;
  metrics: Metrics;
  diagnostics: Record<string, unknown>;
  data_from: number | null;
  data_to: number | null;
  bars_used: number;
  created_at: string;
  engine_version?: number;
  legacy?: boolean;
  superseded_reason?: string | null;
  validation?: boolean;
}

export interface RunDetail extends RunSummary {
  trades: BacktestTrade[];
  equity: { ts: number; equity: number }[];
}

export interface BacktestTrade {
  id?: number;
  run_id?: string;
  run_symbol?: string;
  run_created?: string;
  symbol?: string;
  side: string;
  qty: number;
  entry_ts: number;
  entry_price: number;
  exit_ts: number;
  exit_price: number;
  pnl: number;
  return_pct: number;
  fees: number;
  exit_reason: string;
}

export interface Decision {
  id?: number;
  ts: string;
  actor: string;
  kind: string;
  summary: string;
  payload_json?: string;
}

export interface RiskView {
  limits: Record<string, number | string>;
  kill_switch: boolean;
  execution_gate: {
    mode: string;
    allow_order_submission: boolean;
    human_approval_required: boolean;
    delivery_enabled?: boolean;
  };
  data_watchdog: {
    checked_at: string;
    phase: string;
    status: string;
    stale_streams: number;
    missing_streams: number;
    streams: { symbol: string; timeframe: string; latest?: string; age_seconds?: number; status: string }[];
    note: string;
  };
  events: { id: number; ts: string; strategy: string; rule: string; severity: string; detail: string; resolved: number }[];
  decisions: Decision[];
  reconciliation: { status: string; ts?: string; note?: string; mismatches?: { symbol: string; broker_qty: number; ledger_qty: number }[] };
  eod_liquidation: { time_et: string; status: string; note: string };
}

export interface OrderCheckPayload {
  strategy: string;
  symbol: string;
  side: string;
  qty: number;
  price: number;
  idempotency: string;
  mode: string;
}

export interface OrderCheck {
  allowed: boolean;
  checks: { rule: string; passed: boolean; detail: string; severity: string }[];
  evaluated_at: string;
  violations?: { rule: string; passed: boolean; detail: string; severity: string }[];
}

export interface JournalView {
  decisions: Decision[];
  backtest_trades: BacktestTrade[];
  shadow_trades: Json[];
  account_checks: { account_id: string; ts: string; passed: number; detail: string }[];
  paper_orders: ExecutionOrder[];
  paper_fills: ExecutionFill[];
  broker_orders: BrokerOrder[];
  broker_fills: BrokerFill[];
  broker_sync: BrokerSyncRun | null;
  broker_reconciliation: BrokerReconciliation | null;
  broker_note?: string;
  note: string;
}

export interface BrokerOrder {
  broker_order_id: string;
  symbol: string;
  stock_name: string;
  side: string;
  qty: number;
  order_type: string;
  status: string;
  status_code: number;
  cum_qty: number;
  avg_fill_price: number | null;
  remark: string;
  create_ts: string;
  update_ts: string | null;
  create_us: number;
  observed_at: string;
}

export interface BrokerFill {
  broker_order_id: string;
  symbol: string;
  side: string;
  qty: number;
  price: number;
  filled_ts: string;
  filled_us: number;
  fee: number | null;
  fee_source: string;
  observed_at: string;
}

export interface BrokerSyncRun {
  ts: string;
  status: string;
  orders_seen: number;
  orders_new: number;
  fills_seen: number;
  fills_new: number;
  snapshot: string;
  error: string | null;
  duration_ms: number;
}

export interface BrokerPosition {
  symbol: string;
  qty: number;
  qty_avbl?: number | null;
  cost_price?: number | null;
  cur_price?: number | null;
  market_value?: number | null;
  profit?: number | null;
  today_turnover?: number | null;
}

export interface BrokerReconciliation {
  ts: string;
  status: string;
  routing: string;
  detail: {
    read_only: boolean;
    broker_as_of?: string;
    broker_positions: { symbol: string; qty: number }[];
    engine_ledger_positions: { symbol: string; qty: number }[];
    position_mismatches: { symbol: string; broker_qty: number; ledger_qty: number }[];
    broker_orders_not_routed_by_engine: string[];
    engine_orders_missing_at_broker: string[];
    cash_drift: number | null;
    agent_cash: { total_asset: number | null; cash: number | null; reported_at: string } | null;
    counts: { broker_orders: number; engine_orders: number; supervised_unrouted: number };
    note: string;
  };
}

export interface BrokerView {
  account: {
    account_id: string;
    market: string;
    as_of: string;
    total_asset: number | null;
    cash: number | null;
    market_value: number | null;
    buying_power: number | null;
    positions: BrokerPosition[];
    pnl_vs_start: number | null;
    source: string;
    read_only: boolean;
  } | null;
  orders: BrokerOrder[];
  fills: BrokerFill[];
  sync: BrokerSyncRun | null;
  reconciliation: BrokerReconciliation | null;
  fees_reported: boolean;
  note: string;
  paper_only: boolean;
}

export interface BrokerSyncResult {
  status: string;
  account_id: string;
  synced_at: string;
  orders: { seen: number; new: number };
  fills: { seen: number; new: number };
  snapshot: string;
  reconciliation: BrokerReconciliation | null;
  errors: string[];
  duration_ms: number;
  read_only: boolean;
}

export interface ExecutionIntentPayload {
  strategy: string;
  symbol: string;
  side: string;
  qty: number;
  price: number;
  idempotency?: string;
  order_type?: string;
  limit_price?: number | null;
}

export interface ExecutionCheck {
  rule: string;
  passed: boolean;
  detail: string;
  severity?: string;
}

export interface ExecutionOrder {
  id: number;
  idempotency: string;
  strategy: string;
  symbol: string;
  side: string;
  qty: number;
  order_type: string;
  limit_price: number | null;
  status: string;
  broker_order_id: string | null;
  broker_status: string | null;
  filled_qty: number;
  avg_fill_price: number | null;
  error: string | null;
  account_id: string | null;
  submitted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ExecutionFill {
  id: number;
  idempotency: string;
  broker_order_id: string | null;
  ts: string;
  qty: number;
  price: number;
  commission: number;
}

export interface ExecutionPosition {
  account_id: string;
  symbol: string;
  qty: number;
  avg_price: number;
  updated_at: string;
}

export interface ExecutionEvaluation {
  allowed: boolean;
  checks: ExecutionCheck[];
  violations: ExecutionCheck[];
  evaluated_at: string;
  reference?: { ts: number | null; close: number | null; age_seconds: number | null; phase: string };
}

export interface ExecutionProposal {
  strategy: string;
  symbol: string;
  action: string;
  side: string;
  qty: number;
  price: number;
  order_type: string;
  limit_price?: number | null;
  reason: string;
  idempotency: string;
  reference: Record<string, unknown>;
}

export interface ExecutionProposalsResult {
  proposals: ExecutionProposal[];
  status: string;
  reason?: string;
  capital?: number;
  per_symbol_capital?: number;
  stale?: string[];
  warming_up?: string[];
}

export interface ExecutionReconcile {
  status: string;
  checked_at: string;
  mismatches?: { symbol: string; broker_qty: number; ledger_qty: number }[];
  resolved_orders?: { idempotency: string; status: string; filled_qty: number }[];
  error?: string | null;
}

export interface ExecutionStatus {
  config: {
    account_id: string;
    market_id: number;
    mode: string;
    adapter: string;
    automation_enabled: boolean;
    allow_order_submission: boolean;
    delivery_enabled: boolean;
    limits: Record<string, number | string>;
  };
  preflight: { passed: boolean; checks: ExecutionCheck[] };
  scheduler: { status: string; last_tick: string | null; age_seconds?: number; cadence_minutes?: number };
  orders: ExecutionOrder[];
  fills: ExecutionFill[];
  positions: ExecutionPosition[];
  reconciliation: {
    ts?: string;
    status: string;
    note?: string;
    mismatches?: { symbol: string; broker_qty: number; ledger_qty: number }[];
    resolved_orders?: { idempotency: string; status: string; filled_qty: number }[];
  } | null;
  recent_decisions: Decision[];
  note: string;
}

export interface IntelligenceProposal {
  ts: string;
  bar_ts: number | null;
  bar_time_et: string | null;
  symbol: string;
  side: string;
  strategy: string;
  price: number;
  band_upper?: number | null;
  band_lower?: number | null;
  vwap: number | null;
  sigma: number | null;
  data_age_seconds: number | null;
  rationale: string;
  status: string;
}

export interface IntelligenceRunResult {
  status: string;
  run_id?: string | null;
  proposals?: IntelligenceProposal[];
  rejected?: { symbol: string; reason: string; age_seconds?: number | null }[];
  detail?: string;
  summary?: string;
}

export interface AgentsView {
  roster: { name: string; role: string; state: string }[];
  latest_intelligence: {
    id: string;
    status: string;
    started_at: string;
    summary: string;
    source: string;
    session_id?: string | null;
    credits?: number | null;
    proposals: IntelligenceProposal[];
    rejected: { symbol: string; reason: string; age_seconds?: number | null }[];
    bar_time_et: string | null;
    handoff?: { next: string; execution: string; ticket_path: string } | null;
  } | null;
  runs: {
    id: string;
    agent: string;
    role: string;
    status: string;
    started_at: string;
    finished_at: string | null;
    credits: number | null;
    summary: string;
    session_id: string | null;
    source: string;
  }[];
  deployments: Json[];
  connections: Record<string, string>;
  scheduling: Record<string, unknown>;
}

export interface IntelligenceView {
  news: NewsItem[];
  watchlist: WatchRow[];
  community: CommunitySentimentView | null;
  unusual_activity: VolumeAlert[];
  confirmations: Confirmation[];
  shadow: ShadowRun | null;
  source: IntelligenceSource | null;
  status: string;
  note: string;
}

export interface CommunitySentiment {
  symbol: string;
  status: string;
  posts?: number;
  positive?: number;
  negative?: number;
  neutral?: number;
  score?: number;
  samples?: { headline: string; sentiment: number }[];
  note?: string;
  error?: string;
}

export interface CommunitySentimentView {
  ts: string;
  symbols: CommunitySentiment[];
}

export interface NewsItem {
  id: number;
  ts: string;
  symbol: string | null;
  headline: string;
  source: string;
  url: string | null;
  sentiment: number | null;
  catalyst: string | null;
  confidence: number | null;
  precision?: string;
  catalysts?: string[];
  sentiment_terms?: string[];
}

export interface WatchRow {
  id: number;
  strategy: string;
  symbol: string;
  reason: string;
  confidence: number | null;
  active: number;
  updated_at: string;
}

export interface VolumeAlert {
  symbol: string;
  ts: number;
  time_of_day: string;
  volume: number;
  median_volume: number;
  ratio: number;
  price_change_pct: number | null;
  direction: "up" | "down";
}

export interface Confirmation {
  symbol: string;
  state: "long" | "short" | "none" | "no_data" | "insufficient_history";
  ts?: number;
  session?: string;
  close?: number;
  band_upper?: number;
  band_lower?: number;
  vwap?: number | null;
  is_session_close?: boolean;
  detail?: string;
}

export interface ShadowTrade {
  id?: number;
  symbol: string;
  side: string;
  qty: number;
  entry_ts: number;
  entry_price: number;
  exit_ts: number | null;
  exit_price: number | null;
  pnl: number | null;
  fees: number;
  reason?: string;
  exit_reason?: string;
}

export interface ShadowRun {
  run_id: string;
  status: string;
  created_at: string;
  note: string;
  metrics: Metrics & { capital?: number; notional_pct?: number; catalyst_window_hours?: number };
  trades: ShadowTrade[];
}

export interface IntelligenceSource {
  ts: string;
  collection: {
    status: string;
    sources?: string[];
    symbols: number;
    fetched: number;
    inserted: number;
    errors: Record<string, string>;
    reason?: string | null;
  };
  discovery: { status: string; errors: Record<string, string> };
  shadow_run: string | null;
}

export interface IntelligenceRefreshResult {
  collection: {
    status: string;
    sources?: string[];
    symbols: { symbol: string; items: number; inserted: number; skipped_undated: number }[];
    inserted: number;
    fetched: number;
    errors: Record<string, string>;
    reason?: string;
  };
  community: CommunitySentiment[];
  discovery: {
    status: string;
    movers: Record<string, { symbol: string; value: number | null }[]>;
    errors: Record<string, string>;
  };
  watchlist: WatchRow[];
  shadow: {
    run_id: string;
    status: string;
    metrics: Metrics;
    per_symbol: Record<string, { status: string; news_items: number; trades: number }>;
    trades: number;
    news_items_considered: number;
  } | null;
  view: IntelligenceView;
}

export interface AccountVerifyResult {
  account_id: string;
  passed: boolean;
  checks: { rule: string; passed: boolean; detail: string }[];
  funds: Record<string, unknown>;
}

export interface ImportResult {
  symbol: string;
  status: string;
  daily_rows?: number;
  intraday_rows?: number;
  error?: string;
  coverage?: Coverage;
}

export interface QoderRun {
  id: string;
  agent: string;
  agent_name: string | null;
  agent_version: number | null;
  role: string;
  status: string;
  started_at: string;
  finished_at: string | null;
  credits: number | null;
  summary: string;
  trigger: string | null;
}

export interface QoderRunsView {
  source: string;
  last_sync: { status: string; at: string; sessions?: number; error?: string } | null;
  totals: { runs: number; credits: number; agents: number };
  by_agent: { agent: string; role: string; runs: number; credits: number; scheduled: number; last_run: string | null }[];
  by_day: { day: string; runs: number; credits: number }[];
  recent: QoderRun[];
}

export interface QoderLesson {
  id: number;
  text: string;
  approved_at: string;
  active: number;
  recommendation: {
    id: number;
    title: string;
    kind: string;
    received_at: string;
    status: string;
    decided_at: string | null;
    decision_note: string | null;
    evidence: { metric: string; value: string; n: number; source: string }[];
  } | null;
}

export interface QoderLearningView {
  lessons: QoderLesson[];
  memory_citations: { role: string; session_date: string; lines: string[] }[];
  decisions: { id: number; kind: string; title: string; status: string; received_at: string; decided_at: string | null; decision_note: string | null }[];
}

export interface DreamView {
  as_of?: string;
  status?: string;
  error?: string;
  exits?: { at: string; strategy: string; symbol: string; side: string; qty: number; exit_price: number; latest: number; holding_instead: number; kind: string }[];
  exits_total_holding_instead?: number;
  blocked?: { day: string; symbol: string; kind: string; sleeve: string; close: number; latest: number; move_pct: number; entry_instead: number }[];
  blocked_total_entry_instead?: number;
  scout_bands?: { by_confidence: { group: string; n: number; right_way: number; avg_signed_move_pct: number }[] };
  lesson_evidence?: { lesson_id: number; text: string; approved: string; scored_picks_since: number; right_way_since: number; note: string }[];
}
