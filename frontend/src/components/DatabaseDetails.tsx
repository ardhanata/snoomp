import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { ArrowsClockwise, Database, Pulse } from '@phosphor-icons/react';
import { copyToClipboard } from '../utils/clipboard';
import { ChartSkeleton } from './ChartSkeleton';
import type { MonitorDetails } from '../hooks/useMonitorDetails';

const DatabaseMetricsChart = lazy(() => import('./DatabaseMetricsChart'));
const LatencyChart = lazy(() => import('./MetricsCharts').then(m => ({ default: m.LatencyChart })));

export type DatabaseTab = 'slow_queries' | 'tables' | 'tablespaces';

interface Props {
  monitor: any;
  details: MonitorDetails;
  tab: DatabaseTab;
  onTab: (tab: DatabaseTab) => void;
}

function safeScalar(value: unknown): string {
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  return 'n/a';
}

/** State, queries and sizes of a database server, and its figures over time. */
export default function DatabaseDetails({ monitor: sm, details, tab: dbActiveTab, onTab }: Props) {
  const { heartbeats, metricsHistory, resourceHours, setResourceHours, dbEngineStatus, dbEngineLoading, fetchDbEngineStatus } = details;
  const [copyState, setCopyState] = useState<{ index: number; status: 'copied' | 'failed' } | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => () => {
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
  }, []);

  const handleCopyQuery = async (index: number, query: string) => {
    const ok = await copyToClipboard(query);
    setCopyState({ index, status: ok ? 'copied' : 'failed' });
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
    copyTimerRef.current = window.setTimeout(() => {
      setCopyState(null);
      copyTimerRef.current = null;
    }, 1500);
  };

  const info = dbEngineStatus?.info;
  const uptimeSeconds = typeof info?.uptime_seconds === 'number' && Number.isFinite(info.uptime_seconds) && info.uptime_seconds > 0
    ? info.uptime_seconds
    : null;
  const storageSizeMb = typeof info?.storage_size_mb === 'number' && Number.isFinite(info.storage_size_mb) && info.storage_size_mb > 0
    ? info.storage_size_mb
    : null;
  const monitorType = sm.type?.toLowerCase() || '';
  const isPostgres = monitorType === 'db';
  const isRedis = monitorType === 'redis';
  const effectiveTab: DatabaseTab = dbActiveTab === 'tablespaces' && !isPostgres ? 'slow_queries' : dbActiveTab;
  const tabs = [
    { key: 'slow_queries', label: isRedis ? 'Slowlog' : 'Active and slow queries', count: dbEngineStatus?.slow_queries?.length },
    { key: 'tables', label: isPostgres ? 'Databases' : isRedis ? 'Keyspaces' : 'Collections', count: dbEngineStatus?.tables?.length },
    ...(isPostgres ? [{ key: 'tablespaces', label: 'Tablespaces', count: dbEngineStatus?.tablespaces?.length }] : []),
  ];
  return (
    <div className="detail-section">
      <div className="db-diagnostics-section">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <h2 style={{ fontSize: '16px', fontWeight: '600', color: 'var(--text-primary)', margin: 0 }}>
              Database
            </h2>
            <span style={{ fontSize: '14px', color: 'var(--text-muted)' }}>{safeScalar(info?.version || null)}</span>
          </div>
          <button
            className="secondary"
            style={{ fontSize: '12px', padding: '4px 12px', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: '4px', borderRadius: '8px', transition: 'all 0.2s ease' }}
            onClick={() => fetchDbEngineStatus(sm.id)}
            disabled={dbEngineLoading}
          >
            <ArrowsClockwise size={12} style={{ animation: dbEngineLoading ? 'spin 1s linear infinite' : 'none' }} />
            {dbEngineLoading ? 'Querying…' : 'Refresh'}
          </button>
        </div>

        {dbEngineStatus ? (
          <div>
            {isRedis ? (
              <div className="db-figures">
                <div className="db-figure">
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginBottom: '4px' }}>Memory in use</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontVariantNumeric: 'tabular-nums' }}>
                    {safeScalar(info?.used_memory_human || null)}
                  </div>
                </div>
                <div className="db-figure">
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginBottom: '4px' }}>Highest memory</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontVariantNumeric: 'tabular-nums' }}>
                    {safeScalar(info?.peak_memory_human || null)}
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>since start</div>
                </div>
                <div className="db-figure">
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginBottom: '4px' }}>Uptime</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontVariantNumeric: 'tabular-nums' }}>
                    {uptimeSeconds !== null ? `${Math.floor(uptimeSeconds / 86400)}d` : 'n/a'}
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                    {uptimeSeconds !== null ? `${Math.floor((uptimeSeconds % 86400) / 3600)}h ${Math.floor((uptimeSeconds % 3600) / 60)}m` : 'since start'}
                  </div>
                </div>
                <div className="db-figure">
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginBottom: '4px' }}>Version</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontVariantNumeric: 'tabular-nums' }}>
                    {safeScalar(info?.version || null)}
                  </div>
                </div>
              </div>
            ) : (
              <div className="db-figures">
                <div className="db-figure">
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginBottom: '4px' }}>Size</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontVariantNumeric: 'tabular-nums' }}>
                    {storageSizeMb !== null ? (storageSizeMb > 1024 ? `${(storageSizeMb / 1024).toFixed(1)} GB` : `${storageSizeMb} MB`) : 'n/a'}
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>{safeScalar(info?.database_count)} databases</div>
                </div>
                <div className="db-figure">
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginBottom: '4px' }}>Connections</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontVariantNumeric: 'tabular-nums' }}>
                    {safeScalar(info?.active_connections)}
                    <span style={{ fontSize: '12px', fontWeight: '400', color: 'var(--text-muted)' }}> / {safeScalar(info?.max_connections)}</span>
                  </div>
                </div>
                <div className="db-figure">
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginBottom: '4px' }}>Shared buffers</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontVariantNumeric: 'tabular-nums' }}>
                    {safeScalar(info?.shared_buffers || null)}
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>cache: {safeScalar(info?.effective_cache_size || null)}</div>
                </div>
                <div className="db-figure">
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginBottom: '4px' }}>Uptime</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontVariantNumeric: 'tabular-nums' }}>
                    {uptimeSeconds !== null ? `${Math.floor(uptimeSeconds / 86400)}d` : 'n/a'}
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                    {uptimeSeconds !== null ? `${Math.floor((uptimeSeconds % 86400) / 3600)}h ${Math.floor((uptimeSeconds % 3600) / 60)}m` : 'since boot'}
                  </div>
                </div>
              </div>
            )}

            <div role="tablist" aria-label="Engine diagnostics tabs" style={{ display: 'flex', gap: '24px', marginBottom: '8px' }}>
              {tabs.map(tab => (
                <button
                  key={tab.key}
                  id={`tab-${tab.key}`}
                  role="tab"
                  aria-selected={effectiveTab === tab.key}
                  aria-controls={`tabpanel-${tab.key}`}
                  type="button"
                  style={{
                    padding: '8px 0', fontSize: '14px', fontWeight: effectiveTab === tab.key ? '600' : '400', cursor: 'pointer',
                    background: 'none', borderRadius: 0,
                    color: effectiveTab === tab.key ? 'var(--text)' : 'var(--text-muted)',
                    boxShadow: effectiveTab === tab.key ? 'inset 0 -2px 0 var(--accent-text)' : 'none',
                  }}
                  onClick={() => onTab(tab.key as DatabaseTab)}
                >
                  {tab.label} {tab.count != null && <span style={{ opacity: 0.7, fontWeight: '400' }}>({tab.count})</span>}
                </button>
              ))}
            </div>

            {effectiveTab === 'slow_queries' && (
              <div role="tabpanel" id="tabpanel-slow_queries" aria-labelledby="tab-slow_queries" style={{ maxHeight: '280px', overflow: 'auto' }}>
                {!dbEngineStatus.slow_queries?.length ? (
                  <div style={{ padding: '24px', textAlign: 'center', fontSize: '12px', color: 'var(--text-muted)' }}>
                    <Pulse size={20} style={{ opacity: 0.3, marginBottom: '8px' }} />
                    <div>No slow queries</div>
                    <div style={{ fontSize: '12px', marginTop: '4px', opacity: 0.6 }}>All queries are in the usual time range.</div>
                  </div>
                ) : (
                  <table style={{ width: '100%', minWidth: '940px', borderCollapse: 'collapse', fontSize: '12px', textAlign: 'left' }}>
                    <caption className="sr-only">Active database connections and slow queries</caption>
                    <thead>
                      <tr style={{ background: 'var(--bg)', position: 'sticky', top: 0, zIndex: 1 }}>
                        <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px' }}>PID</th>
                        <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px' }}>User</th>
                        <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px' }}>Client</th>
                        <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px' }}>Application</th>
                        <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px' }}>Database</th>
                        <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px' }}>State</th>
                        <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px' }}>Duration</th>
                        <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px' }}>Query</th>
                      </tr>
                    </thead>
                    <tbody>
                      {dbEngineStatus.slow_queries.map((sq: any, i: number) => {
                        const durSec = sq.duration_sec || 0;
                        const isLong = durSec > 300;
                        const durStr = durSec >= 3600 ? `${Math.floor(durSec / 3600)}h ${Math.floor((durSec % 3600) / 60)}m` : durSec >= 60 ? `${Math.floor(durSec / 60)}m ${Math.floor(durSec % 60)}s` : `${durSec.toFixed(1)}s`;
                        return (
                          <tr key={i} style={{ transition: 'background 0.15s', background: 'transparent' }}>
                            <td style={{ padding: '8px 12px 8px 0', fontFamily: 'var(--font-mono)', fontSize: '12px' }}>{sq.pid}</td>
                            <td style={{ padding: '8px 12px 8px 0', fontWeight: '500' }}>{sq.usename}</td>
                            <td style={{ padding: '8px 12px 8px 0', fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--text-secondary)' }}>{sq.client_addr || 'local'}</td>
                            <td style={{ padding: '8px 12px 8px 0', fontSize: '12px', color: 'var(--text-secondary)' }}>{sq.application_name || 'n/a'}</td>
                            <td style={{ padding: '8px 12px 8px 0', fontSize: '12px', color: 'var(--text-secondary)' }}>{sq.datname || 'n/a'}</td>
                            <td style={{ padding: '8px 12px 8px 0' }}>
                              <span style={{
                                fontSize: '12px',
                                color: sq.state === 'active' ? 'var(--color-up)' : 'var(--color-warning)',
                                display: 'inline-flex',
                                alignItems: 'center',
                                gap: '4px'
                              }}>
                                <span style={{
                                  width: '8px',
                                  height: '8px',
                                  borderRadius: '50%',
                                  background: sq.state === 'active' ? 'var(--color-up)' : 'var(--color-warning)',
                                  flexShrink: 0
                                }} />
                                {sq.state}
                              </span>
                            </td>
                            <td style={{ padding: '8px 12px 8px 0', fontWeight: '600', fontVariantNumeric: 'tabular-nums', fontSize: '12px', color: isLong ? 'var(--color-down)' : durSec > 30 ? 'var(--color-warning)' : 'var(--text)' }}>
                              {durStr}
                            </td>
                            <td style={{ padding: '8px 12px 8px 0', minWidth: '320px' }}>
                              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                                <div
                                  tabIndex={0}
                                  style={{
                                    fontFamily: 'var(--font-mono)',
                                    fontSize: '12px',
                                    color: 'var(--text-primary)',
                                    whiteSpace: 'nowrap',
                                    overflowX: 'auto',
                                    maxWidth: '460px',
                                    display: 'block'
                                  }}
                                  title={sq.query}
                                >
                                  <code>{sq.query}</code>
                                </div>
                                <button
                                  type="button"
                                  title="Copy the query"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleCopyQuery(i, sq.query);
                                  }}
                                  style={{
                                    fontSize: '12px',
                                    padding: '4px 8px',
                                    background: 'none',
                                    color: 'var(--accent-text)',
                                    cursor: 'pointer',
                                    whiteSpace: 'nowrap',
                                    flexShrink: 0
                                  }}
                                >
                                  {copyState?.index === i
                                    ? (copyState.status === 'copied' ? 'Copied!' : 'Failed')
                                    : 'Copy'}
                                </button>
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )}
              </div>
            )}

            {effectiveTab === 'tables' && (
              <div role="tabpanel" id="tabpanel-tables" aria-labelledby="tab-tables" style={{ maxHeight: '340px', overflowY: 'auto' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px', textAlign: 'left' }}>
                  <caption className="sr-only">Database and collection sizes</caption>
                  <thead>
                    <tr style={{ background: 'var(--bg)', position: 'sticky', top: 0, zIndex: 1 }}>
                      <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px' }}>{isPostgres ? 'Database' : isRedis ? 'Keyspace' : 'Collection'}</th>
                      <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px', textAlign: 'right' }}>Size</th>
                    </tr>
                  </thead>
                  <tbody>
                    {dbEngineStatus.tables?.map((tbl: any, i: number) => {
                      return (
                        <tr key={i} style={{ background: 'transparent', transition: 'background 0.15s' }}>
                          <td style={{ padding: '8px 12px 8px 0', fontWeight: '400', color: 'var(--text-primary)' }}>
                            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                              {tbl.table_name}
                            </span>
                          </td>
                          <td style={{ padding: '8px 12px 8px 0', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontSize: '12px', fontWeight: '500' }}>{tbl.total_size}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}

            {isPostgres && effectiveTab === 'tablespaces' && (
              <div role="tabpanel" id="tabpanel-tablespaces" aria-labelledby="tab-tablespaces" style={{ maxHeight: '340px', overflowY: 'auto' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px', textAlign: 'left' }}>
                  <caption className="sr-only">Storage tablespace allocations</caption>
                  <thead>
                    <tr style={{ background: 'var(--bg)', position: 'sticky', top: 0, zIndex: 1 }}>
                      <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px' }}>Tablespace</th>
                      <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px' }}>Location</th>
                      <th scope="col" style={{ padding: '8px 12px 8px 0', color: 'var(--text-muted)', fontWeight: '400', fontSize: '12px', textAlign: 'right' }}>Size</th>
                    </tr>
                  </thead>
                  <tbody>
                    {dbEngineStatus.tablespaces && dbEngineStatus.tablespaces.length > 0 ? (
                      dbEngineStatus.tablespaces.map((ts: any, i: number) => (
                        <tr key={i} style={{ background: 'transparent' }}>
                          <td style={{ padding: '8px 12px 8px 0', fontWeight: '600', color: 'var(--text-primary)' }}>
                            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                              {ts.tablespace_name}
                            </span>
                          </td>
                          <td style={{ padding: '8px 12px 8px 0', fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--text-secondary)' }}>{ts.location}</td>
                          <td style={{ padding: '8px 12px 8px 0', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontSize: '12px', fontWeight: '500' }}>{ts.size}</td>
                        </tr>
                      ))
                    ) : (
                      <tr>
                        <td colSpan={3} style={{ padding: '20px', textAlign: 'center', color: 'var(--text-muted)' }}>
                          The database uses only the default tablespace.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        ) : (
          <div style={{ padding: '32px 0', textAlign: 'center', color: 'var(--text-muted)', fontSize: '12px' }}>
            <Database size={24} style={{ opacity: 0.15, marginBottom: '12px' }} />
            <div>{dbEngineLoading ? 'Querying database engine…' : 'Click Refresh to show the data'}</div>
          </div>
        )}
      </div>

      {/* From details_json: the resource columns hold these figures under other names. */}
      <div className="chart-section" style={{ marginTop: '16px' }}>
        <div className="section-title" style={{ marginBottom: '8px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
          <h2 style={{ fontSize: 'inherit', margin: 0, fontWeight: 'inherit' }}>
            {sm.type?.toLowerCase() === 'db' ? 'PostgreSQL over time'
              : sm.type?.toLowerCase() === 'mongodb' ? 'MongoDB over time'
                : 'Redis over time'}
            {' '}({resourceHours === 24 ? '24h' : resourceHours === 168 ? '7d' : '30d'})
          </h2>
          <div style={{ display: 'flex', gap: '4px', alignItems: 'center' }} role="group" aria-label="Metric timeframe">
            {[
              { label: '24 hrs', value: 24 },
              { label: '7 days', value: 168 },
              { label: '30 days', value: 720 },
            ].map(t => (
              <button
                key={t.value}
                type="button"
                className="secondary"
                aria-pressed={resourceHours === t.value}
                style={{
                  fontSize: '12px', padding: '4px 8px', borderRadius: 'var(--radius-sm)',
                  background: resourceHours === t.value ? 'var(--accent-dim)' : 'transparent',
                  color: resourceHours === t.value ? 'var(--accent-text)' : 'var(--text-muted)',
                  border: resourceHours === t.value ? '1px solid var(--accent)' : '1px solid transparent',
                  cursor: 'pointer',
                  fontWeight: resourceHours === t.value ? 600 : 400,
                }}
                onClick={() => setResourceHours(t.value)}
              >
                {t.label}
              </button>
            ))}
          </div>
        </div>
        <Suspense fallback={<ChartSkeleton />}>
          <DatabaseMetricsChart
            engine={sm.type?.toLowerCase() as 'db' | 'mongodb' | 'redis'}
            metrics={metricsHistory}
            rangeHours={resourceHours}
          />
        </Suspense>
      </div>

      {heartbeats.length > 0 && (
        <div className="chart-section" style={{ marginTop: '16px' }}>
          <div className="section-title" style={{ marginBottom: '8px' }}>
            <h2 style={{ fontSize: 'inherit', margin: 0, fontWeight: 'inherit' }}>Response time (24h)</h2>
          </div>
          <Suspense fallback={<ChartSkeleton />}>
            <LatencyChart heartbeats={heartbeats} variant="database" />
          </Suspense>
        </div>
      )}
    </div>
  );
}
