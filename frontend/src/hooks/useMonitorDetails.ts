import { useEffect, useRef, useState } from 'react';
import type { MutableRefObject } from 'react';
import { API_URL, authHeaders } from '../lib/session';
import type { Session } from '../lib/session';
import type { Checks } from './useMonitors';

const MAX_CHECKS = 60;
const MAX_METRICS = 500;
const DATABASES = ['db', 'mongodb', 'redis'];
const WITH_METRICS = ['snmp', 'ssh', 'winrm', 'push', ...DATABASES];
const DATABASE_KEYS = ['connections_current', 'cache_hit_ratio', 'mem_resident_mb', 'mem_virtual_mb', 'ops_total', 'ops_per_sec', 'total_keys'];

const newId = () => `live-${Date.now()}-${Math.random()}`;

/** Checks, resource history and database details of the open monitor. */
export function useMonitorDetails(monitor: any, { token, signOut }: Session, onChecks: MutableRefObject<((checks: Checks) => void) | null>) {
  const [heartbeats, setHeartbeats] = useState<any[]>([]);
  const [metricsHistory, setMetricsHistory] = useState<any[]>([]);
  const [resourceHours, setResourceHours] = useState<number>(24);
  const [dbEngineStatus, setDbEngineStatus] = useState<any>(null);
  const [dbEngineLoading, setDbEngineLoading] = useState(false);
  const id: string | undefined = monitor?.id;
  const type: string = (monitor?.type ?? '').toLowerCase();
  /** The monitor on the page now: an answer for the one before must not show here. */
  const shown = useRef<string>();
  shown.current = id;

  const fetchDbEngineStatus = async (target: string) => {
    setDbEngineLoading(true);
    let status = null;
    try {
      const res = await fetch(`${API_URL}/api/dashboard/targets/${target}/db-engine-status`, { headers: authHeaders(token) });
      if (res.status === 401) { signOut(); return; }
      if (res.ok) status = await res.json();
    } catch { /* shown as no data */ }
    if (shown.current !== target) return;
    setDbEngineStatus(status);
    setDbEngineLoading(false);
  };

  // At once when the monitor or the period changes, and then as often as it is checked.
  useEffect(() => {
    if (!id || !token) return;
    let current = true;
    const load = async () => {
      try {
        const checks = await fetch(`${API_URL}/api/dashboard/targets/${id}/heartbeats?limit=${MAX_CHECKS}`, { headers: authHeaders(token) });
        if (checks.status === 401) { signOut(); return; }
        const list = checks.ok ? await checks.json() : null;
        if (current && list) setHeartbeats(list);
        if (WITH_METRICS.includes(type)) {
          const metrics = await fetch(`${API_URL}/api/dashboard/targets/${id}/metrics?hours=${resourceHours}`, { headers: authHeaders(token) });
          const rows = metrics.ok ? await metrics.json() : null;
          if (current && Array.isArray(rows)) setMetricsHistory(rows.slice(-MAX_METRICS));
        }
        if (current && DATABASES.includes(type)) fetchDbEngineStatus(id);
      } catch { /* the next refresh tries again */ }
    };
    load();
    const timer = setInterval(() => { if (document.visibilityState === 'visible') load(); }, Math.max(15, monitor.check_interval || 60) * 1000);
    window.addEventListener('focus', load);
    return () => {
      current = false;
      clearInterval(timer);
      window.removeEventListener('focus', load);
    };
  }, [id, resourceHours, token]); // eslint-disable-line

  // The data of the monitor before.
  useEffect(() => {
    setHeartbeats([]);
    setMetricsHistory([]);
    setDbEngineStatus(null);
    setDbEngineLoading(false);
  }, [id]);

  onChecks.current = batch => {
    const checks = id ? batch.get(id) : undefined;
    if (!id || !checks) return;
    setHeartbeats(list => [...list, ...checks.filter(c => c.status).map(c => ({
      id: c.id || newId(), status: c.status, response_time_ms: c.response_time_ms, error: c.error,
      checked_at: c.checked_at || new Date().toISOString(),
    }))].slice(-MAX_CHECKS));
    const rows = checks.map(c => ({ at: c.checked_at, m: c.metrics || c.details }))
      .filter(({ m }) => m && (m.cpu_percent != null || m.mem_percent != null || m.disk_percent != null))
      .map(({ at, m }) => ({
        id: newId(), target_id: id, checked_at: at || new Date().toISOString(),
        cpu_percent: m.cpu_percent, mem_percent: m.mem_percent, disk_percent: m.disk_percent,
        details_json: DATABASE_KEYS.some(key => m[key] != null) ? Object.fromEntries(DATABASE_KEYS.map(key => [key, m[key]])) : undefined,
      }));
    if (rows.length) setMetricsHistory(list => [...list, ...rows].slice(-MAX_METRICS));
  };

  return { heartbeats, metricsHistory, resourceHours, setResourceHours, dbEngineStatus, dbEngineLoading, fetchDbEngineStatus };
}

export type MonitorDetails = ReturnType<typeof useMonitorDetails>;
