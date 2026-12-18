import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, Ev, getToken, wsUrl } from "./api";

export interface Fetched<T> { data: T | null; error: string | null; loading: boolean; reload: () => void; unauthorized: boolean }

export function useApi<T>(path: string | null, refreshMs = 0): Fetched<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [unauthorized, setUnauthorized] = useState(false);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!path) { setLoading(false); return; }
    let alive = true;
    api<T>(path)
      .then((d) => { if (alive) { setData(d); setError(null); setUnauthorized(false); } })
      .catch((e: unknown) => {
        if (!alive) return;
        if (e instanceof ApiError && e.status === 401) setUnauthorized(true);
        setError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => alive && setLoading(false));
    const t = refreshMs ? setInterval(() => setTick((x) => x + 1), refreshMs) : undefined;
    return () => { alive = false; if (t) clearInterval(t); };
  }, [path, tick, refreshMs]);
  const reload = useCallback(() => setTick((x) => x + 1), []);
  return { data, error, loading, reload, unauthorized };
}

export type Conn = "connecting" | "live" | "reconnecting";

// Live event stream with sequence-id based replay: after a drop we reconnect with the last seen seq,
// so no events are missed.
export function useEvents(max = 400): { events: Ev[]; conn: Conn } {
  const [events, setEvents] = useState<Ev[]>([]);
  const [conn, setConn] = useState<Conn>("connecting");
  const last = useRef(0);
  useEffect(() => {
    let ws: WebSocket | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let closed = false;
    const open = () => {
      ws = new WebSocket(wsUrl(last.current));
      ws.onopen = () => ws?.send(getToken());
      ws.onmessage = (m) => {
        const e = JSON.parse(m.data as string) as Ev | { authenticated: boolean };
        if ("authenticated" in e) {
          if (e.authenticated) setConn("live");
          return;
        }
        if (e.seq <= last.current) return;
        last.current = e.seq;
        setEvents((prev) => [...prev.slice(-(max - 1)), e]);
      };
      ws.onclose = () => {
        if (closed) return;
        setConn("reconnecting");
        timer = setTimeout(open, 1500);
      };
    };
    open();
    return () => { closed = true; if (timer) clearTimeout(timer); ws?.close(); };
  }, [max]);
  return { events, conn };
}

export function useToast(): { msg: string; say: (m: string) => void } {
  const [msg, setMsg] = useState("");
  const say = useCallback((m: string) => { setMsg(m); setTimeout(() => setMsg(""), 4000); }, []);
  return { msg, say };
}
