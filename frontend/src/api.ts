// REST requests use Authorization. WebSocket connections authenticate in their first frame.
const KEY = "hybriddev.token";

export function captureTokenFromHash(): void {
  const m = /[#&]token=([^&]+)/.exec(window.location.hash);
  if (m) {
    localStorage.setItem(KEY, decodeURIComponent(m[1]));
    history.replaceState(null, "", window.location.pathname + "#/overview"); // scrub token from URL/history
  }
}
export const getToken = (): string => localStorage.getItem(KEY) ?? "";
export const setToken = (t: string): void => localStorage.setItem(KEY, t.trim());
export const clearToken = (): void => localStorage.removeItem(KEY);

export class ApiError extends Error {
  constructor(public status: number, message: string, public detail?: unknown) { super(message); }
}

export function authHeaders(token = getToken()): Record<string, string> {
  return { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
}

export async function api<T = unknown>(path: string, init: { method?: string; body?: unknown } = {}): Promise<T> {
  const res = await fetch(`/api/v1${path}`, {
    method: init.method ?? "GET",
    headers: authHeaders(),
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
  });
  if (!res.ok) {
    let msg = res.statusText;
    let detail: unknown;
    try { const j = await res.json(); detail = j.detail ?? j; msg = JSON.stringify(detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg, detail);
  }
  return res.json() as Promise<T>;
}

export interface Ev { seq: number; run_id: string | null; task_id: string | null; kind: string; payload: Record<string, unknown>; ts: number }
export interface TaskRow { id: string; key: string; run_id: string; state: string; assigned_provider: string | null; attempts: number; branch: string | null }
export interface Approval { id: string; task_id: string | null; action: string; risk: string | null; status: string; description: string | null }

export function wsUrl(after: number): string {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${location.host}/api/v1/ws?after=${after}`;
}
