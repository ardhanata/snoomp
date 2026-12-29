import { useState, useEffect, useRef, lazy, Suspense } from 'react';
import { ArrowsClockwise, Check, Copy, DotsThreeVertical, FileText, Pause, PencilSimple, Play, Trash, Wrench } from '@phosphor-icons/react';
import IconButton from './IconButton';
import { Icon } from './Icon';
import { TagChip } from './TagChip';
import { HttpLatencyProfiler } from './HttpLatencyProfiler';
import { copyToClipboard } from '../utils/clipboard';
import { plural } from '../utils/plural';
import { maintenanceNow } from '../utils/maintenance';
import { ChartSkeleton } from './ChartSkeleton';
import { asUtc, formatDateTime } from '../utils/time';
import { normalizeTags } from '../utils/tags';
import { API_URL, authHeaders } from '../lib/session';
import { monitorShareUrl } from '../utils/monitor';
import type { Session } from '../lib/session';
import type { MonitorActions } from '../hooks/useMonitorActions';
import type { MonitorDetails } from '../hooks/useMonitorDetails';
import HostResources from './HostResources';
import DatabaseDetails from './DatabaseDetails';
import type { DatabaseTab } from './DatabaseDetails';

const MonitorIncidents = lazy(() => import('./IncidentsPage').then(m => ({ default: m.MonitorIncidents })));
const LatencyChart = lazy(() => import('./MetricsCharts').then(m => ({ default: m.LatencyChart })));

const checkedAt = (hb: any): number => Date.parse(asUtc(hb?.checked_at ?? ''));

interface Props {
  monitor: any;
  details: MonitorDetails;
  session: Session;
  actions: MonitorActions;
  isLight: boolean;
  tagColors?: Record<string, string>;
  /** Names of the status pages that show it. */
  onPages: string[];
  databaseTab: DatabaseTab;
  onDatabaseTab: (tab: DatabaseTab) => void;
  onEdit: () => void;
  onReport: () => void;
  onDeleted: () => void;
  onOpenIncidents: (params: string) => void;
  onOpenStatusPages: () => void;
}

/** The page of one monitor. */
export default function MonitorDetail({
  monitor: sm, details, session, actions, isLight, tagColors, onPages, databaseTab, onDatabaseTab,
  onEdit, onReport, onDeleted, onOpenIncidents, onOpenStatusPages,
}: Props) {
  const { token, role } = session;
  const { heartbeats } = details;
  const [shareState, setShareState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const [detailMenuOpen, setDetailMenuOpen] = useState(false);
  const detailMenuRef = useRef<HTMLDivElement>(null);
  const detailMenuBtnRef = useRef<HTMLButtonElement>(null);
  const isHostMetricType = ['snmp', 'ssh', 'winrm', 'push'].includes(sm.type?.toLowerCase());
  const isDatabaseType = ['db', 'mongodb', 'redis'].includes(sm.type?.toLowerCase());
  const isPushType = sm.type?.toLowerCase() === 'push';
  const canManagePushToken = isPushType && role !== 'viewer' && Boolean(token);
  const [pushToken, setPushToken] = useState('');
  const [pushTokenError, setPushTokenError] = useState('');
  const [pushTokenBusy, setPushTokenBusy] = useState(false);
  // Server time of the latest check at the click; the browser clock can differ.
  const awaitedAfter = useRef<number | null>(null);
  const giveUpTimer = useRef<number>();
  const [pulse, setPulse] = useState<any>(null);

  const checkNow = () => {
    awaitedAfter.current = Math.max(0, ...heartbeats.map(checkedAt).filter(Number.isFinite));
    window.clearTimeout(giveUpTimer.current);
    giveUpTimer.current = window.setTimeout(() => { awaitedAfter.current = null; }, 180_000);
    actions.checkNow(sm.id);
  };

  useEffect(() => () => window.clearTimeout(giveUpTimer.current), []);

  useEffect(() => {
    const after = awaitedAfter.current;
    const newest = heartbeats[heartbeats.length - 1];
    if (after === null || !(checkedAt(newest) > after)) return;
    awaitedAfter.current = null;
    window.clearTimeout(giveUpTimer.current);
    setPulse(newest);
  }, [heartbeats]);

  useEffect(() => {
    if (!pulse) return;
    const timer = window.setTimeout(() => setPulse(null), 1200);
    return () => window.clearTimeout(timer);
  }, [pulse]);

  useEffect(() => {
    if (!canManagePushToken) {
      setPushToken('');
      setPushTokenError('');
      return;
    }
    const abort = new AbortController();
    setPushTokenError('');
    fetch(`${API_URL}/api/targets/${sm.id}/push-token`, {
      headers: authHeaders(token),
      signal: abort.signal,
    })
      .then(async res => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        const value = typeof data?.push_token === 'string' ? data.push_token : typeof data?.token === 'string' ? data.token : '';
        if (!abort.signal.aborted) setPushToken(value);
      })
      .catch(() => {
        if (!abort.signal.aborted) {
          setPushToken('');
          setPushTokenError('Could not load push token.');
        }
      });
    return () => abort.abort();
  }, [canManagePushToken, sm.id, token]);

  const rotatePushToken = async () => {
    if (!canManagePushToken || pushTokenBusy) return;
    setPushTokenBusy(true);
    setPushTokenError('');
    try {
      const res = await fetch(`${API_URL}/api/targets/${sm.id}/push-token/rotate`, {
        method: 'POST',
        headers: authHeaders(token),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      const value = typeof data?.push_token === 'string' ? data.push_token : typeof data?.token === 'string' ? data.token : '';
      setPushToken(value);
    } catch {
      setPushTokenError('Could not rotate push token.');
    } finally {
      setPushTokenBusy(false);
    }
  };

  useEffect(() => {
    if (!detailMenuOpen) return;
    const handleDocumentClick = (e: MouseEvent) => {
      if (detailMenuRef.current && !detailMenuRef.current.contains(e.target as Node)) {
        setDetailMenuOpen(false);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setDetailMenuOpen(false);
        detailMenuBtnRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', handleDocumentClick);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleDocumentClick);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [detailMenuOpen]);

  return (
    <div className="anim-fade-in">
      <span className="sr-only" role="status">{pulse ? `New check result: ${pulse.status}.` : ''}</span>

      <div className="monitor-detail-header">
        <div>
          <div className="detail-title-row" style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
            {(() => {
              const rawStatus = maintenanceNow(sm) ? 'maintenance' : !sm.enabled ? 'off' : (sm.status || 'off').toLowerCase();
              const statusKey = rawStatus === 'up' ? 'up' : rawStatus === 'down' ? 'down' : ['warning', 'warn', 'degraded'].includes(rawStatus) ? 'warn' : rawStatus === 'critical' ? 'critical' : rawStatus === 'maintenance' ? 'maintenance' : 'off';
              const dotColor = statusKey === 'up' ? 'var(--up)' : statusKey === 'down' || statusKey === 'critical' ? 'var(--down)' : statusKey === 'warn' ? 'var(--warn)' : statusKey === 'maintenance' ? 'var(--c1)' : 'var(--muted)';
              const statusLabel = statusKey === 'up' ? 'Up' : statusKey === 'down' ? 'Down' : statusKey === 'warn' ? 'Warn' : statusKey === 'critical' ? 'Critical' : statusKey === 'maintenance' ? 'Maintenance' : 'Off';
              return (
                <div
                  className={pulse ? 'status-badge result-pulse' : 'status-badge'}
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: '8px',
                    padding: '4px 8px',
                    borderRadius: '8px',
                    background: 'var(--panel2)',
                    border: '1px solid var(--border)',
                    fontSize: '12px',
                    fontWeight: 600,
                    color: 'var(--text)'
                  }}
                >
                  <span
                    style={{
                      width: '8px',
                      height: '8px',
                      borderRadius: '50%',
                      backgroundColor: dotColor,
                      flexShrink: 0
                    }}
                    aria-hidden="true"
                  />
                  <span>{statusLabel}</span>
                </div>
              );
            })()}
            <h1 style={{ fontSize: '28px', fontWeight: 600, color: 'var(--text)', margin: 0 }}>
              {sm.name}
            </h1>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '12px', marginTop: '8px', flexWrap: 'wrap' }}>
            <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--muted)' }}>
              {sm.type?.toLowerCase().startsWith('http') ? (
                <a
                  href={`${sm.config_json?.scheme === 'https' ? 'https' : 'http'}://${sm.host}${sm.port ? `:${sm.port}` : ''}${sm.path || ''}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  style={{ color: 'var(--accent-text)', textDecoration: 'none' }}
                >
                  {sm.host}{sm.port ? `:${sm.port}` : ''}{sm.path || ''}
                </a>
              ) : (
                <>{sm.host}{sm.port ? `:${sm.port}` : ''}{sm.path || ''}</>
              )}
              {sm.response_time_ms > 0 && (
                <span style={{ marginLeft: '12px', color: 'var(--text)', fontVariantNumeric: 'tabular-nums' }}>
                  {sm.response_time_ms.toFixed(1)} ms
                </span>
              )}
            </div>
            {sm.tags && sm.tags.length > 0 && (
              <div style={{ display: 'inline-flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                {normalizeTags(sm.tags).map((t: string) => (
                  <TagChip key={t} tag={t} isLight={isLight} tagColorsMap={tagColors} />
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="monitor-detail-actions" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          {role !== 'viewer' && (
            <>
              <button
                type="button"
                className="primary"
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '8px',
                  padding: '8px 16px',
                  fontSize: '14px',
                  fontWeight: 600,
                  borderRadius: '8px',
                  height: '36px',
                  minHeight: '36px'
                }}
                onClick={checkNow}
                title="Trigger immediate check"
              >
                <Icon icon={ArrowsClockwise} size={16} />
                <span>Check now</span>
              </button>

              <button
                type="button"
                className="secondary"
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '8px',
                  padding: '8px 16px',
                  fontSize: '14px',
                  fontWeight: 500,
                  borderRadius: '8px',
                  height: '36px',
                  minHeight: '36px'
                }}
                onClick={() => actions.toggle(sm)}
                title={sm.enabled ? 'Pause monitor' : 'Resume monitor'}
              >
                <Icon icon={sm.enabled ? Pause : Play} size={16} />
                <span>{sm.enabled ? 'Pause' : 'Resume'}</span>
              </button>
            </>
          )}

          <div style={{ position: 'relative' }} ref={detailMenuRef}>
            <IconButton
              ref={detailMenuBtnRef}
              icon={<Icon icon={DotsThreeVertical} size={20} weight="bold" />}
              variant="neutral"
              size="md"
              title="More actions"
              aria-label="More actions"
              aria-expanded={detailMenuOpen}
              aria-haspopup="true"
              onClick={() => setDetailMenuOpen(prev => !prev)}
            />

            {detailMenuOpen && (
              <div
                className="overflow-dropdown-menu"
                aria-label="Monitor actions"
                style={{ minWidth: '264px', whiteSpace: 'nowrap' }}
              >
                <button
                  type="button"
                  className="dropdown-item"
                  onClick={async () => {
                    setDetailMenuOpen(false);
                    detailMenuBtnRef.current?.focus();
                    const url = monitorShareUrl(sm.id);
                    const ok = await copyToClipboard(url);
                    setShareState(ok ? 'copied' : 'failed');
                    setTimeout(() => setShareState('idle'), 2500);
                  }}
                >
                  <Icon icon={shareState === 'copied' ? Check : Copy} size={16} />
                  <span>{shareState === 'copied' ? 'Link copied' : 'Copy link'}</span>
                </button>

                <button
                  type="button"
                  className="dropdown-item"
                  onClick={() => {
                    setDetailMenuOpen(false);
                    detailMenuBtnRef.current?.focus();
                    onReport();
                  }}
                >
                  <Icon icon={FileText} size={16} />
                  <span>Reports</span>
                </button>

                {role !== 'viewer' && (
                  <>
                    <button
                      type="button"
                      className="dropdown-item"
                      onClick={() => {
                        setDetailMenuOpen(false);
                        detailMenuBtnRef.current?.focus();
                        onEdit();
                      }}
                    >
                      <Icon icon={PencilSimple} size={16} />
                      <span>Edit monitor</span>
                    </button>

                    <button
                      type="button"
                      className="dropdown-item"
                      onClick={() => {
                        setDetailMenuOpen(false);
                        onOpenIncidents(`&incTab=maintenance&incPlan=${encodeURIComponent(sm.id)}`);
                      }}
                    >
                      <Icon icon={Wrench} size={16} />
                      <span>Plan maintenance</span>
                    </button>

                    <div className="dropdown-divider" />

                    <button
                      type="button"
                      className="dropdown-item dropdown-item--danger"
                      style={{ color: 'var(--down)' }}
                      onClick={() => {
                        setDetailMenuOpen(false);
                        detailMenuBtnRef.current?.focus();
                        actions.remove(sm.id).then(deleted => { if (deleted) onDeleted(); });
                      }}
                    >
                      <Icon icon={Trash} size={16} />
                      <span>Delete monitor</span>
                    </button>
                  </>
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      <div className="monitor-detail-body" style={{ padding: '24px 28px', display: 'flex', flexDirection: 'column', gap: '16px' }}>
        {onPages.length ? (
          <p style={{ fontSize: '14px', color: 'var(--muted)' }}>
            On {plural(onPages.length, 'status page')}: {onPages.join(', ')}{' '}
            <button type="button" className="link-button" onClick={onOpenStatusPages}>Open status pages</button>
          </p>
        ) : null}

        {maintenanceNow(sm) ? (
          <p className="work-now">
            <Wrench size={20} weight="fill" aria-hidden="true" />
            <strong>{maintenanceNow(sm)?.reason}</strong>
            <span>Until {formatDateTime(maintenanceNow(sm)?.ends_at as string)}. Checks are ignored and alerts are muted.</span>
            <button type="button" className="link-button" onClick={() => onOpenIncidents('&incTab=maintenance')}>Open maintenance</button>
          </p>
        ) : null}

        {(() => {
          const upChecks = heartbeats.filter((hb: any) => hb.status === 'up').length;
          const totalChecks = heartbeats.length;
          const summaryText = `${upChecks} of ${totalChecks} up`;
          return (
            <div className="detail-section" style={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: '12px', padding: '20px' }}>
            <div className="section-title" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '12px' }}>
              <h2 style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)', margin: 0 }}>Last 60 checks</h2>
              <span style={{ fontSize: '12px', color: 'var(--muted)', fontFamily: 'var(--font-mono)', fontVariantNumeric: 'tabular-nums' }}>
                {summaryText}
              </span>
            </div>
            <div
              className="heartbeat-timeline"
              role="img"
              aria-label={summaryText}
              style={{ display: 'flex', gap: '4px', height: '28px', width: '100%' }}
            >
              {heartbeats.map((hb: any, i: number) => (
                <div
                  key={hb.id || i}
                  className={`hb-block ${hb.status}${pulse && hb === pulse ? ' result-pulse' : ''}`}
                  style={{ flex: 1, borderRadius: '2px', minWidth: 0 }}
                  title={`${formatDateTime(hb.checked_at)} - Status: ${(hb.status || '').toUpperCase()} - Latency: ${new Intl.NumberFormat(navigator.language).format(hb.response_time_ms || 0)} ms${hb.error ? ' - ' + hb.error : ''}`}
                />
              ))}
              {heartbeats.length === 0 && (
                <div style={{ color: 'var(--muted)', fontSize: '12px', display: 'flex', alignItems: 'center' }}>
                  No check data.
                </div>
              )}
            </div>
            <div className="timeline-footer" style={{ display: 'flex', justifyContent: 'space-between', marginTop: '8px', fontSize: '12px', color: 'var(--muted)' }}>
              <span>Oldest</span>
              <span>Now</span>
            </div>
          </div>
        );
      })()}

      <Suspense fallback={null}>
        <MonitorIncidents monitorId={sm.id} status={sm.status} token={token} apiUrl={API_URL} onShowAll={() => onOpenIncidents(`&incPeriod=2160&incMonitor=${encodeURIComponent(sm.id)}`)} />
      </Suspense>

      {isHostMetricType && sm.metrics && (
        <HostResources monitor={sm} history={details.metricsHistory} hours={details.resourceHours} onHours={details.setResourceHours} />
      )}

      {isDatabaseType && <DatabaseDetails monitor={sm} details={details} tab={databaseTab} onTab={onDatabaseTab} />}

      {!isHostMetricType && !isDatabaseType && (
        <div className="detail-section">
          <div className="section-title">
            <h2 style={{ fontSize: 'inherit', margin: 0, fontWeight: 'inherit' }}>Response Latency</h2>
          </div>
          {heartbeats.length > 0 ? (
            <div className="chart-section">
              <Suspense fallback={<ChartSkeleton />}>
                <LatencyChart heartbeats={heartbeats} variant="standard" />
              </Suspense>
            </div>
          ) : (
            <div style={{ color: 'var(--text-muted)', fontSize: '12px', textAlign: 'center', padding: '20px' }}>No chart data.</div>
          )}

          {sm.type?.toLowerCase() === 'http' && sm.metrics?.timing?.dns_ms != null && (
            <HttpLatencyProfiler monitor={sm} />
          )}
        </div>
      )}

      {sm.error && (
        <div className="detail-section">
          <div className="error-alert">
            <div className="error-alert-title">Active Error</div>
            <div className="error-alert-msg">{sm.error}</div>
          </div>
        </div>
      )}

      {isPushType && (
        <div className="detail-section">
          <div className="push-info-card">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '12px', flexWrap: 'wrap' }}>
              <div className="push-info-title">Push Monitor Setup</div>
              {canManagePushToken && (
                <button
                  type="button"
                  className="secondary"
                  disabled={pushTokenBusy}
                  onClick={rotatePushToken}
                  style={{ fontSize: '12px', padding: '6px 12px' }}
                >
                  {pushTokenBusy ? 'Rotating…' : 'Rotate token'}
                </button>
              )}
            </div>
            {role === 'viewer' ? (
              <p className="push-info-desc">
                Push token and setup commands are hidden for viewer accounts. Ask an editor or administrator for the push token.
              </p>
            ) : pushTokenError ? (
              <p className="push-info-desc" role="alert">{pushTokenError}</p>
            ) : !pushToken ? (
              <p className="push-info-desc">Loading push token…</p>
            ) : (
              <>
                <p className="push-info-desc">Run one of these commands from a script or a cron job.</p>
                <div className="code-block" tabIndex={0}>
                  {`# Heartbeat ping:
curl -H "X-Push-Token: ${pushToken}" \\
  "${API_URL}/api/dashboard/push/${sm.id}"

# Push metrics:
curl -X POST -H "Content-Type: application/json" \\
  -H "X-Push-Token: ${pushToken}" \\
  -d '{"cpu_percent":12.5,"mem_percent":45.0,"disk_percent":30.0,"uptime":"5 days"}' \\
  "${API_URL}/api/dashboard/push/${sm.id}"`}
                </div>
              </>
            )}
          </div>
        </div>
      )}
      </div>
    </div>
  );
}
