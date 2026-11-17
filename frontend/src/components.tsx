import type { ReactNode } from "react";

export function Card({
  title,
  action,
  children,
  className = "",
}: {
  title?: string;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`card ${className}`}>
      {(title || action) && (
        <header className="card-head">
          {title && <h2>{title}</h2>}
          {action}
        </header>
      )}
      {children}
    </section>
  );
}

export function Stat({
  label,
  value,
  hint,
  tone = "neutral",
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  tone?: "neutral" | "positive" | "negative" | "warning";
}) {
  return (
    <div className={`stat stat-${tone}`}>
      <span className="stat-label">{label}</span>
      <strong className="stat-value">{value}</strong>
      {hint && <span className="stat-hint">{hint}</span>}
    </div>
  );
}

export function Badge({ tone, children }: { tone: "green" | "red" | "amber" | "blue" | "gray"; children: ReactNode }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <div className="empty-mark" aria-hidden="true" />
      <strong>{title}</strong>
      {children && <p>{children}</p>}
    </div>
  );
}

export interface ChartPoint {
  ts: number;
  value: number;
}

export function LineChart({
  points,
  height = 220,
  initial,
  formatValue = (v: number) => v.toFixed(0),
}: {
  points: ChartPoint[];
  height?: number;
  initial?: number;
  formatValue?: (value: number) => string;
}) {
  if (points.length < 2) return null;
  const width = 640;
  const padX = 8;
  const padTop = 14;
  const padBottom = 20;
  const values = points.map((p) => p.value);
  if (initial !== undefined) values.push(initial);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const x = (i: number) => padX + (i / (points.length - 1)) * (width - padX * 2);
  const y = (v: number) => padTop + (1 - (v - min) / span) * (height - padTop - padBottom);
  const line = points.map((p, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)},${y(p.value).toFixed(1)}`).join(" ");
  const area = `${line} L${x(points.length - 1).toFixed(1)},${height - padBottom} L${padX},${height - padBottom} Z`;
  const rising = points[points.length - 1].value >= points[0].value;
  const stroke = rising ? "var(--green)" : "var(--red)";
  const first = points[0].ts;
  const last = points[points.length - 1].ts;
  return (
    <div className="chart">
      <div className="chart-axis">
        <span>{formatValue(max)}</span>
        <span>{formatValue(min)}</span>
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" role="img" aria-label="Equity curve">
        <defs>
          <linearGradient id="area" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={stroke} stopOpacity="0.22" />
            <stop offset="100%" stopColor={stroke} stopOpacity="0" />
          </linearGradient>
        </defs>
        {[0.25, 0.5, 0.75].map((f) => (
          <line key={f} x1={padX} x2={width - padX} y1={padTop + f * (height - padTop - padBottom)} y2={padTop + f * (height - padTop - padBottom)} className="chart-grid" />
        ))}
        {initial !== undefined && y(initial) >= padTop && y(initial) <= height - padBottom && (
          <line x1={padX} x2={width - padX} y1={y(initial)} y2={y(initial)} className="baseline" />
        )}
        <path d={area} fill="url(#area)" />
        <path d={line} fill="none" stroke={stroke} strokeWidth="1.6" />
      </svg>
      <div className="chart-foot">
        <span>{new Date(first * 1000).toLocaleDateString("en-US", { month: "short", day: "2-digit" })}</span>
        <span>{new Date(last * 1000).toLocaleDateString("en-US", { month: "short", day: "2-digit", year: "numeric" })}</span>
      </div>
    </div>
  );
}

export function Row({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="kv">
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

export function Notice({ tone = "info", children }: { tone?: "info" | "warn" | "error"; children: ReactNode }) {
  return <div className={`notice notice-${tone}`}>{children}</div>;
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return <div className="loading">{label}…</div>;
}
