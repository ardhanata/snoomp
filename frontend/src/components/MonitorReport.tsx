import { useState, useEffect } from 'react';
import { Cpu, DownloadSimple, FileText, Pulse, X } from '@phosphor-icons/react';
import IconButton from './IconButton';
import Dialog from './Dialog';
import { plural } from '../utils/plural';
import { formatDateTime, formatDuration } from '../utils/time';
import { API_URL, authHeaders } from '../lib/session';
import { formatUptime } from '../utils/monitor';
import type { Session } from '../lib/session';

type Tab = 'availability' | 'utilization';

interface Props {
  monitor: any;
  session: Session;
  onClose: () => void;
  downloading: string | null;
  onDownload: (path: string, key: string) => void;
}

/** Availability and utilization of one monitor, on the screen and as PDF. */
export default function MonitorReport({ monitor, session, onClose, downloading, onDownload }: Props) {
  const { token, signOut, toast } = session;
  const [tab, setTab] = useState<Tab>('availability');
  const [hours, setHours] = useState(168);
  /** The report on the screen, with its question: it goes away as soon as the question changes. */
  const [loaded, setLoaded] = useState<{ tab: Tab; hours: number; data: any } | null>(null);

  useEffect(() => {
    let current = true;
    const load = async () => {
      let data = null;
      try {
        const res = await fetch(
          `${API_URL}/api/dashboard/targets/${encodeURIComponent(monitor.id)}/${tab === 'availability' ? 'report' : 'utilization-report'}?hours=${hours}`,
          { headers: authHeaders(token) });
        if (res.status === 401) { signOut(); return; }
        if (res.ok) data = await res.json();
        else if (current) toast('The report is not ready. Try again.', 'error');
      } catch {
        if (current) toast('Snoomp cannot connect to the server. Try again.', 'error');
      }
      // Without this, a slow answer for the period before replaces the correct one.
      if (current) setLoaded({ tab, hours, data });
    };
    load();
    return () => { current = false; };
  }, [monitor.id, tab, hours]); // eslint-disable-line

  const loading = loaded?.tab !== tab || loaded.hours !== hours;
  const reportData = tab === 'availability' ? loaded?.data : null;
  const utilizationData = tab === 'utilization' ? loaded?.data : null;

  return (
    <Dialog isOpen onClose={onClose} aria-labelledby="report-modal-title" className="modal-content" style={{ width: '640px', maxWidth: '95vw', background: 'var(--bg-elevated)' }}>
      <div className="modal-header">
        <h3 id="report-modal-title">
          Reports
        </h3>
        <IconButton
          icon={<X size={16} />}
          variant="neutral"
          size="sm"
          title="Close modal"
          aria-label="Close modal"
          onClick={onClose}
        />
      </div>

      <div className="report-tab-switcher" role="tablist" aria-label="Report type">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'availability'}
          className={`report-tab-btn ${tab === 'availability' ? 'active' : ''}`}
          onClick={() => setTab('availability')}
        >
          <FileText size={16} style={{ marginRight: '8px' }} />
          Availability
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'utilization'}
          className={`report-tab-btn ${tab === 'utilization' ? 'active' : ''}`}
          onClick={() => setTab('utilization')}
        >
          <Pulse size={16} style={{ marginRight: '8px' }} />
          Utilization
        </button>
      </div>

      <div style={{ marginBottom: '16px' }}>
        <div style={{ fontWeight: '700', fontSize: '14px', color: 'var(--text-primary)' }}>{monitor.name}</div>
        <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>{monitor.host} ({monitor.type.toUpperCase()})</div>
      </div>

      <div className="form-group" style={{ marginBottom: '16px' }}>
        <label htmlFor="report-time-range">Report period</label>
        <select
          id="report-time-range"
          value={hours}
          onChange={e => setHours(Number(e.target.value))}
          style={{ width: '100%', padding: '12px' }}
        >
          <option value={24}>Last 24 hours</option>
          <option value={168}>Last 7 days</option>
          <option value={720}>Last 30 days</option>
          <option value={2160}>Last 90 days</option>
        </select>
      </div>

      {tab === 'availability' && (
        loading ? (
          <div aria-live="polite" style={{ padding: '40px 0', textAlign: 'center', color: 'var(--text-muted)' }}>
            Loading data…
          </div>
        ) : reportData ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            {reportData.uptime_pct === null ? <p className="fleet-empty">No checks that count in this period.</p> : (
              <dl className="report-facts">
                <div><dt>Availability</dt><dd>{reportData.uptime_pct.toFixed(2)}%</dd></div>
                <div><dt>Outages</dt><dd className={reportData.failures ? 'tone-down' : undefined}>{reportData.failures}</dd></div>
                <div><dt>Downtime</dt><dd>{formatDuration(reportData.total_downtime_sec * 1000)}</dd></div>
                <div><dt>Mean outage</dt><dd>{reportData.mttr_min === null ? '—' : formatDuration(reportData.mttr_min * 60_000)}</dd></div>
              </dl>
            )}
            {reportData.data_since ? <p className="fleet-note">Checks since {formatDateTime(reportData.data_since)}.</p> : null}

            <div className="form-actions" style={{ marginTop: '12px' }}>
              <button className="secondary" onClick={onClose}>Close</button>
              <button
                type="button"
                className="btn-primary"
                disabled={downloading === 'monitor' || reportData.uptime_pct === null}
                onClick={() => onDownload(
                  `/api/reports/targets/${encodeURIComponent(monitor.id)}.pdf?hours=${hours}`,
                  'monitor',
                )}
              >
                <DownloadSimple size={16} aria-hidden="true" />
                {downloading === 'monitor' ? 'Building PDF…' : 'Download PDF'}
              </button>
            </div>
          </div>
        ) : null
      )}

      {tab === 'utilization' && (
        loading ? (
          <div aria-live="polite" style={{ padding: '40px 0', textAlign: 'center', color: 'var(--text-muted)' }}>
            Loading data…
          </div>
        ) : utilizationData ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            {!utilizationData.has_metrics ? (
              <div style={{ padding: '24px 16px', textAlign: 'center', background: 'var(--surface-raised)', borderRadius: '8px', border: '1px solid var(--border)' }}>
                <Cpu size={28} style={{ color: 'var(--text-muted)', marginBottom: '8px', opacity: 0.7 }} />
                <div style={{ fontSize: '14px', fontWeight: '600', color: 'var(--text-primary)', marginBottom: '4px' }}>
                  No resource data
                </div>
                <div style={{ fontSize: '12px', color: 'var(--text-muted)', maxWidth: '420px', margin: '0 auto' }}>
                  {utilizationData.message || 'This report is available for SSH, SNMP, WinRM, push and database monitors.'}
                </div>
              </div>
            ) : (
              <>
                <div className={`report-verdict-banner ${utilizationData.verdict_level}`}>
                  <div>
                    <div style={{ fontSize: '14px', fontWeight: '700', color: 'var(--text-primary)' }}>
                      {utilizationData.verdict}
                    </div>
                    <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                      {utilizationData.verdict_summary}
                    </div>
                  </div>
                </div>

                <dl className="report-facts">
                  {([['CPU', utilizationData.cpu, '%'], ['Memory', utilizationData.memory, '%'], ['Disk', utilizationData.disk, '%'],
                    ['Connections', utilizationData.database?.connections, ''], ['Cache hit ratio', utilizationData.database?.cache_hit_ratio, '%']] as [string, any, string][])
                    .filter(([, stats]) => stats).map(([label, stats, unit]) => (
                      <div key={label}><dt>{label}</dt><dd>{stats.avg}{unit}</dd><dd className="fleet-note">Peak {stats.max}{unit}</dd></div>
                    ))}
                </dl>

                {utilizationData.partitions && utilizationData.partitions.length > 0 && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                    <div style={{ fontSize: '12px', fontWeight: '700', color: 'var(--text-secondary)', textTransform: 'uppercase', letterSpacing: '0.5px' }}>
                      Fullest volumes
                    </div>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                      {utilizationData.partitions.slice(0, 4).map((p: any, idx: number) => (
                        <div key={idx} className="report-partition-row">
                          <span style={{ fontWeight: '600', color: 'var(--text-primary)' }}>{p.mount}</span>
                          <span style={{ color: 'var(--text-muted)' }}>
                            {p.used_gb != null && p.size_gb != null
                              ? `${p.used_gb >= 1 ? `${p.used_gb.toFixed(1)}` : `${Math.round(p.used_gb * 1024)}M`} / ${p.size_gb >= 1 ? `${p.size_gb.toFixed(1)} GB` : `${Math.round(p.size_gb * 1024)} MB`}`
                              : (p.size_gb != null ? (p.size_gb >= 1 ? `${p.size_gb.toFixed(1)} GB` : `${Math.round(p.size_gb * 1024)} MB`) : '')}
                          </span>
                          <span style={{ fontWeight: '700', color: p.use_pct >= (utilizationData.limits?.disk_crit ?? 101) ? 'var(--color-down)' : p.use_pct >= (utilizationData.limits?.disk_warn ?? 101) ? 'var(--warn)' : 'var(--text-primary)' }}>
                            {p.use_pct != null ? `${p.use_pct.toFixed(1)}%` : '-'}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <p className="fleet-note">
                  {utilizationData.cpu ? `${plural(utilizationData.saturation?.total_spikes ?? 0, 'time')} above a limit.` : null}
                  {utilizationData.host_info?.uptime ? ` Uptime ${formatUptime(utilizationData.host_info.uptime)}.` : ''}
                </p>
              </>
            )}

            <div className="form-actions" style={{ marginTop: '12px' }}>
              <button className="secondary" onClick={onClose}>Close</button>
              <button
                type="button"
                className="btn-primary"
                disabled={downloading === 'utilization' || !utilizationData.has_metrics}
                onClick={() => onDownload(
                  `/api/reports/targets/${encodeURIComponent(monitor.id)}/utilization.pdf?hours=${hours}`,
                  'utilization',
                )}
              >
                <DownloadSimple size={16} aria-hidden="true" />
                {downloading === 'utilization' ? 'Building PDF…' : 'Download PDF'}
              </button>
            </div>
          </div>
        ) : null
      )}
    </Dialog>
  );
}
