import { ReactNode, useEffect, useState } from "react";
import { api, ApiError, Approval, Ev, TaskRow } from "./api";
import { Badge, Btn, Card, Dag, State, Table } from "./components";
import { useApi } from "./hooks";

type Say = (m: string) => void;
const fmt = (ts: number) => new Date(ts * 1000).toLocaleTimeString();

interface Notif { id: number; ts: number; kind: string; title: string; body: string | null; count: number; read: number }

function Notifications({ say }: { say: Say }) {
  const n = useApi<Notif[]>("/notifications?limit=10", 3000);
  return (
    <Card title="Notifications" right={<Btn onClick={async () => { await api("/notifications/read", { method: "POST" }); say("marked read"); n.reload(); }}>Mark all read</Btn>}>
      <State loading={n.loading} error={n.error} empty={!n.data?.length} emptyText="Nothing to report. Failures, approvals, quota problems and finished runs appear here.">
        <ul className="space-y-1 text-sm">{n.data?.map((x) => (
          <li key={x.id} className={x.read ? "text-slate-500" : "font-medium"}>{fmt(x.ts)} {x.title}{x.count > 1 && <span className="ml-1 rounded bg-slate-500/20 px-1 text-xs">×{x.count}</span>}
            {x.body && <span className="ml-2 text-xs text-slate-500">{x.body}</span>}</li>))}</ul>
      </State>
    </Card>
  );
}

export function Overview({ events, say }: { events: Ev[]; say: Say }) {
  const o = useApi<{ task_states: Record<string, number>; pending_approvals: number; projects: number; runs: number; scheduler_alive: boolean; active_brain?: { provider: string | null; model: string | null; tier: string | null; preferred: boolean; fallback: boolean; preferred_provider: string; reason: string } }>("/overview", 3000);
  return (
    <State loading={o.loading} error={o.error}>
      {o.data && (
        <div className="space-y-4">
          {!o.data.scheduler_alive && (
            <p role="status" className="rounded border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-700 dark:text-amber-300">
              No scheduler heartbeat. Tasks will not progress until <code>hybrid daemon</code> / <code>hybrid web</code> (or <code>hybrid dashboard --with-scheduler</code>) is running.
            </p>
          )}
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            {[["Projects", o.data.projects], ["Runs", o.data.runs], ["Pending approvals", o.data.pending_approvals], ["Running", o.data.task_states.RUNNING ?? 0]].map(([k, v]) => (
              <Card key={String(k)}><div className="text-3xl font-semibold">{v}</div><div className="text-xs uppercase text-slate-500">{k}</div></Card>
            ))}
          </div>
          <Card title="Active brain">
            {o.data.active_brain ? (
              <p className="text-sm">{o.data.active_brain.provider ? <>
                <b>{o.data.active_brain.provider}</b>{o.data.active_brain.model ? <> / <code>{o.data.active_brain.model}</code></> : null}
                {o.data.active_brain.fallback ? " (fallback)" : " (preferred)"}
                <span className="ml-2 text-xs text-slate-500">{o.data.active_brain.reason}</span>
              </> : <span className="text-slate-500">none — {o.data.active_brain.reason}</span>}</p>
            ) : <p className="text-sm text-slate-500">unavailable</p>}
          </Card>
          <Card title="Tasks by state">
            <State loading={false} error={null} empty={!Object.keys(o.data.task_states).length} emptyText="No tasks yet. Create a run with `hybrid run ...`.">
              <div className="flex flex-wrap gap-2">{Object.entries(o.data.task_states).map(([s, n]) => <span key={s} className="flex items-center gap-2"><Badge s={s} />{n}</span>)}</div>
            </State>
          </Card>
          <Notifications say={say} />
          <Card title="Recent events">
            <State loading={false} error={null} empty={!events.length} emptyText="No events received yet.">
              <ul className="space-y-1 font-mono text-xs">{events.slice(-8).reverse().map((e) => <li key={e.seq}>{fmt(e.ts)} {e.kind} {e.task_id ?? ""}</li>)}</ul>
            </State>
          </Card>
        </div>
      )}
    </State>
  );
}

interface RunRow { id: string; prompt: string; mode: string; profile: string; project_id: string }
interface Detail {
  task: { id: string; key: string; state: string; branch: string | null; assigned_provider: string | null; assigned_model: string | null; attempts: number; failure_context: string | null; spec: { title: string; description: string; risk: string; complexity: string; write_scope: string[]; acceptance: string[] } };
  deps: string[]; transitions: { from_state: string; to_state: string; reason: string; ts: number }[];
  verification: { id: number; command: string[]; status: string; exit_code: number; output: string }[];
  routing: { provider: string | null; model?: string | null; explanation: string[] }[];
  reviews: { attempt: number; provider: string | null; verdict: string; findings: string[]; note: string }[];
}

export function Runs({ say, providers }: { say: Say; providers: string[] }) {
  const runs = useApi<RunRow[]>("/runs", 4000);
  const [runId, setRunId] = useState<string | null>(null);
  const [taskId, setTaskId] = useState<string | null>(null);
  useEffect(() => { if (!runId && runs.data?.length) setRunId(runs.data[0].id); }, [runs.data, runId]);
  const tasks = useApi<TaskRow[]>(runId ? `/tasks?run_id=${runId}` : null, 2000);
  const [depMap, setDepMap] = useState<Record<string, string[]>>({});
  useEffect(() => {
    if (!tasks.data) return;
    Promise.all(tasks.data.map((t) => api<Detail>(`/tasks/${t.id}`).then((d) => [t.id, d.deps] as const)))
      .then((pairs) => {
        const keyToId = Object.fromEntries(tasks.data!.map((t) => [t.key, t.id]));
        setDepMap(Object.fromEntries(pairs.map(([id, ds]) => [id, ds.map((k) => keyToId[k]).filter(Boolean)])));
      }).catch(() => undefined);
  }, [tasks.data?.map((t) => t.id).join(",")]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="grid gap-4 lg:grid-cols-[260px_1fr]">
      <Card title="Runs">
        <State loading={runs.loading} error={runs.error} empty={!runs.data?.length} emptyText="No runs yet.">
          <ul className="space-y-1">{runs.data?.map((r) => (
            <li key={r.id}><button onClick={() => { setRunId(r.id); setTaskId(null); }} aria-current={runId === r.id}
              className={`w-full rounded px-2 py-1 text-left text-sm ${runId === r.id ? "bg-sky-500/15" : "hover:bg-slate-100 dark:hover:bg-slate-800"}`}>
              <div className="font-mono text-xs">{r.id} · {r.mode}</div><div className="truncate text-slate-500">{r.prompt}</div></button></li>))}</ul>
        </State>
      </Card>
      <div className="space-y-4">
        <Card title="Task graph">
          <State loading={tasks.loading} error={tasks.error} empty={!tasks.data?.length} emptyText="Select a run.">
            {tasks.data && <Dag nodes={tasks.data.map((t) => ({ id: t.id, key: t.key, state: t.state, deps: depMap[t.id] ?? [] }))} onPick={setTaskId} picked={taskId} />}
          </State>
        </Card>
        <Card title="Tasks">
          <State loading={tasks.loading} error={tasks.error} empty={!tasks.data?.length}>
            <Table head={["Task", "State", "Provider", "Tries", ""]} rows={(tasks.data ?? []).map((t) => [
              t.key, <Badge s={t.state} />, t.assigned_provider ?? "—", t.attempts, <Btn onClick={() => setTaskId(t.id)} label={`Inspect ${t.key}`}>Inspect</Btn>])} />
          </State>
        </Card>
        {taskId && <TaskPanel id={taskId} say={say} providers={providers} onChange={tasks.reload} />}
      </div>
    </div>
  );
}

function TaskPanel({ id, say, providers, onChange }: { id: string; say: Say; providers: string[]; onChange: () => void }) {
  const d = useApi<Detail>(`/tasks/${id}`, 2000);
  const [instr, setInstr] = useState("");
  const [diff, setDiff] = useState<string | null>(null);
  const act = async (path: string, body?: unknown) => {
    try { const r = await api<{ message?: string }>(`/tasks/${id}${path}`, { method: "POST", body }); say(r.message ?? "done"); onChange(); d.reload(); }
    catch (e) { say(e instanceof Error ? e.message : String(e)); }
  };
  return (
    <Card title="Task detail">
      <State loading={d.loading} error={d.error}>
        {d.data && (<div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2"><h3 className="text-lg font-semibold">{d.data.task.spec.title}</h3><Badge s={d.data.task.state} />
            <span className="text-xs text-slate-500">risk {d.data.task.spec.risk} · complexity {d.data.task.spec.complexity} · scope {d.data.task.spec.write_scope.join(", ")}{d.data.task.assigned_model ? ` · model ${d.data.task.assigned_model}` : ""}</span></div>
          <p className="whitespace-pre-wrap text-sm text-slate-600 dark:text-slate-300">{d.data.task.spec.description}</p>
          <div className="flex flex-wrap gap-2">
            <Btn onClick={() => act("/pause")}>Pause</Btn><Btn onClick={() => act("/unpause")}>Resume</Btn>
            <Btn kind="bad" onClick={() => act("/cancel")}>Cancel</Btn>
            <label className="flex items-center gap-1 text-sm">Pin to
              <select aria-label="Reassign provider" className="rounded border border-slate-300 bg-transparent px-1 py-0.5 dark:border-slate-700" defaultValue=""
                onChange={(e) => act("/reassign", { provider: e.target.value || null })}>
                <option value="">(auto)</option>{providers.map((p) => <option key={p} value={p}>{p}</option>)}</select></label>
            <Btn onClick={async () => { const r = await api<{ diff: string; note: string }>(`/tasks/${id}/diff`); setDiff(r.diff || r.note || "(no committed changes)"); }}>View diff</Btn>
          </div>
          <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (instr.trim()) { void act("/instruction", { text: instr }); setInstr(""); } }}>
            <input aria-label="Instruction for this task" value={instr} onChange={(e) => setInstr(e.target.value)} placeholder="Send an instruction (queued if the task is already running)"
              className="flex-1 rounded border border-slate-300 bg-transparent px-2 py-1 text-sm dark:border-slate-700" />
            <Btn onClick={() => { if (instr.trim()) { void act("/instruction", { text: instr }); setInstr(""); } }}>Send</Btn></form>
          <div><h4 className="mb-1 text-xs font-semibold uppercase text-slate-500">Routing decision</h4>
            <ul className="font-mono text-xs text-slate-600 dark:text-slate-400">{(d.data.routing[d.data.routing.length - 1]?.explanation ?? ["not routed yet"]).map((l, i) => <li key={i}>{l}</li>)}</ul></div>
          <div><h4 className="mb-1 text-xs font-semibold uppercase text-slate-500">Agent review</h4>
            <State loading={false} error={null} empty={!d.data.reviews.length} emptyText="No agent review (low-risk tasks use deterministic checks only).">
              <ul className="space-y-1 text-sm">{d.data.reviews.map((r, i) => (
                <li key={i}><Badge s={r.verdict.toUpperCase()} /> attempt {r.attempt} by {r.provider ?? "—"} {r.note && <span className="text-xs text-slate-500">({r.note})</span>}
                  {r.findings.length > 0 && <ul className="ml-4 list-disc text-xs text-slate-600 dark:text-slate-300">{r.findings.map((f, j) => <li key={j}>{f}</li>)}</ul>}</li>))}</ul></State></div>
          <div><h4 className="mb-1 text-xs font-semibold uppercase text-slate-500">Verification</h4>
            <State loading={false} error={null} empty={!d.data.verification.length} emptyText="No verification run yet.">
              <ul className="space-y-1 text-sm">{d.data.verification.map((v) => <li key={v.id}><Badge s={v.status.toUpperCase()} /> <code>{v.command.join(" ")}</code> (exit {v.exit_code})</li>)}</ul></State></div>
          <div><h4 className="mb-1 text-xs font-semibold uppercase text-slate-500">History</h4>
            <ol className="space-y-1 text-xs">{d.data.transitions.map((t, i) => <li key={i}>{fmt(t.ts)} {t.from_state} → <b>{t.to_state}</b> {t.reason && <span className="text-slate-500">— {t.reason}</span>}</li>)}</ol></div>
          {diff !== null && <pre className="max-h-72 overflow-auto rounded bg-slate-100 p-2 text-xs dark:bg-slate-950">{diff}</pre>}
        </div>)}
      </State>
    </Card>
  );
}

export function Approvals({ say }: { say: Say }) {
  const a = useApi<Approval[]>("/approvals", 2000);
  const decide = async (id: string, d: "approve" | "reject") => {
    try { await api(`/approvals/${id}/${d}`, { method: "POST" }); say(`${d}d ${id} — the scheduler will apply it`); a.reload(); }
    catch (e) { say(e instanceof Error ? e.message : String(e)); }
  };
  return (
    <Card title="Approvals">
      <State loading={a.loading} error={a.error} empty={!a.data?.length} emptyText="No approval requests.">
        <Table head={["Action", "Risk", "Status", "Details", ""]} rows={(a.data ?? []).map((x) => [
          x.action, x.risk ?? "—", <Badge s={x.status} />, <span className="text-slate-500">{x.description}</span>,
          x.status === "PENDING" ? <span className="flex gap-2"><Btn kind="good" onClick={() => decide(x.id, "approve")} label={`Approve ${x.id}`}>Approve</Btn><Btn kind="bad" onClick={() => decide(x.id, "reject")} label={`Reject ${x.id}`}>Reject</Btn></span> : ""])} />
      </State>
    </Card>
  );
}

interface Cap { installed: boolean; version: string | null; execution: string; status: string; authenticated: boolean | null; notes: string[] }
export function Providers({ data, loading, error }: { data: Record<string, Cap> | null; loading: boolean; error: string | null }) {
  const rows = Object.entries(data ?? {});
  return (
    <Card title="Providers">
      <State loading={loading} error={error} empty={!rows.length} emptyText="No providers enabled (the daemon discovers them at startup).">
        <Table head={["Provider", "Installed", "Execution", "Status", "Auth", "Notes"]} rows={rows.map(([k, v]) => [k, v.installed ? "yes" : "no", v.execution, v.status,
          v.authenticated === null ? "unknown" : String(v.authenticated), <span className="text-slate-500">{v.notes.join("; ")}</span>])} />
      </State>
    </Card>
  );
}

interface ModelRecord {
  provider: string; model: string; catalogued: boolean; available: boolean; auth_required: boolean | null;
  pricing_status: string; free: boolean; qualified: boolean; experimental: boolean; enabled: boolean;
  tool_calling: string; reasoning: string; input_types: string[]; context_limit: number | null;
  reliability: number | null; avg_duration: number | null; rate_limited_until: number | null;
  last_success: number | null; last_failure: number | null; privacy: string; notes: string[];
}
interface ProviderModels {
  enabled: boolean; tier: string; installed: boolean; execution: string; authenticated: boolean | null;
  status: string; discovered: string[]; configured: string | null; preferred_models: string[];
  disabled_models: string[]; max_concurrency: number; models: ModelRecord[];
}
export function Models({ say }: { say?: Say }) {
  const m = useApi<Record<string, ProviderModels>>("/models", 5000);
  const b = useApi<{ active_brain: { provider: string | null; model: string | null; tier: string | null; preferred: boolean; fallback: boolean; preferred_provider: string; reason: string }; routing: { preferred_lead: string; preferred_senior: string; preferred_worker: string } }>("/brain", 5000);
  const toggle = async (provider: string, model: string, enabled: boolean) => {
    try { await api(`/models/${encodeURIComponent(provider)}`, { method: "PATCH", body: { model, enabled } }); say?.(`${enabled ? "enabled" : "disabled"} ${model}`); m.reload(); }
    catch (e) { say?.(e instanceof Error ? e.message : String(e)); }
  };
  const discover = async () => {
    try { const r = await api<{ changed: number }>("/models/discover", { method: "POST" }); say?.(`discovered ${r.changed} model record(s)`); m.reload(); b.reload(); }
    catch (e) { say?.(e instanceof Error ? e.message : String(e)); }
  };
  const qualify = async (provider: string, model: string) => {
    try { await api("/models/qualify", { method: "POST", body: { provider, model, suite: "standard" } }); say?.(`qualification started for ${model}`); m.reload(); }
    catch (e) { say?.(e instanceof Error ? e.message : String(e)); }
  };
  const reset = async (provider: string, model: string, stats = false) => {
    try { await api("/models/reset", { method: "POST", body: { provider, model, stats } }); say?.(`reset ${model}${stats ? " statistics" : " cooldown"}`); m.reload(); }
    catch (e) { say?.(e instanceof Error ? e.message : String(e)); }
  };
  const now = Date.now() / 1000;
  const rows: ReactNode[][] = [];
  for (const [provider, p] of Object.entries(m.data ?? {})) {
    for (const r of p.models) {
      const cooldown = r.rate_limited_until && r.rate_limited_until > now ? `${Math.ceil(r.rate_limited_until - now)}s` : "—";
      rows.push([
        provider, <span className="font-mono text-xs">{r.model}</span>, r.pricing_status,
        r.free ? "yes" : "no", r.qualified ? "yes" : "no", r.experimental ? "yes" : "no",
        r.available ? "yes" : "no", r.enabled ? "yes" : "no",
        r.reliability === null ? "—" : r.reliability.toFixed(2),
        `${r.tool_calling} / ${r.reasoning}`, r.context_limit ? r.context_limit.toLocaleString() : "unknown", cooldown,
        <span className="flex flex-wrap gap-1">
          <Btn onClick={() => void toggle(provider, r.model, !r.enabled)}>{r.enabled ? "Disable" : "Enable"}</Btn>
          <Btn onClick={() => void qualify(provider, r.model)} disabled={!r.free && !r.qualified} label={`Qualify ${r.model}`}>Qualify</Btn>
          <Btn onClick={() => void reset(provider, r.model)}>Reset cooldown</Btn>
        </span>,
      ]);
    }
  }
  return (
    <div className="space-y-4">
      <Card title="Active brain" right={<Btn onClick={() => void discover()}>Discover models</Btn>}>
        {b.data ? <p className="text-sm">{b.data.active_brain.provider ? <>
          <b>{b.data.active_brain.provider}</b>{b.data.active_brain.model ? <> / <code>{b.data.active_brain.model}</code></> : null}
          {b.data.active_brain.fallback ? " (fallback)" : " (preferred)"}
          <span className="ml-2 text-xs text-slate-500">{b.data.active_brain.reason}</span>
        </> : <span className="text-slate-500">none — {b.data.active_brain.reason}</span>}
          <span className="ml-3 text-xs text-slate-500">preferred {b.data.routing.preferred_lead} · senior {b.data.routing.preferred_senior} · worker {b.data.routing.preferred_worker}</span>
        </p> : <p className="text-sm text-slate-500">Loading…</p>}
      </Card>
      <Card title="Model catalogue">
        <State loading={m.loading} error={m.error} empty={!rows.length} emptyText="No models discovered yet. Use Discover models or `hybrid models discover`.">
          <Table head={["Provider", "Model", "Pricing", "Free", "Qualified", "Experimental", "Available", "Enabled", "Reliability", "Tools / reasoning", "Context", "Cooldown", ""]} rows={rows} />
        </State>
        <p className="mt-2 text-xs text-slate-500">Pricing and availability come from catalogue metadata; reliability is local verified performance. Qualification runs real isolated tasks and is started only on explicit request.</p>
      </Card>
    </div>
  );
}

export function Quota() {
  const q = useApi<{ local: Record<string, { available: boolean; reason: string | null; retry_after_local_estimate: number | null; confirmed_by_provider: boolean }> }>("/quota", 3000);
  const rows = Object.entries(q.data?.local ?? {});
  return (
    <Card title="Quota (local signals)">
      <p className="mb-3 text-sm text-slate-500">Confirmed provider quota: <b>unknown</b>. Providers do not report remaining credits to HybridDev; the values below are cooldowns derived from observed rate-limit / exhaustion responses.</p>
      <State loading={q.loading} error={q.error} empty={!rows.length} emptyText="No rate-limit or quota events observed.">
        <Table head={["Provider", "Available", "Reason", "Local retry estimate", "Confirmed"]} rows={rows.map(([k, v]) => [k, v.available ? "yes" : "no", v.reason ?? "—",
          v.retry_after_local_estimate ? new Date(v.retry_after_local_estimate * 1000).toLocaleTimeString() : "—", "no"])} />
      </State>
    </Card>
  );
}

export function Analytics({ say }: { say?: Say }) {
  const a = useApi<{
    provider_stats: { provider: string; category: string; success: number; total: number; n: number; avg_duration: number | null }[];
    attempts: { provider: string; outcome: string | null; n: number }[];
    per_project?: { project_id: string; name: string; tasks: number; succeeded: number; failed: number; retries: number; escalations: number; avg_task_duration: number | null }[];
    calls_last_24h?: Record<string, number>;
    note: string;
  }>("/analytics", 5000);
  const maxN = Math.max(1, ...(a.data?.attempts.map((x) => x.n) ?? [1]));
  const download = async (format: "json" | "csv") => {
    try {
      const token = localStorage.getItem("hybriddev.token") ?? "";
      const res = await fetch(`/api/v1/analytics?format=${format}`, { headers: { Authorization: `Bearer ${token}` } });
      if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `hybriddev-analytics.${format}`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      say?.(e instanceof Error ? e.message : String(e));
    }
  };
  return (
    <div className="space-y-4">
      <Card title="Verified success (recency-weighted)" right={<span className="flex gap-2"><Btn onClick={() => void download("json")}>Export JSON</Btn><Btn onClick={() => void download("csv")}>Export CSV</Btn></span>}>
        <State loading={a.loading} error={a.error} empty={!a.data?.provider_stats.length} emptyText="No completed tasks yet — nothing to learn from.">
          <Table head={["Provider", "Category", "Samples", "Weighted success", "Avg duration"]} rows={(a.data?.provider_stats ?? []).map((s) => [s.provider, s.category, s.n,
            `${((s.success / s.total) * 100).toFixed(0)}%`, s.avg_duration ? `${s.avg_duration.toFixed(1)}s` : "—"])} />
        </State>
      </Card>
      <Card title="Per-project metrics">
        <State loading={a.loading} error={a.error} empty={!a.data?.per_project?.length} emptyText="No registered projects yet.">
          <Table head={["Project", "Tasks", "Succeeded", "Failed", "Retries", "Escalations", "Avg duration"]} rows={(a.data?.per_project ?? []).map((p) => [
            p.name, p.tasks ?? 0, p.succeeded ?? 0, p.failed ?? 0, p.retries ?? 0, p.escalations ?? 0,
            p.avg_task_duration ? `${p.avg_task_duration.toFixed(1)}s` : "—"])} />
        </State>
      </Card>
      <Card title="Attempt outcomes">
        <State loading={a.loading} error={a.error} empty={!a.data?.attempts.length}>
          <ul className="space-y-1">{a.data?.attempts.map((x, i) => (
            <li key={i} className="flex items-center gap-2 text-sm"><span className="w-40 truncate">{x.provider} · {x.outcome ?? "open"}</span>
              <div className="h-3 rounded bg-sky-500" style={{ width: `${(x.n / maxN) * 60}%` }} role="img" aria-label={`${x.n} attempts`} /><span>{x.n}</span></li>))}</ul>
        </State>
        <p className="mt-3 text-xs text-slate-500">{a.data?.note}</p>
      </Card>
    </div>
  );
}

export function Memory({ say }: { say: Say }) {
  const m = useApi<{ id: string; scope: string; project_id: string | null; key: string; value: string; include_in_context: number; revision: string | null; created_at: number }[]>("/memory");
  const projects = useApi<{ id: string; name: string }[]>("/projects");
  const [scope, setScope] = useState<"global" | "project">("global");
  const [projectId, setProjectId] = useState("");
  const [key, setKey] = useState("");
  const [value, setValue] = useState("");
  const [share, setShare] = useState(false);
  const save = async () => {
    try {
      await api("/memory", {
        method: "POST",
        body: { key, value, scope, project_id: scope === "project" ? projectId || null : null, include_in_context: share },
      });
      setKey(""); setValue(""); setShare(false); say("saved memory entry"); m.reload();
    } catch (e) { say(e instanceof Error ? e.message : String(e)); }
  };
  return (
    <div className="space-y-4">
      <Card title="Add memory">
        <form className="grid gap-2 md:grid-cols-2" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <label className="text-sm">Scope
            <select aria-label="Memory scope" value={scope} onChange={(e) => setScope(e.target.value as "global" | "project")} className="mt-1 w-full rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700">
              <option value="global">global</option><option value="project">project</option></select></label>
          {scope === "project" && (
            <label className="text-sm">Project
              <select aria-label="Memory project" value={projectId} onChange={(e) => setProjectId(e.target.value)} className="mt-1 w-full rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700">
                <option value="">Select project…</option>{projects.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
          )}
          <label className="text-sm">Key<input aria-label="Memory key" value={key} onChange={(e) => setKey(e.target.value)} className="mt-1 w-full rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" /></label>
          <label className="text-sm">Value<input aria-label="Memory value" value={value} onChange={(e) => setValue(e.target.value)} className="mt-1 w-full rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" /></label>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={share} onChange={(e) => setShare(e.target.checked)} /> Include in task context</label>
          <div><Btn kind="good" onClick={() => void save()} disabled={!key.trim() || !value.trim() || (scope === "project" && !projectId)}>Save memory</Btn></div>
        </form>
      </Card>
      <Card title="Memory">
        <State loading={m.loading} error={m.error} empty={!m.data?.length} emptyText="No memory entries. Add one above or with `hybrid memory add KEY VALUE`.">
          <Table head={["Scope", "Key", "Value", "Context", ""]} rows={(m.data ?? []).map((e) => [
            e.scope, e.key, e.value, e.include_in_context ? "yes" : "local",
            <Btn kind="bad" onClick={async () => { await api(`/memory/${e.id}`, { method: "DELETE" }); say("deleted"); m.reload(); }} label={`Delete ${e.key}`}>Delete</Btn>])} />
        </State>
      </Card>
    </div>
  );
}

export function Live({ events, conn }: { events: Ev[]; conn: string }) {
  return (
    <Card title="Live events" right={<span className="text-xs text-slate-500">connection: {conn}</span>}>
      <State loading={false} error={null} empty={!events.length} emptyText="Waiting for events…">
        <ol className="max-h-[70vh] space-y-0.5 overflow-auto font-mono text-xs" aria-live="polite">{events.slice().reverse().map((e) => (
          <li key={e.seq}><span className="text-slate-500">{e.seq} {fmt(e.ts)}</span> <b>{e.kind}</b> {e.task_id ?? ""} {JSON.stringify(e.payload).slice(0, 160)}</li>))}</ol>
      </State>
    </Card>
  );
}

export function Settings({ say }: { say?: Say }) {
  const s = useApi<{
    optimization?: { profile: string; learning_enabled: boolean };
    routing?: { preferred_lead: string; preferred_worker: string; automatic_fallback: boolean };
    notifications?: { desktop: boolean; dedupe_window_seconds: number };
    [k: string]: unknown;
  }>("/settings");
  const p = useApi<{ id: string; name: string; root: string; priority: number }[]>("/projects");
  const [root, setRoot] = useState("");
  const [name, setName] = useState("");
  const [priority, setPriority] = useState(5);
  const [profile, setProfile] = useState("balanced");
  const [lead, setLead] = useState("codex");
  const [worker, setWorker] = useState("antigravity");
  const [learning, setLearning] = useState(true);
  const [fallback, setFallback] = useState(true);
  const [desktopNotif, setDesktopNotif] = useState(false);
  useEffect(() => {
    if (!s.data) return;
    if (s.data.optimization) {
      setProfile(s.data.optimization.profile);
      setLearning(s.data.optimization.learning_enabled);
    }
    if (s.data.routing) {
      setLead(s.data.routing.preferred_lead);
      setWorker(s.data.routing.preferred_worker);
      setFallback(s.data.routing.automatic_fallback);
    }
    if (s.data.notifications) setDesktopNotif(s.data.notifications.desktop);
  }, [s.data]);
  const savePrefs = async () => {
    try {
      await api("/settings", {
        method: "PATCH",
        body: {
          optimization: { profile, learning_enabled: learning },
          routing: { preferred_lead: lead.trim(), preferred_worker: worker.trim(), automatic_fallback: fallback },
          notifications: { desktop: desktopNotif },
        },
      });
      say?.("preferences saved"); s.reload();
    } catch (e) { say?.(e instanceof Error ? e.message : String(e)); }
  };
  const register = async () => {
    try {
      await api("/projects", { method: "POST", body: { root, name: name.trim() || null, priority } });
      setRoot(""); setName(""); setPriority(5); say?.("project registered"); p.reload();
    } catch (e) { say?.(e instanceof Error ? e.message : String(e)); }
  };
  const setPrio = async (id: string, prio: number) => {
    try {
      await api(`/projects/${id}/priority`, { method: "PATCH", body: { priority: prio } });
      say?.(`updated priority to ${prio}`); p.reload();
    } catch (e) { say?.(e instanceof Error ? e.message : String(e)); }
  };
  return (
    <div className="space-y-4">
      <Card title="Runtime preferences">
        <form className="grid gap-3 md:grid-cols-3" onSubmit={(e) => { e.preventDefault(); void savePrefs(); }}>
          <label className="text-sm">Optimization profile
            <select aria-label="Optimization profile" value={profile} onChange={(e) => setProfile(e.target.value)} className="mt-1 w-full rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700">
              {["balanced", "quality-first", "speed-first", "quota-saving", "manual"].map((v) => <option key={v} value={v}>{v}</option>)}</select></label>
          <label className="text-sm">Preferred lead<input aria-label="Preferred lead" value={lead} onChange={(e) => setLead(e.target.value)} className="mt-1 w-full rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" /></label>
          <label className="text-sm">Preferred worker<input aria-label="Preferred worker" value={worker} onChange={(e) => setWorker(e.target.value)} className="mt-1 w-full rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" /></label>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={learning} onChange={(e) => setLearning(e.target.checked)} /> Adaptive learning</label>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={fallback} onChange={(e) => setFallback(e.target.checked)} /> Automatic fallback</label>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={desktopNotif} onChange={(e) => setDesktopNotif(e.target.checked)} /> Desktop notifications</label>
          <div><Btn kind="good" onClick={() => void savePrefs()}>Save preferences</Btn></div>
        </form>
        <p className="mt-2 text-xs text-slate-500">Security, budget, server, provider executables, and verification profiles remain config-file-only.</p>
      </Card>
      <Card title="Projects">
        <form className="mb-3 flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); void register(); }}>
          <label className="flex-1 text-sm">Directory path<input aria-label="Project directory" value={root} onChange={(e) => setRoot(e.target.value)} placeholder="/path/to/project" className="mt-1 w-full rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" /></label>
          <label className="text-sm">Name<input aria-label="Project name" value={name} onChange={(e) => setName(e.target.value)} placeholder="(optional)" className="mt-1 rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" /></label>
          <label className="text-sm">Priority (0–10)<input aria-label="Project priority" type="number" min={0} max={10} value={priority} onChange={(e) => setPriority(Number(e.target.value))} className="mt-1 w-20 rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" /></label>
          <Btn kind="good" onClick={() => void register()} disabled={!root.trim()}>Register</Btn>
        </form>
        <State loading={p.loading} error={p.error} empty={!p.data?.length} emptyText="No projects registered.">
          <Table head={["Name", "Priority", "Root"]} rows={(p.data ?? []).map((x) => [
            x.name,
            <select aria-label={`Priority for ${x.name}`} value={x.priority} onChange={(e) => void setPrio(x.id, Number(e.target.value))} className="rounded border border-slate-300 bg-transparent px-1 py-0.5 text-sm dark:border-slate-700">
              {Array.from({ length: 11 }, (_, i) => <option key={i} value={i}>{i}</option>)}</select>,
            <code>{x.root}</code>])} /></State></Card>
      <Card title="Effective configuration (read-only)">
        <p className="mb-2 text-sm text-slate-500">Edit <code>~/.config/hybriddev/config.yaml</code> (or the platform equivalent) or <code>.hybriddev/config.yaml</code> in a project. Changes are validated when loaded.</p>
        <State loading={s.loading} error={s.error}><pre className="max-h-96 overflow-auto rounded bg-slate-100 p-3 text-xs dark:bg-slate-950">{JSON.stringify(s.data, null, 2)}</pre></State>
      </Card>
    </div>
  );
}

interface WfInfo { origin: string; description?: string; stages?: number; error?: string; inputs?: Record<string, { description: string; required: boolean; default: string | null; type: string }> }

export function Workflows({ say }: { say: Say }) {
  const projects = useApi<{ id: string; name: string; root: string }[]>("/projects");
  const [sel, setSel] = useState<string | null>(null);
  const [root, setRoot] = useState("");
  const wfs = useApi<Record<string, WfInfo>>(root ? `/workflows?project_root=${encodeURIComponent(root)}` : "/workflows");
  const [vals, setVals] = useState<Record<string, string>>({});
  const [yaml, setYaml] = useState("");
  const [pending, setPending] = useState<string[][] | null>(null);
  const info = sel ? wfs.data?.[sel] : undefined;
  useEffect(() => { if (!root && projects.data?.length) setRoot(projects.data[0].root); }, [projects.data, root]);
  const requestKey = JSON.stringify([root, sel, vals]);
  const [review, setReview] = useState<{ key: string; id: string; commands: string[][] } | null>(null);
  const run = async (trust = false) => {
    try {
      const r = await api<{ run_id: string }>(`/workflows/${sel}/run`, { method: "POST", body: { project_root: root, inputs: vals, trust_commands: trust, review_id: trust && review?.key === requestKey ? review.id : null } });
      setReview(null);
      say(`started run ${r.run_id} - see Runs & tasks`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        const detail = e.detail as { error?: string; commands?: string[][]; review_id?: string } | undefined;
        if (detail?.error === "workflow_review_required" && detail.review_id && Array.isArray(detail.commands)) {
          setReview({ key: requestKey, id: detail.review_id, commands: detail.commands });
          return;
        }
      }
      say(e instanceof Error ? e.message : String(e));
    }
  };
  const imp = async (confirm: boolean) => {
    try {
      const r = await api<{ imported: boolean; needs_confirmation?: boolean; commands: string[][]; name?: string }>("/workflows/import", { method: "POST", body: { yaml, confirm_commands: confirm } });
      if (r.imported) { say(`imported ${r.name}`); setPending(null); setYaml(""); wfs.reload(); } else setPending(r.commands);
    } catch (e) { say(e instanceof Error ? e.message : String(e)); }
  };
  return (
    <div className="grid gap-4 lg:grid-cols-[300px_1fr]">
      <Card title="Workflows">
        <State loading={wfs.loading} error={wfs.error} empty={!Object.keys(wfs.data ?? {}).length}>
          <ul className="space-y-1">{Object.entries(wfs.data ?? {}).map(([k, v]) => (
            <li key={k}><button onClick={() => { setSel(k); setVals({}); }} aria-current={sel === k}
              className={`w-full rounded px-2 py-1 text-left text-sm ${sel === k ? "bg-sky-500/15" : "hover:bg-slate-100 dark:hover:bg-slate-800"}`}>
              <div className="font-medium">{k} <span className="text-xs text-slate-500">({v.origin})</span></div>
              <div className="truncate text-xs text-slate-500">{v.error ?? v.description}</div></button></li>))}</ul>
        </State>
      </Card>
      <div className="space-y-4">
        <Card title={sel ? `Run: ${sel}` : "Run a workflow"}>
          {!info || info.error ? <p className="text-sm text-slate-500">Select a workflow.</p> : (
            <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void run(false); }}>
              <label className="block text-sm">Project root
                <input aria-label="Project root" list="projroots" value={root} onChange={(e) => setRoot(e.target.value)} className="mt-1 w-full rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" />
                <datalist id="projroots">{projects.data?.map((p) => <option key={p.id} value={p.root} />)}</datalist></label>
              {Object.entries(info.inputs ?? {}).map(([k, d]) => (
                <label key={k} className="block text-sm">{k}{d.required && <span className="text-red-500"> *</span>} <span className="text-xs text-slate-500">{d.description}{d.type === "command" ? " (command, run without a shell)" : ""}</span>
                  <input aria-label={k} value={vals[k] ?? ""} placeholder={d.default ?? ""} onChange={(e) => setVals({ ...vals, [k]: e.target.value })} className="mt-1 w-full rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" /></label>))}
              <Btn kind="good" onClick={() => void run(false)}>Start run</Btn>
              {review?.key === requestKey && <div role="alert" className="space-y-2">
                <p>Review the verification commands for this workflow.</p>
                <ul>{review.commands.map((cmd, i) => <li key={i}><code>{JSON.stringify(cmd)}</code></li>)}</ul>
                <Btn onClick={() => void run(true)}>Approve and run</Btn>
              </div>}
            </form>)}
        </Card>
        <Card title="Import a workflow (YAML)">
          <textarea aria-label="Workflow YAML" value={yaml} onChange={(e) => { setYaml(e.target.value); setPending(null); }} rows={8} className="w-full rounded border border-slate-300 bg-transparent p-2 font-mono text-xs dark:border-slate-700" placeholder="version: 1&#10;name: my-flow&#10;stages: ..." />
          {pending && (<div role="alert" className="my-2 rounded border border-amber-500/40 bg-amber-500/10 p-2 text-sm"><p>Importing means you trust these commands to run in your projects:</p>
            <ul className="font-mono text-xs">{pending.map((c, i) => <li key={i}>{c.join(" ")}</li>)}</ul>
            <Btn kind="bad" onClick={() => void imp(true)}>I reviewed them - import</Btn></div>)}
          <div className="mt-2"><Btn onClick={() => void imp(false)} disabled={!yaml.trim()}>Validate &amp; import</Btn></div>
        </Card>
      </div>
    </div>
  );
}

export function Plugins() {
  const p = useApi<{ plugins: Record<string, { path: string; status: string }>; errors: string[]; note: string }>("/plugins");
  const rows = Object.entries(p.data?.plugins ?? {});
  return (
    <Card title="Plugins (trusted in-process code)">
      <State loading={p.loading} error={p.error} empty={!rows.length} emptyText="No plugins trusted. Use `hybrid plugin install FILE --yes` after reviewing the code.">
        <Table head={["Name", "Status", "Path"]} rows={rows.map(([k, v]) => [k, v.status, <code>{v.path}</code>])} />
      </State>
      {!!p.data?.errors.length && <ul role="alert" className="mt-2 text-xs text-red-500">{p.data.errors.map((e, i) => <li key={i}>{e}</li>)}</ul>}
      <p className="mt-2 text-xs text-slate-500">{p.data?.note}</p>
    </Card>
  );
}
