import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  CheckCircle,
  CircleNotch,
  Clock,
  PaperPlaneTilt,
  PencilSimple,
  Plus,
  Trash,
  Warning,
  X,
  XCircle,
} from '@phosphor-icons/react';
import { confirmAction } from './ConfirmDialog';
import Dialog from './Dialog';
import IconButton from './IconButton';
import { plural } from '../utils/plural';
import { formatDateTime } from '../utils/time';

export interface ReportSchedule {
  id: string;
  name: string;
  report_type: ReportType;
  target_id: string | null;
  hcp_id: string | null;
  tenant_name: string | null;
  period: PeriodOption;
  frequency: FrequencyOption;
  day_of_week: number | null;
  day_of_month: number | null;
  hour_wib: number;
  recipients: string[];
  enabled: boolean;
  last_run_at: string | null;
  last_status: string | null;
  last_error: string | null;
}

type ReportType = 'fleet' | 'executive' | 'monitor' | 'utilization' | 'hcp_cluster' | 'hcp_tenant';
type PeriodOption = '24h' | '7d' | '30d' | '90d';
type FrequencyOption = 'daily' | 'weekly' | 'monthly';

interface HcpOption {
  id: string;
  name: string;
  tenant_name?: string;
}

interface Props {
  apiUrl: string;
  token: string | null;
  monitors: any[];
  onToast: (text: string, tone?: 'success' | 'error') => void;
}

const REPORT_TYPE_LABELS: Record<ReportType, string> = {
  fleet: 'Fleet Summary',
  executive: 'Executive Summary',
  monitor: 'Single Monitor',
  utilization: 'Resource Utilization',
  hcp_cluster: 'HCP Cluster',
  hcp_tenant: 'HCP Tenant',
};

const PERIOD_LABELS: Record<PeriodOption, string> = {
  '24h': '24 hours',
  '7d': '7 days',
  '30d': '30 days',
  '90d': '90 days',
};

const DAYS_OF_WEEK = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function formatHourWib(hour: number): string {
  const safe = Math.max(0, Math.min(23, Math.floor(Number(hour) || 0)));
  return `${String(safe).padStart(2, '0')}:00 WIB`;
}

function formatFrequency(s: ReportSchedule): string {
  const time = formatHourWib(s.hour_wib);
  if (s.frequency === 'weekly') {
    const day = DAYS_OF_WEEK[s.day_of_week ?? 0] ?? 'Mon';
    return `Weekly ${day} at ${time}`;
  }
  if (s.frequency === 'monthly') {
    const day = s.day_of_month ?? 1;
    return `Monthly day ${day} at ${time}`;
  }
  return `Daily at ${time}`;
}

function parseRecipients(raw: string): string[] {
  return raw
    .split(/[\n,]+/)
    .map(v => v.trim())
    .filter(Boolean);
}

async function apiRequest<T>(
  apiUrl: string,
  token: string | null,
  path: string,
  init?: RequestInit,
): Promise<T> {
  const res = await fetch(`${apiUrl}/api/report-schedules${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (typeof body?.detail === 'string') detail = body.detail;
      else if (Array.isArray(body?.detail) && body.detail[0]?.msg) detail = body.detail[0].msg;
    } catch {
      /* non-JSON response */
    }
    throw new Error(detail);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

interface EditorProps {
  apiUrl: string;
  token: string | null;
  monitors: any[];
  item?: ReportSchedule;
  onClose: () => void;
  onSaved: (message: string) => void;
}

const ScheduleEditor: React.FC<EditorProps> = ({ apiUrl, token, monitors, item, onClose, onSaved }) => {
  const [name, setName] = useState(item?.name ?? '');
  const [reportType, setReportType] = useState<ReportType>(item?.report_type ?? 'fleet');
  const [targetId, setTargetId] = useState(item?.target_id ?? '');
  const [hcpId, setHcpId] = useState(item?.hcp_id ?? '');
  const [tenantName, setTenantName] = useState(item?.tenant_name ?? '');
  const [period, setPeriod] = useState<PeriodOption>(item?.period ?? '7d');
  const [frequency, setFrequency] = useState<FrequencyOption>(item?.frequency ?? 'daily');
  const [dayOfWeek, setDayOfWeek] = useState<number>(item?.day_of_week ?? 0);
  const [dayOfMonth, setDayOfMonth] = useState<number>(item?.day_of_month ?? 1);
  const [hourWib, setHourWib] = useState<number>(item?.hour_wib ?? 7);
  const [recipientsRaw, setRecipientsRaw] = useState((item?.recipients ?? []).join('\n'));
  const [enabled, setEnabled] = useState(item ? item.enabled : true);
  const [hcpOptions, setHcpOptions] = useState<HcpOption[]>([]);
  const [hcpLoading, setHcpLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const needsMonitor = reportType === 'monitor' || reportType === 'utilization';
  const needsHcp = reportType === 'hcp_cluster' || reportType === 'hcp_tenant';
  const needsTenant = reportType === 'hcp_tenant';

  useEffect(() => {
    if (!needsHcp) return;
    let active = true;
    setHcpLoading(true);
    fetch(`${apiUrl}/api/hcp/tenants`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
      .then(res => (res.ok ? res.json() : []))
      .then(data => {
        if (!active) return;
        const list = Array.isArray(data) ? data : [];
        setHcpOptions(list.map((t: any) => ({ id: String(t.id), name: String(t.name || t.host || t.id), tenant_name: t.tenant_name })));
      })
      .catch(() => {
        if (active) setHcpOptions([]);
      })
      .finally(() => {
        if (active) setHcpLoading(false);
      });
    return () => {
      active = false;
    };
  }, [needsHcp, apiUrl, token]);

  const sortedMonitors = useMemo(
    () => [...monitors].sort((a, b) => String(a.name || '').localeCompare(String(b.name || ''))),
    [monitors],
  );

  const handleReportTypeChange = (next: ReportType) => {
    setReportType(next);
    if (next === 'executive' && period === '24h') {
      setPeriod('7d');
    }
    setError('');
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    e.stopPropagation();
    setError('');

    const cleanName = name.trim();
    if (!cleanName) {
      setError('Enter a schedule name.');
      return;
    }
    if (needsMonitor && !targetId) {
      setError('Select a monitor for this report.');
      return;
    }
    if (needsHcp && !hcpId) {
      setError('Select an HCP endpoint for this report.');
      return;
    }
    if (needsTenant && !tenantName.trim()) {
      setError('Enter a tenant name for the HCP tenant report.');
      return;
    }
    const recipients = parseRecipients(recipientsRaw);
    if (recipients.length === 0) {
      setError('Enter at least one recipient email address.');
      return;
    }
    const invalidEmail = recipients.find(addr => !EMAIL_RE.test(addr));
    if (invalidEmail) {
      setError(`Invalid email address: ${invalidEmail}`);
      return;
    }

    const payload = {
      name: cleanName,
      report_type: reportType,
      target_id: needsMonitor ? targetId : null,
      hcp_id: needsHcp ? hcpId : null,
      tenant_name: needsTenant ? tenantName.trim() : null,
      period: reportType === 'executive' && period === '24h' ? '7d' : period,
      frequency,
      day_of_week: frequency === 'weekly' ? dayOfWeek : null,
      day_of_month: frequency === 'monthly' ? dayOfMonth : null,
      hour_wib: hourWib,
      recipients,
      enabled,
    };

    setSaving(true);
    try {
      await apiRequest(apiUrl, token, item ? `/${encodeURIComponent(item.id)}` : '', {
        method: item ? 'PUT' : 'POST',
        body: JSON.stringify(payload),
      });
      onSaved(item ? 'Schedule updated' : 'Schedule created');
    } catch (err: any) {
      setError(err.message || 'Could not save the schedule.');
      setSaving(false);
    }
  };

  return (
    <Dialog guardInput isOpen onClose={onClose} aria-labelledby="schedule-dialog-title" className="modal-content">
      <div className="modal-header">
        <h2 id="schedule-dialog-title" className="inc-dialog-title">
          {item ? 'Edit scheduled report' : 'New scheduled report'}
        </h2>
        <IconButton icon={<X size={16} />} variant="neutral" size="sm" title="Close" aria-label="Close" onClick={onClose} />
      </div>
      <form onSubmit={handleSubmit} noValidate>
        <div className="form-group">
          <label htmlFor="schedule-name">Schedule name</label>
          <input
            id="schedule-name"
            type="text"
            required
            maxLength={100}
            placeholder="e.g. Daily Morning Fleet Brief"
            value={name}
            onChange={e => setName(e.target.value)}
          />
        </div>

        <div className="form-row">
          <div className="form-group">
            <label htmlFor="schedule-report-type">Report type</label>
            <select
              id="schedule-report-type"
              value={reportType}
              onChange={e => handleReportTypeChange(e.target.value as ReportType)}
            >
              {(Object.keys(REPORT_TYPE_LABELS) as ReportType[]).map(rt => (
                <option key={rt} value={rt}>{REPORT_TYPE_LABELS[rt]}</option>
              ))}
            </select>
          </div>
          <div className="form-group">
            <label htmlFor="schedule-period">Period</label>
            <select
              id="schedule-period"
              value={period}
              onChange={e => setPeriod(e.target.value as PeriodOption)}
            >
              {(Object.keys(PERIOD_LABELS) as PeriodOption[])
                .filter(p => !(reportType === 'executive' && p === '24h'))
                .map(p => (
                  <option key={p} value={p}>{PERIOD_LABELS[p]}</option>
                ))}
            </select>
          </div>
        </div>

        {needsMonitor && (
          <div className="form-group">
            <label htmlFor="schedule-monitor">Monitor</label>
            <select id="schedule-monitor" value={targetId} onChange={e => setTargetId(e.target.value)} required>
              <option value="">Select a monitor</option>
              {sortedMonitors.map(m => (
                <option key={m.id} value={m.id}>{m.name} ({m.host})</option>
              ))}
            </select>
          </div>
        )}

        {needsHcp && (
          <div className="form-row">
            <div className="form-group">
              <label htmlFor="schedule-hcp">HCP endpoint</label>
              <select
                id="schedule-hcp"
                value={hcpId}
                disabled={hcpLoading}
                onChange={e => setHcpId(e.target.value)}
                required
              >
                <option value="">{hcpLoading ? 'Loading HCP endpoints...' : 'Select an HCP endpoint'}</option>
                {hcpOptions.map(h => (
                  <option key={h.id} value={h.id}>{h.name}</option>
                ))}
              </select>
            </div>
            {needsTenant && (
              <div className="form-group">
                <label htmlFor="schedule-tenant">Tenant name</label>
                <input
                  id="schedule-tenant"
                  type="text"
                  required
                  maxLength={100}
                  placeholder="e.g. finance-prod"
                  value={tenantName}
                  onChange={e => setTenantName(e.target.value)}
                />
              </div>
            )}
          </div>
        )}

        <div className="form-row">
          <div className="form-group">
            <label htmlFor="schedule-frequency">Frequency</label>
            <select
              id="schedule-frequency"
              value={frequency}
              onChange={e => setFrequency(e.target.value as FrequencyOption)}
            >
              <option value="daily">Daily</option>
              <option value="weekly">Weekly</option>
              <option value="monthly">Monthly</option>
            </select>
          </div>

          {frequency === 'weekly' && (
            <div className="form-group">
              <label htmlFor="schedule-dow">Day of week</label>
              <select id="schedule-dow" value={dayOfWeek} onChange={e => setDayOfWeek(Number(e.target.value))}>
                {DAYS_OF_WEEK.map((d, idx) => (
                  <option key={d} value={idx}>{d}</option>
                ))}
              </select>
            </div>
          )}

          {frequency === 'monthly' && (
            <div className="form-group">
              <label htmlFor="schedule-dom">Day of month</label>
              <select id="schedule-dom" value={dayOfMonth} onChange={e => setDayOfMonth(Number(e.target.value))}>
                {Array.from({ length: 28 }, (_, i) => i + 1).map(day => (
                  <option key={day} value={day}>{day}</option>
                ))}
              </select>
            </div>
          )}

          <div className="form-group">
            <label htmlFor="schedule-hour">Send time (WIB)</label>
            <select id="schedule-hour" value={hourWib} onChange={e => setHourWib(Number(e.target.value))}>
              {Array.from({ length: 24 }, (_, h) => (
                <option key={h} value={h}>{formatHourWib(h)}</option>
              ))}
            </select>
          </div>
        </div>

        <div className="form-group">
          <label htmlFor="schedule-recipients">Recipients</label>
          <textarea
            id="schedule-recipients"
            rows={3}
            spellCheck={false}
            placeholder={'ops@example.com\nlead@example.com'}
            value={recipientsRaw}
            onChange={e => setRecipientsRaw(e.target.value)}
            aria-describedby="schedule-recipients-hint"
            className="credential-key"
          />
          <p id="schedule-recipients-hint" className="fleet-note">
            One email address per line, or separated by commas.
          </p>
        </div>

        <div className="form-group">
          <label className="schedule-toggle">
            <input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />
            <span>Enabled</span>
          </label>
        </div>

        {error ? <p className="inc-error" role="alert">{error}</p> : null}

        <div className="form-actions">
          <button type="button" className="secondary" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={saving}>
            {saving ? 'Saving...' : item ? 'Save changes' : 'Create schedule'}
          </button>
        </div>
      </form>
    </Dialog>
  );
};

const ReportSchedulesTab: React.FC<Props> = ({ apiUrl, token, monitors, onToast }) => {
  const [schedules, setSchedules] = useState<ReportSchedule[] | null>(null);
  const [smtpConfigured, setSmtpConfigured] = useState<boolean>(true);
  const [error, setError] = useState('');
  const [editing, setEditing] = useState<ReportSchedule | 'new' | null>(null);
  const [sendingId, setSendingId] = useState<string | null>(null);
  const [togglingId, setTogglingId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError('');
    try {
      const data = await apiRequest<any>(apiUrl, token, '');
      if (Array.isArray(data)) {
        setSchedules(data);
        setSmtpConfigured(true);
      } else {
        setSchedules(Array.isArray(data?.schedules) ? data.schedules : []);
        setSmtpConfigured(data?.smtp_configured !== false);
      }
    } catch (err: any) {
      setError(err.message || 'Could not load report schedules.');
    }
  }, [apiUrl, token]);

  useEffect(() => {
    load();
  }, [load]);

  const handleToggle = async (schedule: ReportSchedule) => {
    setTogglingId(schedule.id);
    try {
      const updated = await apiRequest<ReportSchedule>(apiUrl, token, `/${encodeURIComponent(schedule.id)}`, {
        method: 'PUT',
        body: JSON.stringify({ ...schedule, enabled: !schedule.enabled }),
      });
      setSchedules(prev => (prev ? prev.map(s => (s.id === schedule.id ? (updated?.id ? updated : { ...s, enabled: !s.enabled }) : s)) : prev));
      onToast(!schedule.enabled ? 'Schedule enabled' : 'Schedule paused');
    } catch (err: any) {
      onToast(err.message || 'Could not update schedule.', 'error');
    } finally {
      setTogglingId(null);
    }
  };

  const handleSendNow = async (schedule: ReportSchedule) => {
    setSendingId(schedule.id);
    try {
      await apiRequest(apiUrl, token, `/${encodeURIComponent(schedule.id)}/send-now`, {
        method: 'POST',
      });
      onToast(`Report "${schedule.name}" sent`);
      load();
    } catch (err: any) {
      onToast(err.message || 'Could not send report.', 'error');
      load();
    } finally {
      setSendingId(null);
    }
  };

  const handleDelete = async (schedule: ReportSchedule) => {
    const confirmed = await confirmAction({
      title: `Delete "${schedule.name}"?`,
      body: 'Snoomp stops sending this scheduled report. You cannot undo this action.',
      action: 'Delete schedule',
    });
    if (!confirmed) return;
    try {
      await apiRequest(apiUrl, token, `/${encodeURIComponent(schedule.id)}`, {
        method: 'DELETE',
      });
      onToast('Schedule deleted');
      load();
    } catch (err: any) {
      onToast(err.message || 'Could not delete schedule.', 'error');
    }
  };

  const handleSaved = (message: string) => {
    setEditing(null);
    onToast(message);
    load();
  };

  const monitorNameMap = useMemo(
    () => new Map(monitors.map(m => [m.id, m.name])),
    [monitors],
  );

  if (schedules === null && !error) {
    return (
      <div className="fleet-empty" role="status" style={{ display: 'flex', alignItems: 'center', gap: '8px', padding: '24px 0' }}>
        <CircleNotch size={16} className="spin" aria-hidden="true" />
        <span>Loading report schedules...</span>
      </div>
    );
  }

  if (schedules === null && error) {
    return (
      <div role="alert" style={{ padding: '16px', border: '1px solid var(--down)', borderRadius: 'var(--radius-md)', background: 'var(--panel)' }}>
        <p className="inc-error" style={{ marginBottom: '12px' }}>The report schedules did not load ({error}).</p>
        <button type="button" className="secondary" onClick={load}>Retry</button>
      </div>
    );
  }

  const list = schedules ?? [];

  return (
    <div id="pref-panel-reports" role="tabpanel" aria-labelledby="pref-tab-reports" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="credential-head" style={{ marginBottom: 0 }}>
        <p>Automate PDF report delivery over email on a daily, weekly, or monthly schedule (WIB).</p>
        <button type="button" className="primary" onClick={() => setEditing('new')}>
          <Plus size={16} aria-hidden="true" />New schedule
        </button>
      </div>

      {!smtpConfigured && (
        <div
          role="alert"
          style={{
            display: 'flex',
            alignItems: 'flex-start',
            gap: '12px',
            padding: '12px 16px',
            borderRadius: 'var(--radius-sm)',
            border: '1px solid var(--warn)',
            background: 'rgba(var(--warn-rgb), 0.1)',
            color: 'var(--text)',
            fontSize: '14px',
          }}
        >
          <Warning size={18} weight="fill" style={{ color: 'var(--warn)', flexShrink: 0, marginTop: '2px' }} aria-hidden="true" />
          <span>
            <strong>SMTP is not configured.</strong> Set <code>SMTP_HOST</code> and <code>SMTP_FROM</code> on the server before scheduled emails can be delivered.
          </span>
        </div>
      )}

      {error ? (
        <div role="alert" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px', padding: '12px 16px', borderRadius: 'var(--radius-sm)', border: '1px solid var(--down)', background: 'var(--panel)' }}>
          <span style={{ fontSize: '14px', color: 'var(--down)' }}>{error}</span>
          <button type="button" className="secondary" onClick={load}>Retry</button>
        </div>
      ) : null}

      {list.length === 0 ? (
        <div style={{ padding: '32px 24px', border: '1px solid var(--border)', borderRadius: 'var(--radius-md)', background: 'var(--panel)', textAlign: 'center' }}>
          <p style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)', marginBottom: '4px' }}>No scheduled reports yet</p>
          <p style={{ fontSize: '12px', color: 'var(--muted)', marginBottom: '16px' }}>Create a schedule to email fleet, executive, monitor, or HCP PDF reports automatically.</p>
          <button type="button" className="primary" onClick={() => setEditing('new')}>
            <Plus size={16} aria-hidden="true" />Create first schedule
          </button>
        </div>
      ) : (
        <ul className="schedule-list">
          {list.map(schedule => {
            const statusRaw = (schedule.last_status || '').toLowerCase();
            const isOk = statusRaw === 'ok' || statusRaw === 'sent' || statusRaw === 'success';
            const isErr = statusRaw === 'error' || statusRaw === 'failed';
            const targetLabel = schedule.target_id ? monitorNameMap.get(schedule.target_id) || schedule.target_id : null;
            return (
              <li key={schedule.id} className="schedule-card">
                <div style={{ flex: '1 1 300px', minWidth: 0 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
                    <strong style={{ fontSize: '14px', color: 'var(--text)', overflowWrap: 'anywhere' }}>{schedule.name}</strong>
                    <span className="contrast-badge">
                      {REPORT_TYPE_LABELS[schedule.report_type] ?? schedule.report_type} / {PERIOD_LABELS[schedule.period] ?? schedule.period}
                    </span>
                  </div>

                  <div className="schedule-meta">
                    <span>{formatFrequency(schedule)}</span>
                    <span>{plural(schedule.recipients?.length ?? 0, 'recipient')}</span>
                    {targetLabel ? <span>Target: {targetLabel}</span> : null}
                    {schedule.tenant_name ? <span>Tenant: {schedule.tenant_name}</span> : null}
                  </div>

                  <div className="schedule-meta" style={{ marginTop: '8px' }}>
                    {isOk ? (
                      <span className="schedule-status is-ok">
                        <CheckCircle size={14} weight="fill" aria-hidden="true" />
                        <span>Sent {schedule.last_run_at ? formatDateTime(schedule.last_run_at) : ''}</span>
                      </span>
                    ) : isErr ? (
                      <span className="schedule-status is-error" title={schedule.last_error || undefined}>
                        <XCircle size={14} weight="fill" aria-hidden="true" />
                        <span>Failed {schedule.last_run_at ? formatDateTime(schedule.last_run_at) : ''}{schedule.last_error ? `: ${schedule.last_error}` : ''}</span>
                      </span>
                    ) : (
                      <span className="schedule-status is-idle">
                        <Clock size={14} aria-hidden="true" />
                        <span>Never run</span>
                      </span>
                    )}
                  </div>
                </div>

                <div className="schedule-actions">
                  <label className="schedule-toggle">
                    <input
                      type="checkbox"
                      checked={schedule.enabled}
                      disabled={togglingId === schedule.id}
                      onChange={() => handleToggle(schedule)}
                      aria-label={`Enable ${schedule.name}`}
                    />
                    <span>{schedule.enabled ? 'Enabled' : 'Paused'}</span>
                  </label>
                  <button
                    type="button"
                    className="secondary"
                    disabled={sendingId === schedule.id}
                    onClick={() => handleSendNow(schedule)}
                    style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}
                  >
                    {sendingId === schedule.id ? (
                      <CircleNotch size={14} className="spin" aria-hidden="true" />
                    ) : (
                      <PaperPlaneTilt size={14} aria-hidden="true" />
                    )}
                    <span>{sendingId === schedule.id ? 'Sending...' : 'Send now'}</span>
                  </button>
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => setEditing(schedule)}
                    style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}
                  >
                    <PencilSimple size={14} aria-hidden="true" />
                    <span>Edit</span>
                  </button>
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => handleDelete(schedule)}
                    style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}
                  >
                    <Trash size={14} aria-hidden="true" />
                    <span>Delete</span>
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {createPortal(
        editing ? (
          <ScheduleEditor
            apiUrl={apiUrl}
            token={token}
            monitors={monitors}
            item={editing === 'new' ? undefined : editing}
            onClose={() => setEditing(null)}
            onSaved={handleSaved}
          />
        ) : null,
        document.body,
      )}
    </div>
  );
};

export default ReportSchedulesTab;
