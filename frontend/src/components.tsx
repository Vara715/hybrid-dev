import { ReactNode } from "react";
import { layout, GNode } from "./graph";

const BADGE: Record<string, string> = {
  SUCCEEDED: "bg-emerald-500/15 text-emerald-600 dark:text-emerald-300",
  FAILED: "bg-red-500/15 text-red-600 dark:text-red-300",
  RUNNING: "bg-sky-500/15 text-sky-600 dark:text-sky-300",
  WAITING_APPROVAL: "bg-amber-500/15 text-amber-700 dark:text-amber-300",
  WAITING_QUOTA: "bg-fuchsia-500/15 text-fuchsia-700 dark:text-fuchsia-300",
  INTERRUPTED: "bg-orange-500/15 text-orange-700 dark:text-orange-300",
  PENDING: "bg-amber-500/15 text-amber-700 dark:text-amber-300",
  APPROVED: "bg-emerald-500/15 text-emerald-600 dark:text-emerald-300",
  REJECTED: "bg-red-500/15 text-red-600 dark:text-red-300",
};
export const Badge = ({ s }: { s: string }) => (
  <span className={`rounded px-2 py-0.5 text-xs font-medium ${BADGE[s] ?? "bg-slate-500/15 text-slate-600 dark:text-slate-300"}`}>{s}</span>
);

export const Card = ({ title, children, right }: { title?: string; children: ReactNode; right?: ReactNode }) => (
  <section className="rounded-lg border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
    {(title || right) && <div className="mb-3 flex items-center justify-between"><h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">{title}</h2>{right}</div>}
    {children}
  </section>
);

export const Btn = ({ children, onClick, kind = "default", disabled, label }: { children: ReactNode; onClick: () => void; kind?: "default" | "good" | "bad"; disabled?: boolean; label?: string }) => (
  <button type="button" aria-label={label} disabled={disabled} onClick={onClick}
    className={`rounded px-3 py-1 text-sm font-medium disabled:opacity-40 ${kind === "good" ? "bg-emerald-600 text-white hover:bg-emerald-500" : kind === "bad" ? "bg-red-600 text-white hover:bg-red-500" : "bg-slate-200 hover:bg-slate-300 dark:bg-slate-800 dark:hover:bg-slate-700"}`}>
    {children}
  </button>
);

export function State({ loading, error, empty, emptyText, children }: { loading: boolean; error: string | null; empty?: boolean; emptyText?: string; children: ReactNode }) {
  if (loading) return <p role="status" className="text-sm text-slate-500">Loading…</p>;
  if (error) return <p role="alert" className="rounded border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-600 dark:text-red-300">Could not load: {error}</p>;
  if (empty) return <p className="rounded border border-dashed border-slate-300 p-6 text-center text-sm text-slate-500 dark:border-slate-700">{emptyText ?? "Nothing here yet."}</p>;
  return <>{children}</>;
}

export function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead><tr className="border-b border-slate-200 text-xs uppercase text-slate-500 dark:border-slate-800">{head.map((h) => <th key={h} scope="col" className="px-2 py-2 font-medium">{h}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => <tr key={i} className="border-b border-slate-100 dark:border-slate-800/60">{r.map((c, j) => <td key={j} className="px-2 py-2 align-top">{c}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
}

const COLOR: Record<string, string> = { SUCCEEDED: "#10b981", FAILED: "#ef4444", RUNNING: "#0ea5e9", WAITING_APPROVAL: "#f59e0b", WAITING_QUOTA: "#d946ef", INTERRUPTED: "#f97316" };

export function Dag({ nodes, onPick, picked }: { nodes: GNode[]; onPick: (id: string) => void; picked: string | null }) {
  const placed = layout(nodes);
  const W = 150, H = 44, GX = 50, GY = 16;
  const pos = new Map(placed.map((n) => [n.id, { x: n.col * (W + GX) + 8, y: n.row * (H + GY) + 8 }]));
  const width = Math.max(...placed.map((n) => n.col), 0) * (W + GX) + W + 16;
  const height = Math.max(...placed.map((n) => n.row), 0) * (H + GY) + H + 16;
  return (
    <div className="overflow-x-auto">
      <svg role="img" aria-label="Task dependency graph" width={width} height={height}>
        {placed.flatMap((n) => n.deps.filter((d) => pos.has(d)).map((d) => {
          const a = pos.get(d)!, b = pos.get(n.id)!;
          return <path key={`${d}-${n.id}`} d={`M${a.x + W},${a.y + H / 2} C${a.x + W + 25},${a.y + H / 2} ${b.x - 25},${b.y + H / 2} ${b.x},${b.y + H / 2}`} fill="none" stroke="#64748b" strokeWidth={1.5} />;
        }))}
        {placed.map((n) => {
          const p = pos.get(n.id)!;
          return (
            <g key={n.id} transform={`translate(${p.x},${p.y})`} tabIndex={0} role="button" aria-label={`${n.key} ${n.state}`}
               onClick={() => onPick(n.id)} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && onPick(n.id)} className="cursor-pointer">
              <rect width={W} height={H} rx={8} fill="currentColor" className="text-white dark:text-slate-900" stroke={COLOR[n.state] ?? "#64748b"} strokeWidth={picked === n.id ? 3 : 1.5} />
              <text x={10} y={19} fontSize={12} fontWeight={600} fill="currentColor">{n.key.slice(0, 20)}</text>
              <text x={10} y={35} fontSize={10} fill={COLOR[n.state] ?? "#64748b"}>{n.state}</text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}
