import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ArrowsClockwise,
  ArrowsDownUp,
  ChartBar,
  CheckCircle,
  CloudArrowDown,
  HardDrives,
  MagnifyingGlass,
  Pulse,
  Stack,
  Warning,
} from '@phosphor-icons/react';
import { ageOf, formatMoment } from '../utils/time';
import { setUrlParams, useUrlParam } from '../utils/urlState';

interface HcpDataStreamDashboardProps {
  canEdit: boolean;
  token: string | null;
  apiUrl: string;
  /** Give the component this id as its key too, so no data of another endpoint stays on screen. */
  selectedHcpId: string;
  /** Only a system account can read the access logs, so only a cluster has the daily read. */
  isCluster: boolean;
}

type Tab = 'overview' | 'traffic' | 'nodes' | 'investigation';
type SortField = 'requests' | 'latency' | 'sent' | 'errors';
type Get = ReturnType<typeof useHcpData>;

const REFRESH_MS = 60_000;
const RANGES: [number, string][] = [[1, '1h'], [6, '6h'], [24, '24h'], [48, '48h'], [168, '7d']];
const INGEST_ACTIVE = ['pending', 'preparing', 'ready', 'downloading', 'parsing'];
const INGEST_STEP: Record<string, string> = {
  pending: 'Starting',
  preparing: 'HCP prepares the logs. This takes approximately 10 to 30 minutes',
  ready: 'The logs are ready',
  downloading: 'Snoomp gets the logs',
  parsing: 'Snoomp reads the logs',
};

const PANEL: React.CSSProperties = { padding: '16px', background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: 'var(--radius-md)' };
const ROW: React.CSSProperties = { display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '12px' };
const TITLE: React.CSSProperties = { margin: 0, fontSize: '14px', fontWeight: 600, color: 'var(--text-primary)' };
const NOTE: React.CSSProperties = { margin: 0, fontSize: '12px', color: 'var(--text-muted)' };
const TABLE: React.CSSProperties = { width: '100%', borderCollapse: 'collapse', textAlign: 'left', fontSize: '12px', fontVariantNumeric: 'tabular-nums' };
const TH: React.CSSProperties = { padding: '8px 12px', fontWeight: 600 };
const TD: React.CSSProperties = { padding: '8px 12px' };
const LINE: React.CSSProperties = { borderBottom: '1px solid var(--border)' };
const ICON_BUTTON: React.CSSProperties = { display: 'inline-flex', alignItems: 'center', justifyContent: 'center', width: '36px', height: '36px', padding: 0 };
const PATH: React.CSSProperties = { ...TD, fontFamily: 'var(--font-mono)', maxWidth: '360px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' };

const TONES = {
  up: { background: 'rgba(var(--up-rgb), 0.08)', color: 'var(--color-up)' },
  warn: { background: 'rgba(var(--warn-rgb), 0.08)', color: 'var(--color-warning)' },
  down: { background: 'rgba(var(--down-rgb), 0.08)', color: 'var(--color-down)' },
};

/** Small rates in KB/s, because 0 MB/s would hide them. */
const formatRate = (bytes: number) => (bytes < 1024 ** 2 ? `${(bytes / 1024).toFixed(1)} KB/s` : `${(bytes / 1024 ** 2).toFixed(1)} MB/s`);

const Badge = ({ tone, children }: { tone: keyof typeof TONES; children: React.ReactNode }) => (
  <span style={{ ...TONES[tone], fontSize: '12px', fontWeight: 600, padding: '4px 8px', borderRadius: '4px', whiteSpace: 'nowrap' }}>{children}</span>
);

const Empty = ({ children }: { children: React.ReactNode }) => (
  <p style={{ ...NOTE, padding: '24px 16px', textAlign: 'center' }}>{children}</p>
);

/** Loads one view and refreshes it every minute while the page is visible. */
function useHcpData(url: string, token: string | null) {
  const [state, setState] = useState<{ url: string; data: any; error: string | null }>({ url: '', data: null, error: null });
  const [round, setRound] = useState(0);
  const [refreshing, setRefreshing] = useState(false);

  useEffect(() => {
    const abort = new AbortController();
    const load = async () => {
      try {
        const res = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {}, signal: abort.signal });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        setState({ url, data, error: null });
      } catch (err: any) {
        if (abort.signal.aborted) return;
        // Figures of another view or period would be wrong here; older ones of this view are not.
        setState(prev => ({ url, data: prev.url === url ? prev.data : null, error: err.message }));
      } finally {
        if (!abort.signal.aborted) setRefreshing(false);
      }
    };
    load();
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') load();
    }, REFRESH_MS);
    return () => {
      abort.abort();
      clearInterval(timer);
    };
  }, [url, token, round]);

  const refresh = useCallback(() => {
    setRefreshing(true);
    setRound(r => r + 1);
  }, []);
  const current = state.url === url;
  return { data: current ? state.data : null, error: current ? state.error : null, loading: !current, refreshing, refresh };
}

const View = ({ get, children }: { get: Get; children: (data: any) => React.ReactNode }) => (
  <>
    {get.error ? (
      <div role="alert" style={{ ...PANEL, borderColor: 'rgba(var(--warn-rgb), 0.4)', color: 'var(--color-warning)', fontSize: '14px', display: 'flex', alignItems: 'center', gap: '8px' }}>
        <Warning size={16} aria-hidden="true" />
        <span>{get.data ? 'This data is old. The update did not complete' : 'The data did not load'} ({get.error}).</span>
      </div>
    ) : null}
    {get.data ? children(get.data) : get.loading ? <Empty>Loading…</Empty> : null}
  </>
);

/** Log figures only cover the hours that were read, which can be less than the period chosen. */
const Coverage = ({ coverage }: { coverage: any }) => (
  <p style={NOTE}>
    {coverage?.from
      ? `Access logs: ${formatMoment(coverage.from)} to ${formatMoment(coverage.to)}. HCP does not record the size of uploads.`
      : 'No access logs for this period. Open Probes & access logs to read them.'}
  </p>
);

const StatusMix = ({ of }: { of: any }) => (
  <div>
    <div style={{ display: 'flex', gap: '8px', fontSize: '12px', fontWeight: 600, marginBottom: '4px' }}>
      <span style={{ color: 'var(--color-up)' }}>{of.share_2xx_percent}%</span>
      <span style={{ color: of.share_4xx_percent > 0 ? 'var(--color-warning)' : 'var(--text-muted)' }}>{of.share_4xx_percent}%</span>
      <span style={{ color: of.share_5xx_percent > 0 ? 'var(--color-down)' : 'var(--text-muted)' }}>{of.share_5xx_percent}%</span>
    </div>
    <div style={{ height: '4px', borderRadius: '4px', background: 'var(--border)', overflow: 'hidden', display: 'flex' }}>
      <div style={{ width: `${of.share_2xx_percent}%`, background: 'var(--color-up)' }} />
      <div style={{ width: `${of.share_3xx_percent}%`, background: 'var(--text-muted)' }} />
      <div style={{ width: `${of.share_4xx_percent}%`, background: 'var(--color-warning)' }} />
      <div style={{ width: `${of.share_5xx_percent}%`, background: 'var(--color-down)' }} />
    </div>
  </div>
);

const Kpi = ({ label, value, tone, note }: { label: string; value: string | null; tone?: string; note: React.ReactNode }) => (
  <div style={PANEL}>
    <div style={{ ...NOTE, marginBottom: '8px' }}>{label}</div>
    <div style={{ fontSize: value === null ? '16px' : '24px', lineHeight: '32px', fontWeight: 700, color: value === null ? 'var(--text-muted)' : tone || 'var(--text-primary)', fontVariantNumeric: 'tabular-nums' }}>
      {value ?? 'No data'}
    </div>
    <div style={{ ...NOTE, marginTop: '4px' }}>{note}</div>
  </div>
);

const FLAG: Record<string, [keyof typeof TONES, string]> = {
  no_access: ['warn', 'No access'],
  unreadable: ['down', 'Not read'],
  quota: ['warn', 'Quota'],
};

const Overview = ({ data }: { data: any }) => {
  const { traffic, coverage, probe, nodes, flagged_tenants: flagged } = data;
  const noLogs = 'No access logs for this period';
  const silent = nodes.known - nodes.reporting;
  return (
    <>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(184px, 1fr))', gap: '16px' }}>
        <Kpi
          label="HCP answers"
          value={probe.answered_percent === null ? null : `${probe.answered_percent}%`}
          tone={probe.answered_percent >= 99 ? 'var(--color-up)' : 'var(--color-warning)'}
          note={probe.total ? `${probe.answered.toLocaleString()} of ${probe.total.toLocaleString()} probes, average ${probe.avg_latency_ms ?? '-'} ms` : 'No probes in this period'}
        />
        <Kpi
          label="Nodes reporting"
          value={nodes.known ? `${nodes.reporting} of ${nodes.known}` : null}
          tone={silent ? 'var(--color-down)' : 'var(--color-up)'}
          note={nodes.reporting ? `${formatRate(nodes.frontend_bytes_per_sec)}, ${nodes.connections} connections` : 'No current reading'}
        />
        <Kpi label="Requests" value={traffic ? `${traffic.requests_per_sec} /s` : null} note={traffic ? `${traffic.total_requests.toLocaleString()} in the logs` : noLogs} />
        <Kpi label="Response time (p95)" value={traffic ? `${traffic.p95_latency_ms} ms` : null} note={traffic ? `Median ${traffic.p50_latency_ms} ms` : noLogs} />
        <div style={PANEL}>
          <div style={{ ...NOTE, marginBottom: '8px' }}>Status codes (2xx, 4xx, 5xx)</div>
          {traffic ? <StatusMix of={traffic} /> : <div style={{ fontSize: '16px', lineHeight: '32px', fontWeight: 700, color: 'var(--text-muted)' }}>No data</div>}
          <div style={{ ...NOTE, marginTop: '8px' }}>{traffic ? `${traffic.mb_out.toLocaleString()} MB sent` : noLogs}</div>
        </div>
      </div>
      {traffic ? <Coverage coverage={coverage} /> : null}

      <section style={PANEL}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: flagged.length ? '12px' : 0 }}>
          {flagged.length ? <Warning size={20} color="var(--color-warning)" aria-hidden="true" /> : <CheckCircle size={20} color="var(--color-up)" aria-hidden="true" />}
          <h2 style={TITLE}>{flagged.length ? `Tenants with a problem (${flagged.length})` : 'No tenant has a problem'}</h2>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: '12px' }}>
          {flagged.map((t: any) => (
            <div key={`${t.name}/${t.kind}`} style={{ ...ROW, flexWrap: 'nowrap', padding: '8px 12px', borderRadius: '8px', background: 'var(--surface-sunken)', border: '1px solid var(--border)' }}>
              <div style={{ minWidth: 0 }}>
                <div style={TITLE}>{t.name}</div>
                <div style={{ ...NOTE, overflowWrap: 'anywhere' }}>{t.reason}</div>
              </div>
              <Badge tone={FLAG[t.kind][0]}>{FLAG[t.kind][1]}</Badge>
            </div>
          ))}
        </div>
      </section>
    </>
  );
};

const SORT_VALUE: Record<SortField, (s: any) => number> = {
  requests: s => s.total_requests,
  latency: s => s.p95_latency_ms ?? 0,
  sent: s => s.mb_out,
  errors: s => s.share_5xx_percent + s.share_4xx_percent,
};

const Traffic = ({ data, onProbe }: { data: any; onProbe?: (tenant: string, bucket: string) => void }) => {
  const [search, setSearch] = useState('');
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [sort, setSort] = useState<SortField>('requests');
  const [ascending, setAscending] = useState(false);

  const rows = useMemo(() => {
    const term = search.trim().toLowerCase();
    const value = SORT_VALUE[sort];
    return data.streams
      .filter((s: any) => (!errorsOnly || SORT_VALUE.errors(s) > 0)
        && (!term || `${s.tenant_name}/${s.namespace_name}`.toLowerCase().includes(term)))
      .sort((a: any, b: any) => (ascending ? value(a) - value(b) : value(b) - value(a)));
  }, [data.streams, search, errorsOnly, sort, ascending]);

  return (
    <>
      <div style={ROW}>
        <div style={{ position: 'relative', width: '280px' }}>
          <MagnifyingGlass size={16} aria-hidden="true" style={{ position: 'absolute', left: '12px', top: '12px', color: 'var(--text-muted)' }} />
          <input type="text" aria-label="Find tenant or bucket" placeholder="Find tenant or bucket" value={search} onChange={e => setSearch(e.target.value)} style={{ width: '100%', minHeight: '40px', padding: '8px 12px 8px 36px', fontSize: '14px' }} />
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <button type="button" className={`filter-chip ${errorsOnly ? 'active' : ''}`} aria-pressed={errorsOnly} onClick={() => setErrorsOnly(v => !v)}>With errors</button>
          <select aria-label="Sort by" value={sort} onChange={e => setSort(e.target.value as SortField)} style={{ width: '200px', padding: '8px 12px', fontSize: '12px' }}>
            <option value="requests">Sort by requests</option>
            <option value="latency">Sort by response time</option>
            <option value="sent">Sort by data sent</option>
            <option value="errors">Sort by error rate</option>
          </select>
          <button type="button" className="secondary" aria-label={ascending ? 'Sort descending' : 'Sort ascending'} onClick={() => setAscending(v => !v)} style={ICON_BUTTON}>
            <ArrowsDownUp size={16} aria-hidden="true" />
          </button>
        </div>
      </div>
      <Coverage coverage={data.coverage} />
      <div tabIndex={0} role="region" aria-label="Traffic by bucket" style={{ ...PANEL, padding: 0, overflowX: 'auto' }}>
        <table style={{ ...TABLE, fontSize: '14px' }}>
          <thead>
            <tr style={{ ...LINE, color: 'var(--text-muted)', fontSize: '12px' }}>
              <th style={TH}>Bucket</th>
              <th style={TH}>Requests</th>
              <th style={{ ...TH, width: '200px' }}>Status codes (2xx, 4xx, 5xx)</th>
              <th style={TH}>Response time (p50, p95)</th>
              <th style={TH}>Sent</th>
              {onProbe ? <th style={{ ...TH, textAlign: 'right' }}>Actions</th> : null}
            </tr>
          </thead>
          <tbody>
            {rows.map((s: any) => (
              <tr key={`${s.tenant_name}/${s.namespace_name}`} style={LINE}>
                <td style={TD}>
                  <div style={{ fontWeight: 600, color: 'var(--text-primary)' }}>{s.namespace_name}</div>
                  <div style={NOTE}>{s.tenant_name}</div>
                </td>
                <td style={TD}>
                  <div>{s.total_requests.toLocaleString()}</div>
                  <div style={NOTE}>{s.requests_per_sec} /s</div>
                </td>
                <td style={TD}><StatusMix of={s} /></td>
                <td style={TD}>{s.p50_latency_ms} ms, {s.p95_latency_ms} ms</td>
                <td style={TD}>{s.mb_out.toLocaleString()} MB</td>
                {onProbe ? <td style={{ ...TD, textAlign: 'right' }}>
                  {s.namespace_name.startsWith('(') ? null : (
                    <button type="button" className="secondary" onClick={() => onProbe(s.tenant_name, s.namespace_name)} style={{ fontSize: '12px', padding: '4px 8px' }}>Probe</button>
                  )}
                </td> : null}
              </tr>
            ))}
          </tbody>
        </table>
        {rows.length ? null : <Empty>{data.streams.length ? 'No bucket agrees with the filter.' : 'No traffic in this period.'}</Empty>}
      </div>
    </>
  );
};

const Meter = ({ label, value, peak, high, highColor }: { label: string; value: number; peak: number | null; high: boolean; highColor: string }) => (
  <div style={{ marginBottom: '12px' }}>
    <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '12px', marginBottom: '4px', fontVariantNumeric: 'tabular-nums' }}>
      <span style={{ color: 'var(--text-muted)' }}>{label}</span>
      <span>
        <strong style={{ color: high ? highColor : 'var(--text-primary)' }}>{value.toFixed(1)}%</strong>
        {peak === null ? null : <span style={{ color: 'var(--text-muted)', marginLeft: '8px' }}>peak {peak.toFixed(1)}%</span>}
      </span>
    </div>
    <div style={{ height: '8px', borderRadius: '4px', background: 'var(--border)', overflow: 'hidden' }}>
      <div style={{ width: `${Math.min(100, value)}%`, height: '100%', background: high ? highColor : 'var(--accent)' }} />
    </div>
  </div>
);

const Nodes = ({ data }: { data: any }) => (data.nodes.length ? (
  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: '16px' }}>
    {data.nodes.map((n: any) => (
      <div key={n.node_number} style={{ ...PANEL, borderColor: n.reporting ? 'var(--border)' : 'rgba(var(--down-rgb), 0.4)' }}>
        <div style={{ ...ROW, marginBottom: '4px' }}>
          <h2 style={TITLE}>Node {n.node_number}</h2>
          <Badge tone={n.reporting ? 'up' : 'down'}>{n.reporting ? 'Reporting' : 'Not reporting'}</Badge>
        </div>
        <p style={{ ...NOTE, marginBottom: '16px' }}>
          <span style={{ fontFamily: 'var(--font-mono)' }}>{n.frontend_ip || 'No IP address'}</span>{n.reporting ? null : `, last data ${ageOf(n.timestamp)}`}
        </p>
        <Meter label="CPU" value={n.cpu_total} peak={n.cpu_peak} high={n.cpu_total > 75} highColor="var(--color-down)" />
        <Meter label="I/O wait" value={n.io_wait} peak={n.io_wait_peak} high={n.io_wait > 20} highColor="var(--color-warning)" />
        <div style={{ ...ROW, fontSize: '12px', fontVariantNumeric: 'tabular-nums' }}>
          <span><span style={{ color: 'var(--text-muted)' }}>Connections</span> <strong>{n.total_connections}</strong></span>
          <span><span style={{ color: 'var(--text-muted)' }}>Traffic</span> <strong>{formatRate(n.frontend_bytes_read + n.frontend_bytes_written)}</strong></span>
        </div>
      </div>
    ))}
  </div>
) : <div style={PANEL}><Empty>No node data in the last 7 days.</Empty></div>);

const Probes = ({ data }: { data: any }) => (
  <>
    <p style={{ ...NOTE, marginBottom: '8px' }}>
      {data.total
        ? `${data.answered} of ${data.total} buckets answered. Failed and slow buckets are at the top.`
        : 'No probes in the last hour.'}
    </p>
    {data.total ? (
      <div tabIndex={0} role="region" aria-label="Last probe of each bucket" style={{ overflow: 'auto', maxHeight: '400px' }}>
        <table style={TABLE}>
          <thead>
            <tr style={{ ...LINE, color: 'var(--text-muted)' }}>
              <th style={TH}>Bucket</th><th style={TH}>Result</th><th style={TH}>Time</th><th style={TH}>Probed</th><th style={TH}>Detail</th>
            </tr>
          </thead>
          <tbody>
            {data.probes.map((p: any) => (
              <tr key={p.id} style={LINE}>
                <td style={{ ...TD, fontWeight: 600, color: 'var(--text-primary)' }}>{p.tenant_name} / {p.namespace_name}</td>
                <td style={TD}><Badge tone={p.success ? 'up' : 'down'}>{p.success ? 'Answered' : 'Failed'}</Badge></td>
                <td style={TD}>{Math.round(p.latency_ms).toLocaleString()} ms</td>
                <td style={TD}>{formatMoment(p.timestamp)}</td>
                <td style={{ ...TD, color: 'var(--text-muted)' }}>{p.success ? `HTTP ${p.status_code}` : p.error_message}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    ) : null}
  </>
);

const Investigation = ({ data }: { data: any }) => (
  <>
    <Coverage coverage={data.coverage} />
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: '16px' }}>
      <section tabIndex={0} aria-label="Busiest clients" style={{ ...PANEL, minWidth: 0, overflowX: 'auto' }}>
        <h2 style={{ ...TITLE, marginBottom: '8px' }}>Busiest clients</h2>
        {data.top_clients.length ? (
          <table style={TABLE}>
            <thead><tr style={{ ...LINE, color: 'var(--text-muted)' }}><th style={TH}>Address</th><th style={TH}>Requests</th><th style={TH}>Errors</th><th style={TH}>Sent</th></tr></thead>
            <tbody>
              {data.top_clients.map((c: any) => (
                <tr key={c.client_ip} style={LINE}>
                  <td style={{ ...TD, fontFamily: 'var(--font-mono)' }}>{c.client_ip}</td>
                  <td style={TD}>{c.requests.toLocaleString()}</td>
                  <td style={{ ...TD, color: c.errors ? 'var(--color-warning)' : 'var(--text-muted)' }}>{c.errors.toLocaleString()} ({c.errors && c.error_rate_percent < 0.1 ? '<0.1' : c.error_rate_percent}%)</td>
                  <td style={TD}>{c.mb_out.toLocaleString()} MB</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <Empty>No clients in this period.</Empty>}
      </section>

      <section tabIndex={0} aria-label="Most frequent errors" style={{ ...PANEL, minWidth: 0, overflowX: 'auto' }}>
        <h2 style={{ ...TITLE, marginBottom: '8px' }}>Most frequent errors</h2>
        {data.errors.length ? (
          <table style={TABLE}>
            <thead><tr style={{ ...LINE, color: 'var(--text-muted)' }}><th style={TH}>Status</th><th style={TH}>Bucket and user</th><th style={TH}>Count</th><th style={TH}>Latest example</th></tr></thead>
            <tbody>
              {data.errors.map((e: any) => (
                <tr key={`${e.status_code}/${e.method}/${e.tenant_name}/${e.namespace_name}/${e.user_name}`} style={LINE}>
                  <td style={TD}><Badge tone={e.status_code >= 500 ? 'down' : 'warn'}>{e.status_code}</Badge></td>
                  <td style={TD}>
                    <div style={{ fontWeight: 600, color: 'var(--text-primary)' }}>{e.tenant_name} / {e.namespace_name}</div>
                    <div style={NOTE}>{e.user_name || 'Anonymous'}</div>
                  </td>
                  <td style={TD}>{e.count.toLocaleString()}</td>
                  <td style={{ ...PATH, maxWidth: '200px' }} title={e.path}>{e.method} {e.path}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <Empty>No errors in this period.</Empty>}
      </section>
    </div>

    <section tabIndex={0} aria-label="Slowest requests" style={{ ...PANEL, overflowX: 'auto' }}>
      <h2 style={{ ...TITLE, marginBottom: '8px' }}>Slowest requests</h2>
      {data.slowest.length ? (
        <table style={TABLE}>
          <thead><tr style={{ ...LINE, color: 'var(--text-muted)' }}><th style={TH}>When</th><th style={TH}>Client</th><th style={TH}>Bucket</th><th style={TH}>Request</th><th style={TH}>Time</th><th style={TH}>Sent</th><th style={TH}>Speed</th></tr></thead>
          <tbody>
            {data.slowest.map((r: any, i: number) => (
              <tr key={`${r.time}${r.path}${i}`} style={LINE}>
                <td style={TD}>{formatMoment(r.time)}</td>
                <td style={{ ...TD, fontFamily: 'var(--font-mono)' }}>{r.client_ip}</td>
                <td style={TD}>{r.tenant_name} / {r.namespace_name}</td>
                <td style={PATH} title={r.path}>{r.method} {r.path}</td>
                <td style={TD}>{(r.duration_ms / 1000).toLocaleString()} s</td>
                <td style={TD}>{r.method === 'PUT' || r.method === 'POST' ? '-' : `${r.mb_out.toLocaleString()} MB`}</td>
                <td style={TD}>{r.mb_per_sec === null ? '-' : `${r.mb_per_sec} MB/s`}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <Empty>No requests in this period.</Empty>}
    </section>
  </>
);

/** Reading the logs runs on the server, so it goes on when this page is closed. */
const LogIngest = ({ canEdit, base, token, daily, onDone }: { canEdit: boolean; base: string; token: string | null; daily: boolean; onDone: () => void }) => {
  const [job, setJob] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  const active = Boolean(job && INGEST_ACTIVE.includes(job.status));

  const call = useCallback(async (path: string, method: string, signal?: AbortSignal) => {
    const res = await fetch(`${base}/logs/${path}`, { method, headers: token ? { Authorization: `Bearer ${token}` } : {}, signal });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
    return body;
  }, [base, token]);

  useEffect(() => {
    const abort = new AbortController();
    const load = () => call('latest', 'GET', abort.signal)
      .then(({ job: latest }) => {
        setJob(latest);
        setError(null);
        if (active && latest?.status === 'completed') onDone();
      })
      .catch(err => { if (!abort.signal.aborted) setError(err.message); });
    load();
    const timer = active ? setInterval(load, 4000) : null;
    return () => {
      abort.abort();
      if (timer) clearInterval(timer);
    };
  }, [call, active, onDone]);

  const start = () => call('ingest', 'POST').then(started => { setJob(started); setError(null); }, err => setError(err.message));

  let text = 'No logs read.';
  if (error) text = `The status did not load: ${error}`;
  else if (active) text = `${INGEST_STEP[job.status]}. ${job.error_message ? `${job.error_message}. ` : ''}You can close this page.`;
  else if (job?.status === 'failed') text = `Error ${ageOf(job.completed_at)}: ${job.error_message}.`;
  else if (job) text = `Last read ${ageOf(job.completed_at)}: ${job.records_processed.toLocaleString()} requests.${job.error_message ? ` ${job.error_message}.` : ''}`;

  return (
    <section style={{ ...PANEL, ...ROW }}>
      <div style={{ flex: 1, minWidth: '280px' }}>
        <h2 style={TITLE}>Access logs</h2>
        <p role="status" style={{ ...NOTE, color: error || job?.status === 'failed' ? 'var(--color-warning)' : 'var(--text-muted)' }}>{text}{daily && !active && !error ? ' Snoomp reads the logs each day at 02:00 WIB.' : ''}</p>
      </div>
      {canEdit ? <button type="button" className="secondary" onClick={start} disabled={active}>
        <CloudArrowDown size={16} aria-hidden="true" />
        <span>{active ? 'Reading logs…' : 'Read access logs'}</span>
      </button> : null}
    </section>
  );
};

const TABS: [Tab, string, React.ElementType, string][] = [
  ['overview', 'Overview', ChartBar, 'overview'],
  ['traffic', 'Traffic by bucket', Stack, 'tenants'],
  ['nodes', 'Nodes', HardDrives, 'nodes'],
  ['investigation', 'Probes & access logs', Pulse, 'investigation'],
];

export const HcpDataStreamDashboard: React.FC<HcpDataStreamDashboardProps> = ({ canEdit, token, apiUrl, selectedHcpId, isCluster }) => {
  const wanted = useUrlParam('hcpTab', 'overview');
  const [tab, , , path] = TABS.find(t => t[0] === wanted) ?? TABS[0];
  const setTab = (id: Tab) => setUrlParams({ hcpTab: id === 'overview' ? null : id });
  const hours = Number(useUrlParam('hcpHours', '24')) || 24;
  const setHours = (h: number) => setUrlParams({ hcpHours: h === 24 ? null : String(h) }, true);
  const [busy, setBusy] = useState<'nodes' | 'probes' | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const base = `${apiUrl}/api/hcp/${encodeURIComponent(selectedHcpId)}/stream`;
  const view = useHcpData(`${base}/${path}?hours=${hours}`, token);
  const { refresh } = view;

  useEffect(() => {
    if (!message) return;
    const timer = setTimeout(() => setMessage(null), 8000);
    return () => clearTimeout(timer);
  }, [message]);

  const run = async (kind: 'nodes' | 'probes', path: string, describe: (body: any) => string) => {
    setBusy(kind);
    setMessage(null);
    try {
      const res = await fetch(`${base}/${path}`, { method: 'POST', headers: token ? { Authorization: `Bearer ${token}` } : {} });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
      setMessage(describe(body));
      refresh();
    } catch (err: any) {
      setMessage(`Error: ${err.message}`);
    } finally {
      setBusy(null);
    }
  };
  const readNodes = () => run('nodes', 'nodes/poll', r => `${r.nodes.length} nodes read.`);
  const probeAll = () => run('probes', 'probes/run', r => `${r.successful_probes} of ${r.total_probed} buckets answered.`);
  const probeOne = (tenant: string, bucket: string) => run(
    'probes', `probes/run?tenant_name=${encodeURIComponent(tenant)}&namespace_name=${encodeURIComponent(bucket)}`,
    ({ single_probe: p }) => `${tenant} / ${bucket}: ${p.success ? `answered in ${Math.round(p.latency_ms)} ms` : p.error_message}.`,
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div style={ROW}>
        <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
          {TABS.map(([id, label, Icon]) => (
            <button key={id} type="button" aria-pressed={tab === id} onClick={() => setTab(id)} className={`filter-chip ${tab === id ? 'active' : ''}`} style={{ gap: '8px', padding: '8px 16px', minHeight: '40px', borderRadius: '8px', fontSize: '14px', fontWeight: 600 }}>
              <Icon size={16} aria-hidden="true" />
              <span>{label}</span>
            </button>
          ))}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
          {RANGES.map(([h, label]) => (
            <button key={h} type="button" aria-pressed={hours === h} onClick={() => setHours(h)} className={`filter-chip ${hours === h ? 'active' : ''}`}>{label}</button>
          ))}
          <button type="button" className="secondary" onClick={refresh} disabled={view.refreshing} aria-label="Refresh" title="The data updates each minute" style={ICON_BUTTON}>
            <ArrowsClockwise size={16} className={view.refreshing ? 'spin' : ''} aria-hidden="true" />
          </button>
        </div>
      </div>

      {message ? <div role="status" style={{ ...PANEL, padding: '8px 16px', fontSize: '14px' }}>{message}</div> : null}

      {tab === 'overview' ? <View get={view}>{data => <Overview data={data} />}</View> : null}
      {tab === 'traffic' ? <View get={view}>{data => <Traffic data={data} onProbe={canEdit ? probeOne : undefined} />}</View> : null}
      {tab === 'nodes' ? (
        <>
          <div style={ROW}>
            <p style={NOTE}>The data updates each minute.</p>
            {canEdit ? <button type="button" className="secondary" onClick={readNodes} disabled={busy !== null}>{busy === 'nodes' ? 'Reading nodes…' : 'Read nodes now'}</button> : null}
          </div>
          <View get={view}>{data => <Nodes data={data} />}</View>
        </>
      ) : null}
      {tab === 'investigation' ? (
        <>
          <ProbeSection base={base} token={token} busy={busy !== null} running={busy === 'probes'} onProbe={canEdit ? probeAll : undefined} />
          <LogIngest canEdit={canEdit} daily={isCluster} base={base} token={token} onDone={refresh} />
          <View get={view}>{data => <Investigation data={data} />}</View>
        </>
      ) : null}
    </div>
  );
};

const ProbeSection = ({ base, token, busy, running, onProbe }: { base: string; token: string | null; busy: boolean; running: boolean; onProbe?: () => Promise<void> }) => {
  const probes = useHcpData(`${base}/probes`, token);
  return (
    <section style={PANEL}>
      <div style={{ ...ROW, marginBottom: '8px' }}>
        <div style={{ flex: 1, minWidth: '280px' }}>
          <h2 style={TITLE}>HCP response</h2>
          <p style={NOTE}>Snoomp sends a test request to each bucket every 5 minutes.</p>
        </div>
        {onProbe ? <button type="button" className="secondary" disabled={busy} onClick={() => onProbe().then(probes.refresh)}>{running ? 'Probing…' : 'Probe all now'}</button> : null}
      </div>
      <View get={probes}>{data => <Probes data={data} />}</View>
    </section>
  );
};

export default HcpDataStreamDashboard;
