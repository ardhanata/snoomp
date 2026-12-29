import { startTransition, useEffect, useRef, useState } from 'react';
import { API_URL, WS_URL, authHeaders } from '../lib/session';
import type { Session } from '../lib/session';

/** New checks per monitor, oldest first. */
export type Checks = Map<string, any[]>;

const FLUSH_MS = 2000;
/** The list shows 30 checks of a monitor, so older ones cannot be seen. */
const MAX_QUEUED = 30;
/** A first connection that takes longer than this is reported as not open. */
const CONNECT_GRACE_MS = 10_000;

/** All monitors and the statistics, kept up to date by the live connection. */
export function useMonitors({ token, signOut, toast }: Session, onFirstList: (list: any[]) => void) {
  const [monitors, setMonitors] = useState<any[]>([]);
  const [stats, setStats] = useState<any>({ total_targets: 0, status_summary: { up: 0, down: 0, warning: 0, critical: 0 } });
  const [loading, setLoading] = useState(true);
  /** Null during the first connection, so that the page does not show "Offline" for a moment. */
  const [live, setLive] = useState<boolean | null>(null);
  const listed = useRef(false);
  /** The page of a monitor also wants its new checks. */
  const onChecks = useRef<((checks: Checks) => void) | null>(null);

  const refreshStats = async () => {
    if (!token) return;
    try {
      const res = await fetch(`${API_URL}/api/dashboard/stats`, { headers: authHeaders(token) });
      if (res.status === 401) { signOut(); return; }
      if (res.ok) setStats(await res.json());
    } catch { /* the next refresh tries again */ }
  };

  const refresh = async () => {
    if (!token) return;
    try {
      const res = await fetch(`${API_URL}/api/targets`, { headers: authHeaders(token) });
      if (res.ok) {
        const data = await res.json();
        const list = Array.isArray(data) ? data : [];
        setMonitors(list);
        if (!listed.current) {
          listed.current = true;
          onFirstList(list);
        }
      } else if (res.status === 401) {
        signOut();
      }
    } catch { /* the live connection sends the list too */ } finally {
      setLoading(false);
    }
  };

  // Statistics are otherwise refreshed by live updates, which end exactly when checks do.
  useEffect(() => {
    if (!token) return;
    const timer = setInterval(() => { if (document.visibilityState === 'visible') refreshStats(); }, 60_000);
    return () => clearInterval(timer);
  }, [token]); // eslint-disable-line

  useEffect(() => {
    if (!token) return;
    refresh();
    refreshStats();

    let mounted = true;
    setLive(null);
    const graceTimer = setTimeout(() => setLive(open => open ?? false), CONNECT_GRACE_MS);
    let socket: WebSocket | null = null;
    let ticketAbort: AbortController | null = null;
    let retryDelay = 1000;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let pingTimer: ReturnType<typeof setInterval> | undefined;
    let flushTimer: ReturnType<typeof setTimeout> | undefined;
    let statsTimer: ReturnType<typeof setTimeout> | undefined;
    let statsAt = 0;
    const pending: Checks = new Map();

    // One refresh at a time, and not more than one in 15 seconds.
    const refreshStatsSoon = () => {
      if (statsTimer) return;
      statsTimer = setTimeout(() => {
        statsTimer = undefined;
        statsAt = Date.now();
        refreshStats();
      }, Math.max(1500, 15_000 - (Date.now() - statsAt)));
    };

    // Several checks arrive each second. Together in one step they do not draw the page again each time.
    const flush = () => {
      clearTimeout(flushTimer);
      flushTimer = undefined;
      if (!mounted || pending.size === 0) return;
      const batch: Checks = new Map(pending);
      pending.clear();

      // Not urgent: it must not block typing or a click.
      startTransition(() => {
        setMonitors(list => list.map(m => {
          const checks = batch.get(m.id);
          if (!checks) return m;
          const last = checks[checks.length - 1];
          return {
            ...m,
            status: last.status ?? m.status,
            response_time_ms: last.response_time_ms ?? m.response_time_ms,
            // Null after a recovery, which must remove the old error.
            error: 'error' in last ? last.error : m.error,
            metrics: last.metrics ?? m.metrics,
            recent_heartbeats: [
              ...checks.filter(c => c.status).map(c => ({ status: c.status })).reverse(),
              ...(m.recent_heartbeats || []),
            ].slice(0, 30),
          };
        }));
        onChecks.current?.(batch);
      });
      refreshStatsSoon();
    };

    const receive = (event: MessageEvent) => {
      if (event.data === 'pong') return;
      let message: any;
      try { message = JSON.parse(event.data); } catch { return; }
      if (message.type === 'initial_state') {
        pending.clear();
        clearTimeout(flushTimer);
        flushTimer = undefined;
        const list = message.data || message.targets;
        setMonitors(Array.isArray(list) ? list : []);
      } else if (message.type === 'target_update' || message.type === 'target_updated') {
        const check = message.data || message.target;
        const id = check?.target_id || check?.id;
        if (!id) return;
        pending.set(id, [...(pending.get(id) ?? []), check].slice(-MAX_QUEUED));
        flushTimer ??= setTimeout(flush, document.visibilityState === 'hidden' ? 30_000 : FLUSH_MS);
      }
    };

    const scheduleReconnect = () => {
      if (!mounted) return;
      setLive(false);
      clearTimeout(retryTimer);
      retryTimer = setTimeout(() => {
        retryDelay = Math.min(retryDelay * 2, 30_000);
        connect();
      }, retryDelay);
    };

    const connect = async () => {
      if (!mounted) return;
      ticketAbort?.abort();
      const abort = new AbortController();
      ticketAbort = abort;

      let ticket: string;
      try {
        const res = await fetch(`${API_URL}/api/auth/ws-ticket`, {
          method: 'POST',
          headers: authHeaders(token),
          signal: abort.signal,
        });
        if (!mounted || abort.signal.aborted) return;
        if (res.status === 401) {
          signOut();
          toast('Your session ended. Sign in again.', 'error');
          return;
        }
        if (!res.ok) {
          scheduleReconnect();
          return;
        }
        const payload = await res.json();
        ticket = typeof payload?.ticket === 'string' ? payload.ticket : '';
        if (!ticket) {
          scheduleReconnect();
          return;
        }
      } catch {
        if (!mounted || abort.signal.aborted) return;
        scheduleReconnect();
        return;
      }

      if (!mounted) return;
      const ws = new WebSocket(`${WS_URL}/api/ws?ticket=${encodeURIComponent(ticket)}`);
      socket = ws;
      ws.onopen = () => {
        if (!mounted) return;
        retryDelay = 1000;
        setLive(true);
        // Keep the connection active so reverse proxies do not drop idle sockets.
        clearInterval(pingTimer);
        pingTimer = setInterval(() => { if (ws.readyState === WebSocket.OPEN) ws.send('ping'); }, 30_000);
      };
      ws.onmessage = receive;
      ws.onclose = event => {
        clearInterval(pingTimer);
        if (!mounted) return;
        if (event.code === 1008) {
          signOut();
          toast('Your session ended. Sign in again.', 'error');
          return;
        }
        scheduleReconnect();
      };
      ws.onerror = () => ws.close();
    };

    const onVisible = () => { if (document.visibilityState === 'visible') flush(); };
    document.addEventListener('visibilitychange', onVisible);
    connect();

    return () => {
      mounted = false;
      ticketAbort?.abort();
      document.removeEventListener('visibilitychange', onVisible);
      clearTimeout(retryTimer);
      clearTimeout(flushTimer);
      clearTimeout(statsTimer);
      clearTimeout(graceTimer);
      clearInterval(pingTimer);
      socket?.close();
    };
  }, [token]); // eslint-disable-line

  return { monitors, setMonitors, stats, loading, live, refresh, refreshStats, onChecks };
}
