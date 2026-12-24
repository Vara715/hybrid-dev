import { useEffect, useState } from "react";
import { clearToken, getToken, setToken } from "./api";
import { Overview, Runs, Approvals, Providers, Models, Quota, Analytics, Memory, Live, Settings, Workflows, Plugins } from "./pages";
import { useApi, useEvents, useToast } from "./hooks";

const NAV = [["overview", "Overview"], ["runs", "Runs & tasks"], ["workflows", "Workflows"], ["approvals", "Approvals"], ["providers", "Providers"], ["models", "Models"], ["quota", "Quota"],
  ["analytics", "Analytics"], ["memory", "Memory"], ["plugins", "Plugins"], ["live", "Live"], ["settings", "Settings"]] as const;

const route = () => (location.hash.replace(/^#\//, "") || "overview");

function Login({ onDone }: { onDone: () => void }) {
  const [t, setT] = useState("");
  return (
    <main className="mx-auto mt-24 max-w-md space-y-3 rounded-lg border border-slate-200 p-6 dark:border-slate-800">
      <h1 className="text-xl font-semibold">HybridDev</h1>
      <p className="text-sm text-slate-500">Paste the API token (printed by <code>hybrid web</code>, or stored in the data directory as <code>api_token</code>).</p>
      <input aria-label="API token" type="password" value={t} onChange={(e) => setT(e.target.value)} className="w-full rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" />
      <button className="rounded bg-sky-600 px-3 py-1 text-white" onClick={() => { setToken(t); onDone(); }}>Connect</button>
    </main>
  );
}

export default function App() {
  const [authed, setAuthed] = useState(!!getToken());
  const [page, setPage] = useState(route());
  const [dark, setDark] = useState(true);
  const toast = useToast();
  useEffect(() => { const f = () => setPage(route()); window.addEventListener("hashchange", f); return () => window.removeEventListener("hashchange", f); }, []);
  useEffect(() => { document.documentElement.classList.toggle("dark", dark); }, [dark]);
  if (!authed) return <Login onDone={() => setAuthed(true)} />;
  return <Shell page={page} dark={dark} setDark={setDark} toast={toast} logout={() => { clearToken(); setAuthed(false); }} />;
}

function Shell({ page, dark, setDark, toast, logout }: { page: string; dark: boolean; setDark: (b: boolean) => void; toast: { msg: string; say: (m: string) => void }; logout: () => void }) {
  const { events, conn } = useEvents();
  const prov = useApi<Record<string, never>>("/providers", 10000);
  const pending = useApi<{ pending_approvals: number; unread_notifications: number }>("/overview", 4000);
  useEffect(() => { if (prov.unauthorized || pending.unauthorized) logout(); }, [prov.unauthorized, pending.unauthorized]); // eslint-disable-line react-hooks/exhaustive-deps
  const names = Object.keys(prov.data ?? {});
  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      <nav aria-label="Main" className="border-b border-slate-200 p-3 md:w-56 md:border-b-0 md:border-r dark:border-slate-800">
        <div className="mb-3 text-lg font-bold">Hybrid<span className="text-sky-500">Dev</span></div>
        <ul className="flex flex-wrap gap-1 md:block md:space-y-1">{NAV.map(([k, label]) => (
          <li key={k}><a href={`#/${k}`} aria-current={page === k ? "page" : undefined}
            className={`block rounded px-2 py-1 text-sm ${page === k ? "bg-sky-500/15 font-semibold text-sky-600 dark:text-sky-300" : "hover:bg-slate-100 dark:hover:bg-slate-800"}`}>
            {label}{k === "overview" && (pending.data?.unread_notifications ?? 0) > 0 && <span className="ml-2 rounded-full bg-sky-500 px-1.5 text-xs text-black" aria-label="unread notifications">{pending.data?.unread_notifications}</span>}{k === "approvals" && (pending.data?.pending_approvals ?? 0) > 0 && <span className="ml-2 rounded-full bg-amber-500 px-1.5 text-xs text-black">{pending.data?.pending_approvals}</span>}</a></li>))}</ul>
        <div className="mt-4 flex gap-2 text-xs">
          <button className="rounded border border-slate-300 px-2 py-1 dark:border-slate-700" onClick={() => setDark(!dark)} aria-label="Toggle theme">{dark ? "Light" : "Dark"}</button>
          <button className="rounded border border-slate-300 px-2 py-1 dark:border-slate-700" onClick={logout}>Sign out</button></div>
        <p className="mt-3 text-xs text-slate-500">live: {conn}</p>
      </nav>
      <main className="flex-1 p-4">
        {page === "overview" && <Overview events={events} say={toast.say} />}
        {page === "runs" && <Runs say={toast.say} providers={names} />}
        {page === "workflows" && <Workflows say={toast.say} />}
        {page === "plugins" && <Plugins />}
        {page === "approvals" && <Approvals say={toast.say} />}
        {page === "providers" && <Providers data={prov.data as never} loading={prov.loading} error={prov.error} />}
        {page === "models" && <Models say={toast.say} />}
        {page === "quota" && <Quota />}
        {page === "analytics" && <Analytics say={toast.say} />}
        {page === "memory" && <Memory say={toast.say} />}
        {page === "live" && <Live events={events} conn={conn} />}
        {page === "settings" && <Settings say={toast.say} />}
        <div role="status" aria-live="polite" className="fixed bottom-4 right-4 max-w-sm rounded bg-slate-800 px-3 py-2 text-sm text-white shadow" hidden={!toast.msg}>{toast.msg}</div>
      </main>
    </div>
  );
}
