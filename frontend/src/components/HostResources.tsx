import { lazy, Suspense } from 'react';
import { CheckCircle, Pulse, Warning, XCircle } from '@phosphor-icons/react';
import { ChartSkeleton } from './ChartSkeleton';
import { Meter, ResourceMeter, percentText } from './ResourceMeter';
import { visibleVolumes, formatUptime } from '../utils/monitor';

const ResourceHistoryChart = lazy(() => import('./MetricsCharts').then(m => ({ default: m.ResourceHistoryChart })));

interface Props {
  monitor: any;
  history: any[];
  hours: number;
  onHours: (hours: number) => void;
}

/** CPU, memory, disk and volumes of a server, now and over time. */
export default function HostResources({ monitor: sm, history, hours, onHours }: Props) {
  return (
    <>
      <div className="system-metrics-grid" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 340px), 1fr))', gap: '16px' }}>
        <div className="system-panel" style={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: '12px', padding: '20px' }}>
          <h2 style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)', margin: '0 0 16px 0' }}>Resources</h2>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            <ResourceMeter name="CPU" value={sm.metrics.cpu_percent} note={sm.metrics.cpu_cores != null ? `${sm.metrics.cpu_cores} cores` : null} />
            <ResourceMeter name="Memory" value={sm.metrics.mem_percent} note={sm.metrics.ram_total_gb != null ? `${sm.metrics.ram_total_gb} GB total` : null} />
            <ResourceMeter name="Disk" value={sm.metrics.disk_percent} note={sm.metrics.disk_total_gb != null ? `${sm.metrics.disk_total_gb} GB total` : null} />
          </div>

          <div style={{ height: '1px', background: 'var(--border)', margin: '16px 0' }} />

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' }}>
            <div>
              <div style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)' }}>Uptime</div>
              <div style={{ fontSize: '12px', color: 'var(--muted)', marginTop: '4px' }}>Since last reboot</div>
            </div>
            <div style={{ fontFamily: 'var(--font-mono)', fontSize: '14px', fontWeight: 600, color: 'var(--text)', fontVariantNumeric: 'tabular-nums' }}>
              {formatUptime(typeof sm.metrics?.uptime === 'string' ? sm.metrics.uptime : null)}
            </div>
          </div>
        </div>

        {(() => {
          const visibleDisks = visibleVolumes(sm.metrics.disks);
          const hiddenCount = (sm.metrics.disks?.length || 0) - visibleDisks.length;
          return (
            <div
              className="system-panel"
              style={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: '12px', padding: '20px' }}
            >
              <h2
                style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)', margin: '0 0 16px 0', cursor: hiddenCount > 0 ? 'help' : 'default' }}
                title={hiddenCount > 0 ? `${hiddenCount} system volumes hidden` : undefined}
              >
                Volumes
              </h2>

              {visibleDisks.length === 0 ? (
                <div style={{ color: 'var(--muted)', fontSize: '12px', padding: '16px 0', textAlign: 'center' }}>
                  No volume data.
                </div>
              ) : (
                <table className="volumes-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
                  <thead>
                    <tr style={{ borderBottom: '1px solid var(--border)', textAlign: 'left', color: 'var(--muted)' }}>
                      <th scope="col" style={{ padding: '8px 0', fontWeight: 500 }}>Mount</th>
                      <th scope="col" style={{ padding: '8px 12px', fontWeight: 500, width: '152px' }}>Used</th>
                      <th scope="col" style={{ padding: '8px 0', fontWeight: 500, textAlign: 'right', width: '72px' }}>Size</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleDisks.map((dk: any, idx: number) => {
                      const pct = dk.used_percent ?? dk.use_pct;
                      const fs = typeof dk.filesystem === 'string' ? dk.filesystem.trim() : '';
                      const isWindowsDrive = /^[A-Za-z]:(?:\\.*|\/?)$/.test(fs);
                      const isNfs = (Boolean(fs) && !isWindowsDrive && fs.includes(':')) || (typeof dk.mount === 'string' && dk.mount.toLowerCase().includes('nfs'));
                      return (
                        <tr key={idx} style={{ borderBottom: idx < visibleDisks.length - 1 ? '1px solid var(--border)' : 'none' }}>
                          <td style={{ padding: '8px 0', verticalAlign: 'middle' }}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                              <span style={{ fontWeight: 600, color: 'var(--text)' }} title={dk.mount}>
                                {dk.mount}
                              </span>
                              {isNfs && (
                                <span style={{ fontSize: '12px', background: 'var(--panel2)', border: '1px solid var(--border)', color: 'var(--muted)', padding: '0px 4px', borderRadius: '4px', fontWeight: 500 }}>
                                  NFS
                                </span>
                              )}
                            </div>
                            {dk.filesystem && dk.filesystem.trim().toLowerCase() !== String(dk.mount || '').trim().toLowerCase() && (
                              <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--muted)', marginTop: '4px', maxWidth: '160px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={dk.filesystem}>
                                {dk.filesystem}
                              </div>
                            )}
                          </td>
                          <td style={{ padding: '8px 12px', verticalAlign: 'middle' }}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                              <Meter label={`${dk.mount} used`} value={pct} />
                              <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--text)', fontVariantNumeric: 'tabular-nums', minWidth: '36px', textAlign: 'right' }}>
                                {percentText(pct)}
                              </span>
                            </div>
                          </td>
                          <td style={{ padding: '8px 0', textAlign: 'right', verticalAlign: 'middle', fontFamily: 'var(--font-mono)', color: 'var(--text)', fontVariantNumeric: 'tabular-nums' }}>
                            {dk.size_gb != null ? `${dk.size_gb} GB` : 'n/a'}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          );
        })()}
      </div>

      {sm.type === 'ssh' && sm.response_time_ms >= 1000 && sm.metrics?.timing?.connect_ms != null && (
        <details style={{ marginTop: '16px', background: 'var(--panel)', border: '1px solid var(--warn)', borderRadius: '12px', padding: '12px 16px' }}>
          <summary style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', cursor: 'pointer', userSelect: 'none' }}>
            <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--warn)', display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
              <Pulse size={16} aria-hidden="true" />
              Slow check: time of each step
            </span>
            <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--warn)', fontFamily: 'var(--font-mono)' }}>
              Slowest step: {sm.metrics.timing.bottleneck}
            </span>
          </summary>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 200px), 1fr))', gap: '12px', marginTop: '12px' }}>
            <div style={{ background: 'var(--panel2)', border: '1px solid var(--border)', borderRadius: '8px', padding: '8px 12px' }}>
              <div style={{ fontSize: '12px', color: 'var(--muted)', marginBottom: '4px' }}>Connect and sign in</div>
              <div style={{ fontSize: '16px', fontWeight: 600, fontFamily: 'var(--font-mono)', color: sm.metrics.timing.connect_ms >= 500 ? 'var(--warn)' : 'var(--text)' }}>
                {sm.metrics.timing.connect_ms} ms
              </div>
            </div>
            <div style={{ background: 'var(--panel2)', border: '1px solid var(--border)', borderRadius: '8px', padding: '8px 12px' }}>
              <div style={{ fontSize: '12px', color: 'var(--muted)', marginBottom: '4px' }}>Run the commands</div>
              <div style={{ fontSize: '16px', fontWeight: 600, fontFamily: 'var(--font-mono)', color: sm.metrics.timing.exec_ms >= 500 ? 'var(--warn)' : 'var(--text)' }}>
                {sm.metrics.timing.exec_ms} ms
              </div>
            </div>
          </div>
        </details>
      )}

      {Array.isArray(sm.metrics?.services) && sm.metrics.services.length > 0 && (
        <div
          className="system-panel"
          style={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: '12px', padding: '20px', marginTop: '16px' }}
        >
          <h2 style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)', margin: '0 0 16px 0' }}>Windows Services</h2>
          <div style={{ overflowX: 'auto' }}>
            <table className="services-table">
              <thead>
                <tr>
                  <th scope="col">Service</th>
                  <th scope="col">Display name</th>
                  <th scope="col">Startup type</th>
                  <th scope="col">Status</th>
                </tr>
              </thead>
              <tbody>
                {sm.metrics.services.map((svc: any, idx: number) => {
                  const statusRaw = String(svc.status ?? svc.state ?? 'unknown').trim();
                  const statusLower = statusRaw.toLowerCase();
                  const isRunning = statusLower === 'running';
                  const isStopped = statusLower === 'stopped';
                  const badgeClass = isRunning ? 'is-running' : isStopped ? 'is-stopped' : 'is-other';
                  const label = statusRaw.charAt(0).toUpperCase() + statusRaw.slice(1);
                  return (
                    <tr key={`${svc.name ?? 'svc'}-${idx}`}>
                      <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 600 }}>{svc.name || 'n/a'}</td>
                      <td>{svc.display_name || svc.displayName || 'n/a'}</td>
                      <td style={{ color: 'var(--muted)' }}>{svc.start_type || svc.startup_type || svc.startType || 'n/a'}</td>
                      <td>
                        <span className={`service-status-badge ${badgeClass}`}>
                          {isRunning ? (
                            <CheckCircle size={14} weight="fill" aria-hidden="true" />
                          ) : isStopped ? (
                            <XCircle size={14} weight="fill" aria-hidden="true" />
                          ) : (
                            <Warning size={14} weight="fill" aria-hidden="true" />
                          )}
                          <span>{label}</span>
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {['snmp', 'ssh', 'winrm', 'push'].includes(sm.type?.toLowerCase()) && (
        <div className="resource-history-panel" style={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: '12px', padding: '20px' }}>
          <div style={{ marginBottom: '16px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '20px', flexWrap: 'wrap' }}>
              <h2 style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)', margin: 0 }}>Resource history</h2>
              <div style={{ display: 'flex', alignItems: 'center', gap: '16px', fontSize: '12px', color: 'var(--muted)' }}>
                <div style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                  <span style={{ width: '12px', height: '2px', background: 'var(--c1)', borderRadius: '1px' }} aria-hidden="true" />
                  <span>CPU</span>
                </div>
                <div style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                  <span style={{ width: '12px', height: '2px', background: 'var(--c2)', borderRadius: '1px' }} aria-hidden="true" />
                  <span>Memory</span>
                </div>
                <div style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                  <span style={{ width: '12px', height: '2px', background: 'var(--c3)', borderRadius: '1px' }} aria-hidden="true" />
                  <span>Disk</span>
                </div>
              </div>
            </div>

            <div className="segmented-toggle" role="group" aria-label="Timeframe">
              {[
                { label: '24 hours', value: 24 },
                { label: '7 days', value: 168 },
                { label: '30 days', value: 720 },
              ].map(t => (
                <button
                  key={t.value}
                  type="button"
                  className={`segmented-btn ${hours === t.value ? 'active' : ''}`}
                  aria-pressed={hours === t.value}
                  onClick={() => onHours(t.value)}
                >
                  {t.label}
                </button>
              ))}
            </div>
          </div>

          {history.length > 0 ? (
            <Suspense fallback={<ChartSkeleton />}>
              <ResourceHistoryChart metricsHistory={history} resourceHours={hours} />
            </Suspense>
          ) : (
            <div style={{ color: 'var(--muted)', fontSize: '12px', padding: '24px 0', textAlign: 'center' }}>
              No data for this period ({hours === 24 ? '24 hours' : hours === 168 ? '7 days' : '30 days'}).
            </div>
          )}
        </div>
      )}
    </>
  );
}
