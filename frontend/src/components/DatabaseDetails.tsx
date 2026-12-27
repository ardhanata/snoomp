import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { ArrowsClockwise, Database, HardDrive, HardDrives, Pulse } from '@phosphor-icons/react';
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
    { key: 'slow_queries', label: isRedis ? 'Slowlog' : 'Active & Slow Queries', count: dbEngineStatus?.slow_queries?.length },
    { key: 'tables', label: isPostgres ? 'Databases' : isRedis ? 'Keyspaces' : 'Collections', count: dbEngineStatus?.tables?.length },
    ...(isPostgres ? [{ key: 'tablespaces', label: 'Tablespaces', count: dbEngineStatus?.tablespaces?.length }] : []),
  ];
  return (
    <div className="detail-section">
      <div className="db-diagnostics-section">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Database size={16} style={{ color: 'var(--accent-text)' }} />
            <h2 style={{ fontSize: '14px', fontWeight: '700', color: 'var(--text-primary)', letterSpacing: '0.3px', margin: 0 }}>
              Engine Diagnostics
            </h2>
            <span style={{ fontSize: '12px', color: 'var(--text-muted)', background: 'var(--accent-dim)', padding: '4px 8px', borderRadius: '12px', fontWeight: '500' }}>
              {dbEngineStatus?.type?.toUpperCase() || 'LIVE'}
            </span>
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
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: '12px', marginBottom: '16px' }}>
                <div style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '12px', padding: '12px', textAlign: 'center' }}>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>Used Memory</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>
                    {safeScalar(info?.used_memory_human || null)}
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>current usage</div>
                </div>
                <div style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '12px', padding: '12px', textAlign: 'center' }}>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>Peak Memory</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>
                    {safeScalar(info?.peak_memory_human || null)}
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>since start</div>
                </div>
                <div style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '12px', padding: '12px', textAlign: 'center' }}>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>Uptime</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>
                    {uptimeSeconds !== null ? `${Math.floor(uptimeSeconds / 86400)}d` : 'n/a'}
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                    {uptimeSeconds !== null ? `${Math.floor((uptimeSeconds % 86400) / 3600)}h ${Math.floor((uptimeSeconds % 3600) / 60)}m` : 'since start'}
                  </div>
                </div>
                <div style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '12px', padding: '12px', textAlign: 'center' }}>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>Version</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>
                    {safeScalar(info?.version || null)}
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>redis server</div>
                </div>
              </div>
            ) : (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: '12px', marginBottom: '16px' }}>
                <div style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '12px', padding: '12px', textAlign: 'center' }}>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>Total Size</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>
                    {storageSizeMb !== null ? (storageSizeMb > 1024 ? `${(storageSizeMb / 1024).toFixed(1)} GB` : `${storageSizeMb} MB`) : 'n/a'}
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>{safeScalar(info?.database_count)} databases</div>
                </div>
                <div style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '12px', padding: '12px', textAlign: 'center' }}>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>Connections</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>
                    {safeScalar(info?.active_connections)}
                    <span style={{ fontSize: '12px', fontWeight: '400', color: 'var(--text-muted)' }}> / {safeScalar(info?.max_connections)}</span>
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>active / max</div>
                </div>
                <div style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '12px', padding: '12px', textAlign: 'center' }}>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>Shared Buffers</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>
                    {safeScalar(info?.shared_buffers || null)}
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>cache: {safeScalar(info?.effective_cache_size || null)}</div>
                </div>
                <div style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '12px', padding: '12px', textAlign: 'center' }}>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>Uptime</div>
                  <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>
                    {uptimeSeconds !== null ? `${Math.floor(uptimeSeconds / 86400)}d` : 'n/a'}
                  </div>
                  <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                    {uptimeSeconds !== null ? `${Math.floor((uptimeSeconds % 86400) / 3600)}h ${Math.floor((uptimeSeconds % 3600) / 60)}m` : 'since boot'}
                  </div>
                </div>
              </div>
            )}

            <div style={{ background: 'var(--surface-raised)', border: '1px solid var(--border)', borderRadius: '8px', padding: '8px 16px', marginBottom: '16px', display: 'flex', alignItems: 'center', gap: '8px', fontSize: '12px' }}>
              <HardDrives size={16} style={{ color: 'var(--accent-text)', flexShrink: 0 }} />
              <span style={{ color: 'var(--text-muted)' }}>Engine:</span>
              <span style={{ color: 'var(--text-primary)', fontWeight: '500', fontFamily: 'var(--font-mono)', fontSize: '12px' }}>
                {safeScalar(info?.version || 'Unknown')}
              </span>
            </div>

            <div role="tablist" aria-label="Engine diagnostics tabs" style={{ display: 'flex', gap: '4px', marginBottom: '12px', background: 'var(--bg-secondary)', borderRadius: '8px', padding: '4px', border: '1px solid var(--border)' }}>
              {tabs.map(tab => (
                <button
                  key={tab.key}
                  id={`tab-${tab.key}`}
                  role="tab"
                  aria-selected={effectiveTab === tab.key}
                  aria-controls={`tabpanel-${tab.key}`}
                  type="button"
                  style={{
                    flex: 1, padding: '8px 12px', fontSize: '12px', fontWeight: '600', cursor: 'pointer',
                    background: effectiveTab === tab.key ? 'var(--bg-elevated)' : 'transparent',
                    color: effectiveTab === tab.key ? 'var(--accent-text)' : 'var(--text-secondary)',
                    border: effectiveTab === tab.key ? '1px solid var(--border)' : '1px solid transparent',
                    borderRadius: '8px',
                    transition: 'all 0.2s ease',
                  }}
                  onClick={() => onTab(tab.key as DatabaseTab)}
                >
                  {tab.label} {tab.count != null && <span style={{ opacity: 0.7, fontWeight: '400' }}>({tab.count})</span>}
                </button>
              ))}
            </div>

            {effectiveTab === 'slow_queries' && (
              <div role="tabpanel" id="tabpanel-slow_queries" aria-labelledby="tab-slow_queries" style={{ maxHeight: '280px', overflow: 'auto', borderRadius: '8px', border: '1px solid var(--border)' }}>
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
                      <tr style={{ background: 'var(--bg-elevated)', borderBottom: '1px solid var(--border)', position: 'sticky', top: 0, zIndex: 1 }}>
                        <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>PID</th>
                        <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>User</th>
                        <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Client IP</th>
                        <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>App Name</th>
                        <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Database</th>
                        <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>State</th>
                        <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Duration</th>
                        <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Query Statement</th>
                      </tr>
                    </thead>
                    <tbody>
                      {dbEngineStatus.slow_queries.map((sq: any, i: number) => {
                        const durSec = sq.duration_sec || 0;
                        const isLong = durSec > 300;
                        const durStr = durSec >= 3600 ? `${Math.floor(durSec / 3600)}h ${Math.floor((durSec % 3600) / 60)}m` : durSec >= 60 ? `${Math.floor(durSec / 60)}m ${Math.floor(durSec % 60)}s` : `${durSec.toFixed(1)}s`;
                        return (
                          <tr key={i} style={{ borderBottom: '1px solid var(--border)', transition: 'background 0.15s', background: isLong ? 'var(--surface-raised)' : 'transparent', borderLeft: isLong ? '3px solid var(--color-down)' : '3px solid transparent' }}>
                            <td style={{ padding: '8px 12px', fontFamily: 'var(--font-mono)', fontSize: '12px' }}>{sq.pid}</td>
                            <td style={{ padding: '8px 12px', fontWeight: '500' }}>{sq.usename}</td>
                            <td style={{ padding: '8px 12px', fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--accent-text)' }}>{sq.client_addr || 'local'}</td>
                            <td style={{ padding: '8px 12px', fontSize: '12px', color: 'var(--text-secondary)' }}>{sq.application_name || 'n/a'}</td>
                            <td style={{ padding: '8px 12px', fontSize: '12px', color: 'var(--text-secondary)' }}>{sq.datname || 'n/a'}</td>
                            <td style={{ padding: '8px 12px' }}>
                              <span style={{
                                fontSize: '12px',
                                padding: '4px 8px',
                                borderRadius: '4px',
                                fontWeight: '600',
                                background: 'var(--surface-raised)',
                                border: '1px solid var(--border)',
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
                            <td style={{ padding: '8px 12px', fontWeight: '600', fontFamily: 'var(--font-mono)', fontSize: '12px', color: isLong ? 'var(--color-down)' : durSec > 30 ? 'var(--color-warning)' : 'var(--color-up)' }}>
                              {durStr}
                            </td>
                            <td style={{ padding: '8px 12px', minWidth: '320px' }}>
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
                                    display: 'block',
                                    background: 'var(--bg-secondary)',
                                    padding: '4px 8px',
                                    borderRadius: '4px',
                                    border: '1px solid var(--border)'
                                  }}
                                  title={sq.query}
                                >
                                  <code>{sq.query}</code>
                                </div>
                                <button
                                  type="button"
                                  title="Copy SQL Query"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleCopyQuery(i, sq.query);
                                  }}
                                  style={{
                                    fontSize: '12px',
                                    padding: '4px 8px',
                                    background: 'var(--bg-elevated)',
                                    border: '1px solid var(--border)',
                                    borderRadius: '4px',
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
              <div role="tabpanel" id="tabpanel-tables" aria-labelledby="tab-tables" style={{ maxHeight: '340px', overflowY: 'auto', borderRadius: '8px', border: '1px solid var(--border)' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px', textAlign: 'left' }}>
                  <caption className="sr-only">Database and collection sizes</caption>
                  <thead>
                    <tr style={{ background: 'var(--bg-elevated)', borderBottom: '1px solid var(--border)', position: 'sticky', top: 0, zIndex: 1 }}>
                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>#</th>
                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>{isPostgres ? 'Database Name' : isRedis ? 'Keyspace' : 'Collection'}</th>
                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px', textAlign: 'right' }}>Size</th>
                    </tr>
                  </thead>
                  <tbody>
                    {dbEngineStatus.tables?.map((tbl: any, i: number) => {
                      return (
                        <tr key={i} style={{ borderBottom: '1px solid var(--border)', background: 'transparent', transition: 'background 0.15s' }}>
                          <td style={{ padding: '8px 12px', fontSize: '12px', color: 'var(--text-muted)', fontFamily: 'var(--font-mono)' }}>{i + 1}</td>
                          <td style={{ padding: '8px 12px', fontWeight: '400', color: 'var(--text-primary)' }}>
                            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                              <Database size={12} style={{ color: 'var(--text-muted)', opacity: 0.4, flexShrink: 0 }} />
                              {tbl.table_name}
                            </span>
                          </td>
                          <td style={{ padding: '8px 12px', textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: '500' }}>{tbl.total_size}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}

            {isPostgres && effectiveTab === 'tablespaces' && (
              <div role="tabpanel" id="tabpanel-tablespaces" aria-labelledby="tab-tablespaces" style={{ maxHeight: '340px', overflowY: 'auto', borderRadius: '8px', border: '1px solid var(--border)' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px', textAlign: 'left' }}>
                  <caption className="sr-only">Storage tablespace allocations</caption>
                  <thead>
                    <tr style={{ background: 'var(--bg-elevated)', borderBottom: '1px solid var(--border)', position: 'sticky', top: 0, zIndex: 1 }}>
                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>#</th>
                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Tablespace Name</th>
                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Location / Path</th>
                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px', textAlign: 'right' }}>Total Size</th>
                    </tr>
                  </thead>
                  <tbody>
                    {dbEngineStatus.tablespaces && dbEngineStatus.tablespaces.length > 0 ? (
                      dbEngineStatus.tablespaces.map((ts: any, i: number) => (
                        <tr key={i} style={{ borderBottom: '1px solid var(--border)', background: 'transparent' }}>
                          <td style={{ padding: '8px 12px', fontSize: '12px', color: 'var(--text-muted)', fontFamily: 'var(--font-mono)' }}>{i + 1}</td>
                          <td style={{ padding: '8px 12px', fontWeight: '600', color: 'var(--text-primary)' }}>
                            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                              <HardDrive size={12} style={{ color: 'var(--accent-text)', flexShrink: 0 }} />
                              {ts.tablespace_name}
                            </span>
                          </td>
                          <td style={{ padding: '8px 12px', fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--text-secondary)' }}>{ts.location}</td>
                          <td style={{ padding: '8px 12px', textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: '600', color: 'var(--accent-text)' }}>{ts.size}</td>
                        </tr>
                      ))
                    ) : (
                      <tr>
                        <td colSpan={4} style={{ padding: '20px', textAlign: 'center', color: 'var(--text-muted)' }}>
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
            {sm.type?.toLowerCase() === 'db' ? 'PostgreSQL Metrics'
              : sm.type?.toLowerCase() === 'mongodb' ? 'MongoDB Metrics'
                : 'Redis Metrics'}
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
            <h2 style={{ fontSize: 'inherit', margin: 0, fontWeight: 'inherit' }}>Database Query Latency (24h)</h2>
          </div>
          <Suspense fallback={<ChartSkeleton />}>
            <LatencyChart heartbeats={heartbeats} variant="database" />
          </Suspense>
        </div>
      )}
    </div>
  );
}
