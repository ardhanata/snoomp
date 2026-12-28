import ChangeLogTab from './ChangeLogTab';
import CredentialsTab from './CredentialsTab';
import ReportSchedulesTab from './ReportSchedulesTab';
import UsersTab from './UsersTab';
import DatabaseBackup from './DatabaseBackup';
import { confirmAction } from './ConfirmDialog';
import React, { useEffect, useMemo, useState, useRef } from 'react';
import {
  Shield, Palette, Bell, Gear, Tag, FileText,
  CheckCircle, Warning, WarningCircle, FloppyDisk, Info, PaperPlaneTilt, CircleNotch,
  Plus, PencilSimple, Database, DownloadSimple, UploadSimple, ArrowCircleUp, ArrowSquareOut,
  TerminalWindow, Copy, Check, ArrowsClockwise, User, Users, Key, ClockCounterClockwise
} from '@phosphor-icons/react';
import '../styles/preferences.css';
import { setUrlParams, useUrlParam } from '../utils/urlState';
import { copyToClipboard } from '../utils/clipboard';
import PreferencesTagsTab from './PreferencesTagsTab';
import { NotificationDialog, NotificationItem } from './NotificationDialog';
import {
  DEFAULT_SETTINGS, InstanceSettings, REDACTED,
  fetchSettings, saveSettings, testDiscord, parseDecimal,
  FAILED_CHECKS_HINT, MAX_FAILED_CHECKS, isFailedChecks,
} from '../lib/settings';
import {
  EMPTY_USER_THEME, THEME_PRESETS, contrastRatio, getPresetPanelColor, hexToRgb, isSafeLogoUrl,
  type ThemePresetId, type UserThemeOverride,
} from '../lib/theme';

export interface SlaConfig {
  normal: number;
  warning: number;
  critical: number;
}

interface PreferencesPageProps {
  /** The page stays mounted when it is not shown, so changes that are not saved survive a visit to another page. */
  isOpen: boolean;
  onToast: (text: string, tone?: 'success' | 'error') => void;
  apiUrl: string;
  token: string | null;
  onTokenChange: (token: string) => void;
  /** Writes are admin-only; other roles get a read-only view. */
  role: string | null;
  /** Bubbles the saved settings up so the dashboard can re-colour immediately. */
  onSaved: (settings: InstanceSettings) => void;
  /** Accent is a personal choice, not an instance one — applied immediately. */
  accent: string;
  onAccentChange: (color: string) => void;
  userTheme: UserThemeOverride;
  onUserThemeChange: (next: UserThemeOverride) => void;
  monitors?: any[];
  onOpenMonitor: (monitor: any) => void;
  allTags?: string[];
  onRenameTag?: (oldTag: string, newTag: string) => void;
  onDeleteTag?: (tagToDelete: string) => void;
  onAddTag?: (newTag: string) => void;
  isLight?: boolean;
}

type TabId = 'account' | 'sla' | 'appearance' | 'notifications' | 'defaults' | 'tags' | 'reports' | 'credentials' | 'users' | 'log' | 'backup' | 'updates';

const TABS: { id: TabId; label: string; icon: typeof Shield }[] = [
  { id: 'account', label: 'Account', icon: User },
  { id: 'sla', label: 'SLA', icon: Shield },
  { id: 'appearance', label: 'Appearance', icon: Palette },
  { id: 'notifications', label: 'Notifications', icon: Bell },
  { id: 'defaults', label: 'Defaults', icon: Gear },
  { id: 'tags', label: 'Tags', icon: Tag },
  { id: 'reports', label: 'Scheduled Reports', icon: FileText },
  { id: 'credentials', label: 'Credentials', icon: Key },
  { id: 'users', label: 'Users', icon: Users },
  { id: 'log', label: 'Change log', icon: ClockCounterClockwise },
  { id: 'backup', label: 'Backup & Restore', icon: Database },
  { id: 'updates', label: 'Updates', icon: ArrowCircleUp },
];

const ADMIN_ONLY = new Set<TabId>(['reports', 'credentials', 'users', 'log', 'backup']);

/** Percentages are entered as text so a half-typed "99." isn't clobbered. */
type SlaDraft = { normal: string; warning: string; critical: string };
type ThresholdDraft = Record<string, string>;

const pct = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });

function toDraft(n: number | null | undefined): string {
  return n === null || n === undefined ? '' : String(n);
}

const PreferencesPage: React.FC<PreferencesPageProps> = ({
  isOpen, onToast, apiUrl, token, onTokenChange, role, onSaved, accent, onAccentChange,
  userTheme, onUserThemeChange,
  onOpenMonitor, monitors = [], allTags = [], onRenameTag, onDeleteTag, onAddTag, isLight,
}) => {
  const wantedTab = useUrlParam('section', 'sla');
  const tabs = role === 'admin' ? TABS : TABS.filter(t => !ADMIN_ONLY.has(t.id));
  const activeTab: TabId = tabs.find(t => t.id === wantedTab)?.id ?? 'sla';
  const setActiveTab = (id: TabId) => setUrlParams({ section: id === 'sla' ? null : id });
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const canEdit = role === 'admin';

  // Drafts, so a partially typed value is never coerced mid-keystroke.
  const [sla, setSla] = useState<SlaDraft>({ normal: '', warning: '', critical: '' });
  const [thresholds, setThresholds] = useState<ThresholdDraft>({});
  const [discord, setDiscord] = useState(DEFAULT_SETTINGS.discord);
  const [defaults, setDefaults] = useState(DEFAULT_SETTINGS.defaults);
  const [appearance, setAppearance] = useState(DEFAULT_SETTINGS.appearance);
  const [logoError, setLogoError] = useState('');
  const logoInputRef = useRef<HTMLInputElement>(null);
  /** Failed checks in a row before an alert, as typed. The server stores one less, as `retries`. */
  const [failedChecks, setFailedChecks] = useState('1');
  /** The drafts as they were loaded or saved. */
  const [stored, setStored] = useState('');
  const [testing, setTesting] = useState(false);

  const [notificationsList, setNotificationsList] = useState<NotificationItem[]>([]);
  const [selectedNotification, setSelectedNotification] = useState<NotificationItem | null>(null);
  const [isNotifDialogOpen, setIsNotifDialogOpen] = useState(false);

  const [exporting, setExporting] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importMode, setImportMode] = useState<'merge' | 'replace'>('merge');
  const [importFile, setImportFile] = useState<File | null>(null);
  const [backupMsg, setBackupMsg] = useState<{ type: 'success' | 'error'; text: string } | null>(null);

  const [checkingUpdates, setCheckingUpdates] = useState(false);
  const [updateData, setUpdateData] = useState<any | null>(null);
  const [updateError, setUpdateError] = useState<string | null>(null);
  const [copiedDockerCmd, setCopiedDockerCmd] = useState(false);
  const [copiedInstallerCmd, setCopiedInstallerCmd] = useState(false);

  const [userProfile, setUserProfile] = useState<{ username: string; email: string | null; role: string } | null>(null);
  const [accountEmail, setAccountEmail] = useState('');
  const [accountPassword, setAccountPassword] = useState('');
  const [accountConfirmPassword, setAccountConfirmPassword] = useState('');
  const [currentPassword, setCurrentPassword] = useState('');
  const [savingAccount, setSavingAccount] = useState(false);
  const [accountError, setAccountError] = useState('');

  useEffect(() => {
    if (!isOpen || activeTab !== 'account') {
      setCurrentPassword('');
      setAccountPassword('');
      setAccountConfirmPassword('');
    }
  }, [isOpen, activeTab]);

  useEffect(() => {
    if (isOpen && token) {
      fetch(`${apiUrl}/api/auth/me`, {
        headers: { Authorization: `Bearer ${token}` },
      })
        .then(res => res.ok ? res.json() : null)
        .then(data => {
          if (data) {
            setUserProfile(data);
            setAccountEmail(data.email || '');
          }
        })
        .catch(() => {});
    }
  }, [isOpen, token, apiUrl]);

  const handleSaveAccount = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    setAccountError('');
    if (accountPassword && (accountPassword.length < 8 || !/[A-Za-z]/.test(accountPassword) || !/[0-9]/.test(accountPassword))) {
      setAccountError('Use 8 or more characters. Include a letter and a number.');
      return;
    }
    if (accountPassword && accountPassword !== accountConfirmPassword) {
      setAccountError('The two passwords are different.');
      return;
    }
    if (!currentPassword) {
      setAccountError('Enter your current password.');
      return;
    }
    setSavingAccount(true);
    try {
      const payload: { email: string; password?: string; current_password: string } = {
        email: accountEmail.trim(),
        current_password: currentPassword,
      };
      if (accountPassword) {
        payload.password = accountPassword;
      }
      const res = await fetch(`${apiUrl}/api/auth/me`, {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(payload),
      });
      if (res.ok) {
        const updated = await res.json();
        setUserProfile(updated);
        // A password change revokes the old token; carry on with the new one.
        if (updated.access_token) onTokenChange(updated.access_token);
        setAccountPassword('');
        setAccountConfirmPassword('');
        setCurrentPassword('');
        onToast('Account saved');
      } else {
        const err = await res.json().catch(() => ({}));
        setCurrentPassword('');
        setAccountError(typeof err.detail === 'string' ? err.detail : 'The account is not saved.');
      }
    } catch {
      setCurrentPassword('');
      setAccountError('Snoomp cannot connect to the server. Try again.');
    } finally {
      setSavingAccount(false);
    }
  };

  const fetchUpdatesTab = async (force: boolean = false) => {
    setCheckingUpdates(true);
    setUpdateError(null);
    try {
      const res = await fetch(`${apiUrl}/api/system/check-updates${force ? '?force=true' : ''}`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!res.ok) throw new Error(`Server returned HTTP ${res.status}`);
      const data = await res.json();
      setUpdateData(data);
      if (data.error) setUpdateError(data.error);
    } catch (e: any) {
      setUpdateError(e.message || 'The update check did not complete.');
    } finally {
      setCheckingUpdates(false);
    }
  };

  useEffect(() => {
    if (isOpen && activeTab === 'updates' && !updateData && !checkingUpdates) {
      fetchUpdatesTab(false);
    }
  }, [isOpen, activeTab]);

  const loadNotifications = async () => {
    try {
      const res = await fetch(`${apiUrl}/api/notifications`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (res.ok) {
        const data = await res.json();
        setNotificationsList(data);
      }
    } catch (e) {
      console.error('Failed fetching notification channels:', e);
    }
  };

  const handleExportBackup = async () => {
    try {
      setExporting(true);
      setBackupMsg(null);
      const res = await fetch(`${apiUrl}/api/backup/export`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || `The export did not complete (HTTP ${res.status}).`);
      }
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      const today = new Date().toISOString().slice(0, 10);
      const filename = `snoomp-backup-${today}.json`;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      window.URL.revokeObjectURL(url);
      document.body.removeChild(a);
      const sizeKb = (blob.size / 1024).toFixed(1);
      setBackupMsg({
        type: 'success',
        text: `Saved: ${filename} (${sizeKb} KB).`,
      });
    } catch (e: any) {
      setBackupMsg({ type: 'error', text: e.message || 'The export did not complete.' });
    } finally {
      setExporting(false);
    }
  };

  const handleImportBackup = async () => {
    if (!importFile) {
      setBackupMsg({ type: 'error', text: 'Select a backup file.' });
      return;
    }
    if (importMode === 'replace') {
      const confirmed = await confirmAction({
        title: 'Replace everything with this backup?',
        body: 'Snoomp deletes all monitors, channels, status pages and HCP endpoints before the import.',
        action: 'Delete and import',
      });
      if (!confirmed) return;
    }
    try {
      setImporting(true);
      setBackupMsg(null);
      const formData = new FormData();
      formData.append('file', importFile);
      const res = await fetch(`${apiUrl}/api/backup/import?mode=${importMode}`, {
        method: 'POST',
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        body: formData,
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || `The import did not complete (HTTP ${res.status}).`);
      }
      const targetCount = data.stats?.targets ?? data.imported?.targets ?? 0;
      const channelCount = data.stats?.notification_channels ?? data.imported?.notifications ?? 0;
      const pageCount = data.stats?.status_pages ?? data.imported?.status_pages ?? 0;
      const hcpCount = data.stats?.hcp_endpoints ?? 0;
      const incomplete: string[] = data.incomplete ?? [];
      setBackupMsg({
        type: 'success',
        text: `Imported: ${targetCount} monitors, ${channelCount} channels, ${pageCount} status pages, ${hcpCount} HCP endpoints.${incomplete.length ? ` These are off until you enter their credentials: ${incomplete.join(', ')}.` : ''}`,
      });
      loadNotifications();
      fetchSettings(apiUrl, token).then(s => hydrate(s)).catch(() => {});
      setTimeout(() => {
        window.location.reload();
      }, 1500);
    } catch (e: any) {
      setBackupMsg({ type: 'error', text: e.message || 'The import did not complete.' });
    } finally {
      setImporting(false);
    }
  };

  const hydrate = (s: InstanceSettings) => {
    const mergedAppearance = { ...DEFAULT_SETTINGS.appearance, ...(s.appearance || {}) };
    const draft = {
      sla: { normal: toDraft(s.sla.normal), warning: toDraft(s.sla.warning), critical: toDraft(s.sla.critical) },
      thresholds: Object.fromEntries(Object.entries(s.thresholds).map(([k, v]) => [k, toDraft(v)])),
      discord: s.discord, defaults: s.defaults, appearance: mergedAppearance, failedChecks: String(s.defaults.retries + 1),
    };
    setSla(draft.sla);
    setThresholds(draft.thresholds);
    setDiscord(draft.discord);
    setDefaults(draft.defaults);
    setAppearance(draft.appearance);
    setFailedChecks(draft.failedChecks);
    setStored(JSON.stringify(draft));
  };
  const changed = stored !== '' && stored !== JSON.stringify({ sla, thresholds, discord, defaults, appearance, failedChecks });
  const hydrateStored = () => {
    const draft = JSON.parse(stored);
    setSla(draft.sla);
    setThresholds(draft.thresholds);
    setDiscord(draft.discord);
    setDefaults(draft.defaults);
    setAppearance(draft.appearance);
    setFailedChecks(draft.failedChecks);
  };
  const changedRef = useRef(false);
  changedRef.current = changed;

  // An error is about what was typed before.
  useEffect(() => { setError(''); }, [sla, thresholds, discord, defaults, appearance, failedChecks]);

  useEffect(() => {
    if (!changed) return;
    const ask = (event: BeforeUnloadEvent) => { event.preventDefault(); };
    window.addEventListener('beforeunload', ask);
    return () => window.removeEventListener('beforeunload', ask);
  }, [changed]);

  // Load on open — settings are instance-wide, so another admin may have
  // changed them since this tab was last opened.
  useEffect(() => {
    if (!isOpen) return;
    loadNotifications();
    if (changedRef.current) return;
    let cancelled = false;
    setError('');
    setLoading(true);
    fetchSettings(apiUrl, token)
      .then(s => { if (!cancelled) hydrate(s); })
      .catch(e => { if (!cancelled) setError(e.message || 'The settings did not load.'); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [isOpen, apiUrl, token]);

  // Runs on every keystroke rather than on submit. The old modal validated only
  // on save, which is how warning=90 / critical=95 got stored and then rendered
  // as the self-contradicting summary "Critical: < 90% (Breach: < 95%)".
  const slaNums = useMemo(() => ({
    normal: parseDecimal(sla.normal),
    warning: parseDecimal(sla.warning),
    critical: parseDecimal(sla.critical),
  }), [sla]);

  const slaError = useMemo(() => {
    const { normal, warning, critical } = slaNums;
    if (normal === null || warning === null || critical === null) return 'Enter all three targets.';
    for (const [label, v] of [['Normal', normal], ['Warning', warning], ['Critical', critical]] as const) {
      if (v < 0 || v > 100) return `${label} must be between 0 and 100.`;
    }
    if (!(normal > warning)) return `Normal (${pct.format(normal)}%) must be above Warning (${pct.format(warning)}%).`;
    if (!(warning > critical)) return `Warning (${pct.format(warning)}%) must be above Critical (${pct.format(critical)}%).`;
    return '';
  }, [slaNums]);

  const thresholdError = useMemo(() => {
    const pairs: [string, string, string][] = [
      ['cpu_warn', 'cpu_crit', 'CPU'],
      ['mem_warn', 'mem_crit', 'Memory'],
      ['disk_warn', 'disk_crit', 'Disk'],
      ['latency_warn', 'latency_crit', 'Latency'],
    ];
    for (const [wk, ck, label] of pairs) {
      const w = parseDecimal(thresholds[wk] ?? '');
      const c = parseDecimal(thresholds[ck] ?? '');
      if (w !== null && c !== null && c < w) {
        return `${label} critical (${c}) must be at or above its warning (${w}).`;
      }
    }
    return '';
  }, [thresholds]);

  const failedChecksError = isFailedChecks(failedChecks) ? '' : FAILED_CHECKS_HINT;

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canEdit) return;
    if (slaError) { setActiveTab('sla'); setError(slaError); return; }
    if (thresholdError || failedChecksError) { setActiveTab('defaults'); setError(failedChecksError || thresholdError); return; }

    setSaving(true);
    setError('');
    try {
      const numeric = (v: string) => parseDecimal(v);
      const saved = await saveSettings(apiUrl, token, {
        sla: {
          normal: slaNums.normal as number,
          warning: slaNums.warning as number,
          critical: slaNums.critical as number,
        },
        thresholds: Object.fromEntries(
          Object.entries(thresholds).map(([k, v]) => [k, numeric(v)]),
        ) as any,
        discord,
        defaults: { ...defaults, retries: Number(failedChecks) - 1 },
        appearance,
      });
      hydrate(saved);
      onSaved(saved);
      onToast('Settings saved');
    } catch (err: any) {
      setError(err.message || 'The settings are not saved.');
    } finally {
      setSaving(false);
    }
  };

  const handleTestDiscord = async () => {
    setTesting(true);
    setError('');
    try {
      const res = await testDiscord(apiUrl, token);
      onToast(res.detail || 'Test alert sent');
    } catch (err: any) {
      onToast(err.message || 'The test alert is not sent.', 'error');
    } finally {
      setTesting(false);
    }
  };

  const field: React.CSSProperties = {
    width: '100%', padding: '8px 12px', background: 'var(--bg-secondary)',
    border: '1px solid var(--border)', borderRadius: 'var(--radius-sm)',
    color: 'var(--text-primary)', fontSize: '14px',
  };
  const card: React.CSSProperties = {
    background: 'var(--bg-void)', padding: 'var(--space-4)',
    borderRadius: 'var(--radius-md)', border: '1px solid var(--border)',
  };
  const legend: React.CSSProperties = {
    fontSize: '14px', fontWeight: 700, display: 'flex',
    alignItems: 'center', gap: '8px', marginBottom: 'var(--space-2)',
  };

  const numberField = (
    id: string, label: string, value: string, onChange: (v: string) => void,
    opts: { suffix?: string; placeholder?: string; hint?: string } = {},
  ) => (
    <div>
      <label htmlFor={id} style={{ fontSize: '12px', color: 'var(--text-secondary)', display: 'block', marginBottom: '4px' }}>
        {label}{opts.suffix ? ` (${opts.suffix})` : ''}
      </label>
      <input
        id={id}
        type="text"
        inputMode="decimal"
        autoComplete="off"
        spellCheck={false}
        disabled={!canEdit}
        value={value}
        placeholder={opts.placeholder}
        onChange={e => onChange(e.target.value)}
        style={{ ...field, fontFamily: 'var(--font-mono)' }}
      />
      {opts.hint && (
        <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>{opts.hint}</div>
      )}
    </div>
  );

  if (!isOpen) return null;
  const savable = ['sla', 'appearance', 'notifications', 'defaults'].includes(activeTab);

  return (
    <>
      <div className="prefs">
        <header className="prefs-head">
          <h1>Preferences</h1>
          <p>{canEdit ? 'These settings apply to all users, except for your account.' : 'Only an administrator can change these settings.'}</p>
        </header>

        <div className="prefs-layout">
          <div role="tablist" aria-label="Preference sections" aria-orientation="vertical" className="prefs-tabs">
            {tabs.map(tab => {
              const Icon = tab.icon;
              return (
                <button key={tab.id} type="button" role="tab" id={`pref-tab-${tab.id}`} className={`prefs-tab ${activeTab === tab.id ? 'is-active' : ''}`}
                  aria-selected={activeTab === tab.id} aria-controls={`pref-panel-${tab.id}`} onClick={() => setActiveTab(tab.id)}>
                  <Icon size={20} aria-hidden="true" />{tab.label}
                </button>
              );
            })}
          </div>

          <form onSubmit={handleSave} noValidate>

            {/* ── ACCOUNT ── */}
            {activeTab === 'account' && (
              <div id="pref-panel-account" role="tabpanel" aria-labelledby="pref-tab-account"
                style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)', marginBottom: 'var(--space-4)' }}>

                {accountError && (
                  <div
                    role="alert"
                    style={{
                      ...card,
                      borderColor: 'var(--color-down)',
                      color: 'var(--color-down)',
                      fontSize: '12px',
                      display: 'flex',
                      gap: '8px',
                      alignItems: 'center',
                    }}
                  >
                    <WarningCircle size={16} aria-hidden="true" />
                    <span>{accountError}</span>
                  </div>
                )}

                <div style={card}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 'var(--space-3)' }}>
                    <div>
                      <div style={{ fontWeight: 600, fontSize: '14px', color: 'var(--text-primary)' }}>
                        User Information
                      </div>
                      <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                        Username and role.
                      </div>
                    </div>
                    <span
                      style={{
                        padding: '4px 8px',
                        borderRadius: 'var(--radius-sm)',
                        fontSize: '12px',
                        fontWeight: 700,
                        textTransform: 'uppercase',
                        background: 'var(--surface-raised)',
                        color: 'var(--accent-text)',
                        border: '1px solid var(--border)',
                      }}
                    >
                      {userProfile?.role || role || 'Viewer'}
                    </span>
                  </div>
                  <div style={{ fontSize: '14px', color: 'var(--text-secondary)' }}>
                    Username: <strong style={{ color: 'var(--text-primary)' }}>{userProfile?.username || '-'}</strong>
                  </div>
                </div>

                <div style={card}>
                  <div style={{ fontWeight: 600, fontSize: '14px', color: 'var(--text-primary)', marginBottom: '4px' }}>
                    Password Recovery Email
                  </div>
                  <p style={{ fontSize: '12px', color: 'var(--text-muted)', margin: '0 0 var(--space-3) 0' }}>
                    Snoomp sends password reset links to this address.
                  </p>

                  <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)' }}>
                    <div>
                      <label htmlFor="account-email" style={{ display: 'block', fontSize: '12px', fontWeight: 600, marginBottom: '8px', color: 'var(--text-secondary)' }}>
                        Email Address
                      </label>
                      <input
                        id="account-email"
                        type="email"
                        placeholder="Example: admin@example.com"
                        value={accountEmail}
                        onChange={e => setAccountEmail(e.target.value)}
                        style={{
                          width: '100%',
                          padding: '8px 12px',
                          borderRadius: 'var(--radius-sm)',
                          border: '1px solid var(--border)',
                          background: 'var(--bg-secondary)',
                          color: 'var(--text-primary)',
                          fontSize: '14px',
                        }}
                      />
                    </div>

                    <div style={{ borderTop: '1px solid var(--border)', paddingTop: 'var(--space-3)', marginTop: 'var(--space-1)' }}>
                      <div style={{ fontWeight: 600, fontSize: '14px', color: 'var(--text-primary)', marginBottom: '4px' }}>
                        Change Password (Optional)
                      </div>
                      <p style={{ fontSize: '12px', color: 'var(--text-muted)', margin: '0 0 var(--space-3) 0' }}>
                        Keep these fields empty to keep your password.
                      </p>

                      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 'var(--space-3)' }}>
                        <div>
                          <label htmlFor="account-password" style={{ display: 'block', fontSize: '12px', fontWeight: 600, marginBottom: '8px', color: 'var(--text-secondary)' }}>
                            New Password
                          </label>
                          <input
                            id="account-password"
                            type="password"
                            minLength={8}
                            placeholder="Minimum 8 characters"
                            value={accountPassword}
                            onChange={e => setAccountPassword(e.target.value)}
                            style={{
                              width: '100%',
                              padding: '8px 12px',
                              borderRadius: 'var(--radius-sm)',
                              border: '1px solid var(--border)',
                              background: 'var(--bg-secondary)',
                              color: 'var(--text-primary)',
                              fontSize: '14px',
                            }}
                          />
                        </div>
                        <div>
                          <label htmlFor="account-confirm-password" style={{ display: 'block', fontSize: '12px', fontWeight: 600, marginBottom: '8px', color: 'var(--text-secondary)' }}>
                            Confirm New Password
                          </label>
                          <input
                            id="account-confirm-password"
                            type="password"
                            minLength={8}
                            placeholder="Repeat password"
                            value={accountConfirmPassword}
                            onChange={e => setAccountConfirmPassword(e.target.value)}
                            style={{
                              width: '100%',
                              padding: '8px 12px',
                              borderRadius: 'var(--radius-sm)',
                              border: '1px solid var(--border)',
                              background: 'var(--bg-secondary)',
                              color: 'var(--text-primary)',
                              fontSize: '14px',
                            }}
                          />
                        </div>
                      </div>
                    </div>

                    <div className="account-current">
                      <label htmlFor="account-current">Current password</label>
                      <input id="account-current" type="password" autoComplete="current-password" value={currentPassword} onChange={e => setCurrentPassword(e.target.value)} />
                    </div>

                    <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 'var(--space-2)' }}>
                      <button
                        type="button"
                        onClick={handleSaveAccount}
                        disabled={savingAccount}
                        style={{
                          padding: '8px 20px',
                          borderRadius: 'var(--radius-sm)',
                          background: 'var(--accent)',
                          border: 'none',
                          color: '#fff',
                          fontWeight: 600,
                          fontSize: '14px',
                          cursor: savingAccount ? 'wait' : 'pointer',
                          display: 'flex',
                          alignItems: 'center',
                          gap: '8px',
                          minHeight: '44px',
                        }}
                      >
                        {savingAccount ? (
                          <>
                            <CircleNotch size={16} className="spin" />
                            <span>Saving...</span>
                          </>
                        ) : (
                          <>
                            <FloppyDisk size={16} />
                            <span>Save Account</span>
                          </>
                        )}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* ── SLA ── */}
            {activeTab === 'sla' && (
              <div id="pref-panel-sla" role="tabpanel" aria-labelledby="pref-tab-sla"
                style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)', marginBottom: 'var(--space-4)' }}>

                <div style={{ ...card, background: 'var(--accent-dim)', borderColor: 'var(--accent-glow)' }}>
                  <div style={{ fontSize: '14px', fontWeight: 700, color: 'var(--accent-text)', display: 'flex', gap: '8px', alignItems: 'center', marginBottom: '8px' }}>
                    <Info size={16} aria-hidden="true" /> Global availability targets
                  </div>
                  <p style={{ fontSize: '12px', color: 'var(--text-secondary)', margin: 0 }}>
                    Normal must be more than Warning. Warning must be more than Critical.
                  </p>
                </div>

                <fieldset style={{ ...card, border: `1px solid ${slaError ? 'var(--color-down)' : 'var(--border)'}` }}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    Availability thresholds (%)
                  </legend>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 'var(--space-3)' }}>
                    {numberField('pref-sla-normal', 'Normal target', sla.normal,
                      v => setSla(s => ({ ...s, normal: v })), { placeholder: '99.9', hint: 'Meeting the SLA' })}
                    {numberField('pref-sla-warning', 'Warning threshold', sla.warning,
                      v => setSla(s => ({ ...s, warning: v })), { placeholder: '99.0', hint: 'Degraded' })}
                    {numberField('pref-sla-critical', 'Critical threshold', sla.critical,
                      v => setSla(s => ({ ...s, critical: v })), { placeholder: '95.0', hint: 'Breached' })}
                  </div>

                  {slaError ? (
                    <div style={{ marginTop: 'var(--space-3)', fontSize: '12px', color: 'var(--color-down)', display: 'flex', gap: '8px', alignItems: 'center' }}>
                      <WarningCircle size={16} aria-hidden="true" /> {slaError}
                    </div>
                  ) : (
                    /* Derived from the same parsed numbers as the validator, so
                       it can never contradict the fields above it. */
                    <div style={{ marginTop: 'var(--space-3)', paddingTop: 'var(--space-3)', borderTop: '1px solid var(--border)', fontSize: '12px', display: 'flex', flexWrap: 'wrap', gap: 'var(--space-3)', fontFamily: 'var(--font-mono)' }}>
                      <span style={{ color: 'var(--color-up)' }}>
                        <CheckCircle size={12} aria-hidden="true" style={{ verticalAlign: -1 }} /> Normal ≥ {pct.format(slaNums.normal!)}%
                      </span>
                      <span style={{ color: 'var(--color-warning)' }}>
                        <Warning size={12} aria-hidden="true" style={{ verticalAlign: -1 }} /> Warning {pct.format(slaNums.critical!)}-{pct.format(slaNums.normal!)}%
                      </span>
                      <span style={{ color: 'var(--color-down)' }}>
                        <WarningCircle size={12} aria-hidden="true" style={{ verticalAlign: -1 }} /> Critical &lt; {pct.format(slaNums.critical!)}%
                      </span>
                    </div>
                  )}
                </fieldset>
              </div>
            )}

            {/* ── Appearance ── */}
            {activeTab === 'appearance' && (() => {
              const currentPreset = appearance.theme_preset || 'default';
              const effectivePreset = userTheme.preset || currentPreset;
              const panelBg = (userTheme.panel && hexToRgb(userTheme.panel))
                ? userTheme.panel
                : getPresetPanelColor(effectivePreset, isLight ? 'light' : 'dark');
              const safePreviewLogo = isSafeLogoUrl(appearance.brand_logo);
              const isDataLogo = (appearance.brand_logo || '').toLowerCase().startsWith('data:');
              const hasUserThemeOverride = Boolean(
                userTheme.preset || userTheme.bg || userTheme.panel || userTheme.accent || userTheme.up || userTheme.down || userTheme.warn,
              );
              const userColorRows: { key: keyof Omit<UserThemeOverride, 'preset'>; label: string; fallback: string; checkContrast: boolean }[] = [
                { key: 'bg', label: 'Background', fallback: isLight ? '#f4f6fa' : '#08101d', checkContrast: false },
                { key: 'panel', label: 'Panel surface', fallback: isLight ? '#ffffff' : '#101a2b', checkContrast: false },
                { key: 'accent', label: 'Accent color', fallback: isLight ? '#2563eb' : '#0369a1', checkContrast: true },
                { key: 'up', label: 'Operational (Up)', fallback: isLight ? '#0f7a35' : '#4ac26b', checkContrast: true },
                { key: 'down', label: 'Down / Critical', fallback: isLight ? '#c4261d' : '#ff6b63', checkContrast: true },
                { key: 'warn', label: 'Warning / Degraded', fallback: isLight ? '#8a5700' : '#e0a93a', checkContrast: true },
              ];

              const handleLogoUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
                setLogoError('');
                const file = e.target.files?.[0];
                if (!file) return;
                if (file.type === 'image/svg+xml' || file.name.toLowerCase().endsWith('.svg')) {
                  setLogoError('SVG files are not allowed. Upload a PNG or WebP image.');
                  if (logoInputRef.current) logoInputRef.current.value = '';
                  return;
                }
                if (file.type !== 'image/png' && file.type !== 'image/webp') {
                  setLogoError('Only PNG and WebP images are supported.');
                  if (logoInputRef.current) logoInputRef.current.value = '';
                  return;
                }
                if (file.size > 65536) {
                  setLogoError('Logo image must be 64 KB or smaller.');
                  if (logoInputRef.current) logoInputRef.current.value = '';
                  return;
                }
                const reader = new FileReader();
                reader.onload = () => {
                  const result = typeof reader.result === 'string' ? reader.result : '';
                  if (!isSafeLogoUrl(result)) {
                    setLogoError('Could not validate the uploaded image.');
                    return;
                  }
                  setAppearance(a => ({ ...a, brand_logo: result }));
                };
                reader.onerror = () => setLogoError('Could not read the selected image.');
                reader.readAsDataURL(file);
                if (logoInputRef.current) logoInputRef.current.value = '';
              };

              const semanticRows: { key: 'accent_color' | 'up_color' | 'down_color' | 'warn_color'; label: string; fallback: string }[] = [
                { key: 'accent_color', label: 'Accent color', fallback: isLight ? '#2563eb' : '#60a5fa' },
                { key: 'up_color', label: 'Operational (Up)', fallback: isLight ? '#0f7a35' : '#4ac26b' },
                { key: 'down_color', label: 'Down / Critical', fallback: isLight ? '#c4261d' : '#ff6b63' },
                { key: 'warn_color', label: 'Warning / Degraded', fallback: isLight ? '#8a5700' : '#e0a93a' },
              ];

              return (
              <div id="pref-panel-appearance" role="tabpanel" aria-labelledby="pref-tab-appearance"
                style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)', marginBottom: 'var(--space-4)' }}>

                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    Your theme (this browser)
                  </legend>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px', marginBottom: 'var(--space-3)' }}>
                    <p style={{ fontSize: '12px', color: 'var(--text-secondary)', margin: 0 }}>
                      Customize your own preset and colors immediately. Saved in this browser only, available to all roles.
                    </p>
                    <button
                      type="button"
                      className="secondary"
                      disabled={!hasUserThemeOverride}
                      onClick={() => onUserThemeChange({ ...EMPTY_USER_THEME })}
                    >
                      Reset personal theme
                    </button>
                  </div>

                  <div className="preset-grid" role="radiogroup" aria-label="Personal theme preset" style={{ marginBottom: 'var(--space-4)' }}>
                    <button
                      type="button"
                      role="radio"
                      aria-checked={userTheme.preset === ''}
                      className={`preset-card ${userTheme.preset === '' ? 'is-selected' : ''}`}
                      onClick={() => onUserThemeChange({ ...userTheme, preset: '' })}
                    >
                      <div style={{ display: 'flex', width: '100%', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}>
                        <strong style={{ fontSize: '14px', color: 'var(--text)' }}>Instance default</strong>
                        {userTheme.preset === '' ? <CheckCircle size={16} weight="fill" style={{ color: 'var(--accent-text)', flexShrink: 0 }} aria-hidden="true" /> : null}
                      </div>
                      <span style={{ fontSize: '12px', color: 'var(--muted)', lineHeight: 1.4 }}>
                        Follow the admin default ({THEME_PRESETS.find(p => p.id === currentPreset)?.label ?? 'Default'}).
                      </span>
                    </button>
                    {THEME_PRESETS.map(preset => {
                      const selected = userTheme.preset === preset.id;
                      return (
                        <button
                          key={`user-${preset.id}`}
                          type="button"
                          role="radio"
                          aria-checked={selected}
                          className={`preset-card ${selected ? 'is-selected' : ''}`}
                          onClick={() => onUserThemeChange({ ...userTheme, preset: preset.id as ThemePresetId })}
                        >
                          <div style={{ display: 'flex', width: '100%', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}>
                            <strong style={{ fontSize: '14px', color: 'var(--text)' }}>{preset.label}</strong>
                            {selected ? <CheckCircle size={16} weight="fill" style={{ color: 'var(--accent-text)', flexShrink: 0 }} aria-hidden="true" /> : null}
                          </div>
                          <div className="preset-swatches" aria-hidden="true">
                            <span className="preset-swatch" style={{ background: preset.swatches.surface }} />
                            <span className="preset-swatch" style={{ background: preset.swatches.accent }} />
                            <span className="preset-swatch" style={{ background: preset.swatches.up }} />
                          </div>
                          <span style={{ fontSize: '12px', color: 'var(--muted)', lineHeight: 1.4 }}>{preset.description}</span>
                        </button>
                      );
                    })}
                  </div>

                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', marginBottom: 'var(--space-3)' }}>
                    <span style={{ fontSize: '12px', color: 'var(--muted)', marginRight: '4px' }}>Quick accents:</span>
                    {['#2563eb', '#0369a1', '#4f46e5', '#047857', '#7c3aed', '#be185d', '#b45309'].map(c => (
                      <button
                        key={c}
                        type="button"
                        aria-label={`Use personal accent color ${c}`}
                        aria-pressed={(userTheme.accent || accent).toLowerCase() === c}
                        onClick={() => {
                          onAccentChange(c);
                          onUserThemeChange({ ...userTheme, accent: c });
                        }}
                        style={{
                          width: '28px', height: '28px', borderRadius: '50%', background: c,
                          cursor: 'pointer', flexShrink: 0,
                          border: (userTheme.accent || accent).toLowerCase() === c
                            ? '2px solid var(--text-primary)'
                            : '2px solid transparent',
                          outlineOffset: '2px',
                        }}
                      />
                    ))}
                  </div>

                  <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)' }}>
                    {userColorRows.map(({ key, label, fallback, checkContrast }) => {
                      const raw = userTheme[key] || '';
                      const isValid = Boolean(hexToRgb(raw));
                      const ratio = (checkContrast && isValid) ? contrastRatio(raw, panelBg) : null;
                      const passesAa = ratio !== null && ratio >= 4.5;
                      return (
                        <div key={`user-color-${key}`} style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-3)', flexWrap: 'wrap' }}>
                          <input
                            id={`pref-user-${key}`}
                            type="color"
                            value={isValid ? raw : fallback}
                            onChange={e => onUserThemeChange({ ...userTheme, [key]: e.target.value.toLowerCase() })}
                            style={{ width: '44px', height: '32px', padding: '4px', borderRadius: 'var(--radius-sm)', border: '1px solid var(--border)', background: 'var(--bg-secondary)', cursor: 'pointer', flexShrink: 0 }}
                          />
                          <label htmlFor={`pref-user-${key}`} style={{ fontSize: '14px', color: 'var(--text-primary)', flex: '1 1 160px' }}>
                            {label}
                          </label>
                          <input
                            aria-label={`Personal ${label} hex value`}
                            type="text"
                            placeholder="Preset default"
                            value={raw}
                            spellCheck={false}
                            onChange={e => onUserThemeChange({ ...userTheme, [key]: e.target.value })}
                            style={{ ...field, width: '132px', fontFamily: 'var(--font-mono)', textTransform: 'lowercase' }}
                          />
                          {checkContrast ? (
                            <span className={`contrast-badge ${ratio === null ? '' : passesAa ? 'is-pass' : 'is-low'}`}>
                              {ratio === null ? (
                                <span>Default</span>
                              ) : passesAa ? (
                                <>
                                  <CheckCircle size={12} weight="fill" aria-hidden="true" />
                                  <span>{ratio.toFixed(1)}:1 AA</span>
                                </>
                              ) : (
                                <>
                                  <Warning size={12} weight="fill" aria-hidden="true" />
                                  <span>{ratio.toFixed(1)}:1 Low contrast</span>
                                </>
                              )}
                            </span>
                          ) : (
                            <span className="contrast-badge">{isValid ? 'Custom' : 'Default'}</span>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </fieldset>

                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    Instance default theme
                  </legend>
                  <p style={{ fontSize: '12px', color: 'var(--text-secondary)', marginTop: 0, marginBottom: 'var(--space-3)' }}>
                    Admin default for all users who have not set a personal theme above.
                  </p>
                  <div className="preset-grid" role="radiogroup" aria-label="Theme preset">
                    {THEME_PRESETS.map(preset => {
                      const selected = currentPreset === preset.id;
                      return (
                        <button
                          key={preset.id}
                          type="button"
                          role="radio"
                          aria-checked={selected}
                          disabled={!canEdit}
                          className={`preset-card ${selected ? 'is-selected' : ''}`}
                          onClick={() => setAppearance(a => ({ ...a, theme_preset: preset.id }))}
                        >
                          <div style={{ display: 'flex', width: '100%', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}>
                            <strong style={{ fontSize: '14px', color: 'var(--text)' }}>{preset.label}</strong>
                            {selected ? <CheckCircle size={16} weight="fill" style={{ color: 'var(--accent-text)', flexShrink: 0 }} aria-hidden="true" /> : null}
                          </div>
                          <div className="preset-swatches" aria-hidden="true">
                            <span className="preset-swatch" style={{ background: preset.swatches.surface }} />
                            <span className="preset-swatch" style={{ background: preset.swatches.accent }} />
                            <span className="preset-swatch" style={{ background: preset.swatches.up }} />
                          </div>
                          <span style={{ fontSize: '12px', color: 'var(--muted)', lineHeight: 1.4 }}>{preset.description}</span>
                        </button>
                      );
                    })}
                  </div>
                </fieldset>

                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    Brand identity
                  </legend>
                  <p style={{ fontSize: '12px', color: 'var(--text-secondary)', marginTop: 0, marginBottom: 'var(--space-3)' }}>
                    Customize the application name and logo shown in the navigation bar and public status pages.
                  </p>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)' }}>
                    <div>
                      <label htmlFor="pref-brand-name" style={{ fontSize: '12px', color: 'var(--text-secondary)', display: 'block', marginBottom: '4px' }}>
                        Brand name
                      </label>
                      <input
                        id="pref-brand-name"
                        type="text"
                        maxLength={40}
                        disabled={!canEdit}
                        value={appearance.brand_name ?? 'Snoomp'}
                        placeholder="Snoomp"
                        onChange={e => setAppearance(a => ({ ...a, brand_name: e.target.value }))}
                        style={{ ...field, maxWidth: '320px' }}
                      />
                    </div>

                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 'var(--space-3)', alignItems: 'end' }}>
                      <div>
                        <label htmlFor="pref-brand-logo-url" style={{ fontSize: '12px', color: 'var(--text-secondary)', display: 'block', marginBottom: '4px' }}>
                          Logo URL (optional)
                        </label>
                        <input
                          id="pref-brand-logo-url"
                          type="text"
                          disabled={!canEdit}
                          spellCheck={false}
                          placeholder="https://example.com/logo.png or /logo.png"
                          value={isDataLogo ? '' : (appearance.brand_logo || '')}
                          onChange={e => {
                            const val = e.target.value;
                            setLogoError('');
                            if (val.trim() && !isSafeLogoUrl(val)) {
                              setLogoError('Use an https://, http://, or single-leading "/" PNG/WebP URL (SVG is not allowed).');
                            }
                            setAppearance(a => ({ ...a, brand_logo: val }));
                          }}
                          style={field}
                        />
                      </div>
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center' }}>
                        <input
                          ref={logoInputRef}
                          id="pref-brand-logo-file"
                          type="file"
                          accept="image/png,image/webp"
                          disabled={!canEdit}
                          onChange={handleLogoUpload}
                          style={{ display: 'none' }}
                        />
                        <button
                          type="button"
                          className="secondary"
                          disabled={!canEdit}
                          onClick={() => logoInputRef.current?.click()}
                        >
                          Upload PNG / WebP
                        </button>
                        {appearance.brand_logo ? (
                          <button
                            type="button"
                            className="secondary"
                            disabled={!canEdit}
                            onClick={() => {
                              setLogoError('');
                              setAppearance(a => ({ ...a, brand_logo: '' }));
                            }}
                          >
                            Remove logo
                          </button>
                        ) : null}
                      </div>
                    </div>

                    <p style={{ fontSize: '12px', color: 'var(--muted)', margin: 0 }}>
                      Accepted formats: PNG or WebP up to 64 KB. SVG files are blocked for security.
                    </p>

                    {logoError ? (
                      <p role="alert" style={{ fontSize: '12px', color: 'var(--down)', margin: 0, display: 'flex', alignItems: 'center', gap: '6px' }}>
                        <WarningCircle size={14} aria-hidden="true" />
                        <span>{logoError}</span>
                      </p>
                    ) : null}

                    {safePreviewLogo ? (
                      <div style={{ display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap' }}>
                        <div className="brand-logo-preview">
                          <img src={safePreviewLogo} alt="Brand logo preview" />
                        </div>
                        <span style={{ fontSize: '12px', color: 'var(--muted)' }}>
                          {isDataLogo ? 'Uploaded image ready to save.' : 'External logo preview.'}
                        </span>
                      </div>
                    ) : null}
                  </div>
                </fieldset>

                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    Semantic colors
                  </legend>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px', marginBottom: 'var(--space-3)' }}>
                    <p style={{ fontSize: '12px', color: 'var(--text-secondary)', margin: 0 }}>
                      Optional instance-wide overrides. Contrast is measured against the active preset panel ({panelBg}).
                    </p>
                    <button
                      type="button"
                      className="secondary"
                      disabled={!canEdit}
                      onClick={() => setAppearance(a => ({ ...a, accent_color: '', up_color: '', down_color: '', warn_color: '' }))}
                    >
                      Reset colors
                    </button>
                  </div>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)' }}>
                    {semanticRows.map(({ key, label, fallback }) => {
                      const raw = appearance[key] || '';
                      const isValid = Boolean(hexToRgb(raw));
                      const ratio = isValid ? contrastRatio(raw, panelBg) : null;
                      const passesAa = ratio !== null && ratio >= 4.5;
                      return (
                        <div key={key} style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-3)', flexWrap: 'wrap' }}>
                          <input
                            id={`pref-${key}`}
                            type="color"
                            disabled={!canEdit}
                            value={isValid ? raw : fallback}
                            onChange={e => setAppearance(a => ({ ...a, [key]: e.target.value }))}
                            style={{ width: '44px', height: '32px', padding: '4px', borderRadius: 'var(--radius-sm)', border: '1px solid var(--border)', background: 'var(--bg-secondary)', cursor: canEdit ? 'pointer' : 'not-allowed', flexShrink: 0 }}
                          />
                          <label htmlFor={`pref-${key}`} style={{ fontSize: '14px', color: 'var(--text-primary)', flex: '1 1 160px' }}>
                            {label}
                          </label>
                          <input
                            aria-label={`${label} hex value`}
                            type="text"
                            disabled={!canEdit}
                            placeholder="Preset default"
                            value={raw}
                            spellCheck={false}
                            onChange={e => setAppearance(a => ({ ...a, [key]: e.target.value }))}
                            style={{ ...field, width: '132px', fontFamily: 'var(--font-mono)', textTransform: 'lowercase' }}
                          />
                          <span className={`contrast-badge ${ratio === null ? '' : passesAa ? 'is-pass' : 'is-low'}`}>
                            {ratio === null ? (
                              <span>Default</span>
                            ) : passesAa ? (
                              <>
                                <CheckCircle size={12} weight="fill" aria-hidden="true" />
                                <span>{ratio.toFixed(1)}:1 AA</span>
                              </>
                            ) : (
                              <>
                                <Warning size={12} weight="fill" aria-hidden="true" />
                                <span>{ratio.toFixed(1)}:1 Low contrast</span>
                              </>
                            )}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                </fieldset>

                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    <Palette size={16} aria-hidden="true" /> Chart series colors
                  </legend>
                  <p style={{ fontSize: '12px', color: 'var(--text-secondary)', marginTop: 0, marginBottom: 'var(--space-3)' }}>
                    Colors of the resource charts.
                  </p>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)' }}>
                    {([
                      ['chart_1', 'CPU series'],
                      ['chart_2', 'Memory series'],
                      ['chart_3', 'Disk series'],
                    ] as const).map(([key, label]) => (
                      <div key={key} style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-3)' }}>
                        <input
                          id={`pref-${key}`}
                          type="color"
                          disabled={!canEdit}
                          value={appearance[key]}
                          onChange={e => setAppearance(a => ({ ...a, [key]: e.target.value }))}
                          style={{ width: '44px', height: '32px', padding: '4px', borderRadius: 'var(--radius-sm)', border: '1px solid var(--border)', background: 'var(--bg-secondary)', cursor: canEdit ? 'pointer' : 'not-allowed', flexShrink: 0 }}
                        />
                        <label htmlFor={`pref-${key}`} style={{ fontSize: '14px', color: 'var(--text-primary)', flex: 1 }}>
                          {label}
                        </label>
                        <input
                          aria-label={`${label} hex value`}
                          type="text"
                          disabled={!canEdit}
                          value={appearance[key]}
                          spellCheck={false}
                          onChange={e => setAppearance(a => ({ ...a, [key]: e.target.value }))}
                          style={{ ...field, width: '112px', fontFamily: 'var(--font-mono)', textTransform: 'lowercase' }}
                        />
                      </div>
                    ))}
                  </div>

                  <div style={{ marginTop: 'var(--space-4)', padding: 'var(--space-3)', borderRadius: 'var(--radius-sm)', background: 'var(--bg-secondary)', border: '1px solid var(--border)' }}>
                    <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.08em', marginBottom: '8px' }}>Preview</div>
                    <div style={{ display: 'flex', alignItems: 'flex-end', gap: '4px', height: '48px' }} role="img" aria-label="Preview of the three selected chart colors">
                      {[26, 42, 34, 48, 30, 44, 38].map((h, i) => (
                        <React.Fragment key={i}>
                          <div style={{ flex: 1, height: `${h}%`, background: appearance.chart_1, borderRadius: '2px 2px 0 0' }} />
                          <div style={{ flex: 1, height: `${h * 1.6}%`, background: appearance.chart_2, borderRadius: '2px 2px 0 0' }} />
                          <div style={{ flex: 1, height: `${h * 1.2}%`, background: appearance.chart_3, borderRadius: '2px 2px 0 0' }} />
                        </React.Fragment>
                      ))}
                    </div>
                  </div>
                </fieldset>
              </div>
              );
            })()}

            {/* ── Scheduled Reports ── */}
            {activeTab === 'reports' && (
              <ReportSchedulesTab apiUrl={apiUrl} token={token} monitors={monitors} onToast={onToast} />
            )}

            {/* ── Notifications ── */}
            {activeTab === 'notifications' && (
              <div id="pref-panel-notifications" role="tabpanel" aria-labelledby="pref-tab-notifications"
                style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)', marginBottom: 'var(--space-4)' }}>

                {/* ── Apprise Notification Channels ── */}
                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <Bell size={16} aria-hidden="true" /> Notification Channels
                  </legend>

                  <p style={{ fontSize: '12px', color: 'var(--text-secondary)', marginTop: 0, marginBottom: 'var(--space-3)' }}>
                    Snoomp sends alerts to these channels.
                  </p>

                  {notificationsList.length === 0 ? (
                    <div style={{
                      padding: '16px',
                      borderRadius: 'var(--radius-sm, 8px)',
                      background: 'var(--bg-secondary)',
                      border: '1px dashed var(--border)',
                      textAlign: 'center',
                      color: 'var(--text-muted)',
                      fontSize: '14px',
                      marginBottom: 'var(--space-3)',
                    }}>
                      No channels. Click "Add channel" to add one.
                    </div>
                  ) : (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', marginBottom: 'var(--space-3)' }}>
                      {notificationsList.map(n => (
                        <div
                          key={n.id}
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'space-between',
                            padding: '8px 16px',
                            borderRadius: 'var(--radius-sm, 8px)',
                            background: 'var(--bg-secondary)',
                            border: '1px solid var(--border)',
                          }}
                        >
                          <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
                            <div style={{
                              width: '8px',
                              height: '8px',
                              borderRadius: '50%',
                              background: n.active !== false ? 'var(--up)' : '#6b7280',
                            }} />
                            <span style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text-primary)' }}>
                              {n.name}
                            </span>
                            <span style={{
                              fontSize: '12px',
                              padding: '4px 8px',
                              borderRadius: '12px',
                              background: 'rgba(var(--accent-rgb), 0.15)',
                              color: 'var(--accent-text)',
                              textTransform: 'uppercase',
                              fontWeight: 700,
                              letterSpacing: '0.04em',
                            }}>
                              {n.type}
                            </span>
                            {n.is_default && (
                              <span style={{
                                fontSize: '12px',
                                padding: '0px 8px',
                                borderRadius: '4px',
                                background: 'rgba(var(--up-rgb), 0.15)',
                                color: 'var(--up)',
                                fontWeight: 600,
                              }}>
                                DEFAULT
                              </span>
                            )}
                          </div>

                          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                            <button
                              type="button"
                              onClick={() => {
                                setSelectedNotification(n);
                                setIsNotifDialogOpen(true);
                              }}
                              disabled={!canEdit}
                              style={{
                                display: 'inline-flex',
                                alignItems: 'center',
                                gap: '4px',
                                padding: '4px 12px',
                                borderRadius: '4px',
                                border: '1px solid var(--border)',
                                background: 'var(--bg-card)',
                                color: 'var(--text-primary)',
                                fontSize: '12px',
                                cursor: canEdit ? 'pointer' : 'not-allowed',
                              }}
                            >
                              <PencilSimple size={12} />
                              Edit
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}

                  <button
                    type="button"
                    disabled={!canEdit}
                    onClick={() => {
                      setSelectedNotification(null);
                      setIsNotifDialogOpen(true);
                    }}
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: '8px',
                      padding: '8px 16px',
                      borderRadius: 'var(--radius-sm, 8px)',
                      border: 'none',
                      background: 'var(--accent)',
                      color: '#fff',
                      fontSize: '14px',
                      fontWeight: 600,
                      cursor: canEdit ? 'pointer' : 'not-allowed',
                      opacity: canEdit ? 1 : 0.6,
                    }}
                  >
                    <Plus size={16} />
                    Add channel
                  </button>
                </fieldset>

                {/* ── Global Discord Relay (Optional) ── */}
                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    <Bell size={16} aria-hidden="true" /> Discord alerts
                  </legend>

                  <label style={{ display: 'flex', alignItems: 'center', gap: '12px', cursor: canEdit ? 'pointer' : 'not-allowed', marginBottom: 'var(--space-3)' }}>
                    <input
                      type="checkbox"
                      disabled={!canEdit}
                      checked={discord.enabled}
                      onChange={e => setDiscord(d => ({ ...d, enabled: e.target.checked }))}
                      style={{ width: '16px', height: '16px', flexShrink: 0 }}
                    />
                    <span style={{ fontSize: '14px', color: 'var(--text-primary)', fontWeight: 600 }}>
                      Send an alert when a monitor changes state
                    </span>
                  </label>

                  <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)', opacity: discord.enabled ? 1 : 0.9 }}>
                    <div>
                      <label htmlFor="pref-webhook-critical" style={{ fontSize: '12px', color: 'var(--text-secondary)', display: 'block', marginBottom: '4px' }}>
                        Critical channel: monitors that are down
                      </label>
                      <input
                        id="pref-webhook-critical"
                        type={discord.webhook_critical === REDACTED ? 'text' : 'url'}
                        inputMode="url"
                        spellCheck={false}
                        autoComplete="off"
                        disabled={!canEdit || !discord.enabled}
                        value={discord.webhook_critical}
                        placeholder="Incoming webhook URL"
                        onChange={e => setDiscord(d => ({ ...d, webhook_critical: e.target.value }))}
                        style={{ ...field, fontFamily: 'var(--font-mono)', fontSize: '12px' }}
                      />
                    </div>
                    <div>
                      <label htmlFor="pref-webhook-warning" style={{ fontSize: '12px', color: 'var(--text-secondary)', display: 'block', marginBottom: '4px' }}>
                        Warning channel: monitors above a limit
                      </label>
                      <input
                        id="pref-webhook-warning"
                        type={discord.webhook_warning === REDACTED ? 'text' : 'url'}
                        inputMode="url"
                        spellCheck={false}
                        autoComplete="off"
                        disabled={!canEdit || !discord.enabled}
                        value={discord.webhook_warning}
                        placeholder="Empty: use the critical channel"
                        onChange={e => setDiscord(d => ({ ...d, webhook_warning: e.target.value }))}
                        style={{ ...field, fontFamily: 'var(--font-mono)', fontSize: '12px' }}
                      />
                    </div>
                    <div style={{ maxWidth: '260px' }}>
                      {numberField('pref-oncall-role', 'On-call group ID', discord.oncall_role_id,
                        v => setDiscord(d => ({ ...d, oncall_role_id: v })),
                        { placeholder: '123456789012345678', hint: 'Discord calls this group for critical alerts.' })}
                    </div>
                  </div>

                  {(discord.webhook_critical === REDACTED || discord.webhook_warning === REDACTED) && (
                    <p style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: 'var(--space-3)', marginBottom: 0 }}>
                      {REDACTED} is a saved webhook. Enter a new URL to replace it.
                    </p>
                  )}

                  <div style={{ marginTop: 'var(--space-4)', display: 'flex', gap: 'var(--space-3)', alignItems: 'center', flexWrap: 'wrap' }}>
                    <button
                      type="button"
                      onClick={handleTestDiscord}
                      disabled={!canEdit || !discord.enabled || testing}
                      style={{
                        display: 'inline-flex', alignItems: 'center', gap: '8px',
                        padding: '8px 16px', borderRadius: 'var(--radius-sm)',
                        border: '1px solid var(--border)', background: 'var(--bg-secondary)',
                        color: 'var(--text-primary)', fontSize: '12px', fontWeight: 600,
                        cursor: (!canEdit || !discord.enabled || testing) ? 'not-allowed' : 'pointer',
                      }}
                    >
                      {testing
                        ? <><CircleNotch size={16} className="spin" aria-hidden="true" /> Sending...</>
                        : <><PaperPlaneTilt size={16} aria-hidden="true" /> Send test alert</>}
                    </button>
                    <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
                      Save before you test.
                    </span>
                  </div>
                </fieldset>

              </div>
            )}

            {/* ── Defaults ── */}
            {activeTab === 'defaults' && (
              <div id="pref-panel-defaults" role="tabpanel" aria-labelledby="pref-tab-defaults"
                style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)', marginBottom: 'var(--space-4)' }}>

                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    New monitor defaults
                  </legend>
                  <p style={{ fontSize: '12px', color: 'var(--text-secondary)', marginTop: 0, marginBottom: 'var(--space-3)' }}>
                    These values apply to new monitors only.
                  </p>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 'var(--space-3)' }}>
                    {numberField('pref-def-interval', 'Check interval', String(defaults.check_interval),
                      v => setDefaults(d => ({ ...d, check_interval: Number(parseDecimal(v) ?? 0) })), { suffix: 'seconds', placeholder: '60' })}
                    {numberField('pref-def-timeout', 'HTTP request timeout', String(defaults.request_timeout),
                      v => setDefaults(d => ({ ...d, request_timeout: Number(parseDecimal(v) ?? 0) })), { suffix: 'seconds', placeholder: '10' })}
                    <div>
                      <label htmlFor="pref-def-type" style={{ fontSize: '12px', color: 'var(--text-secondary)', display: 'block', marginBottom: '4px' }}>
                        Default monitor type
                      </label>
                      <select id="pref-def-type" disabled={!canEdit} value={defaults.monitor_type}
                        onChange={e => setDefaults(d => ({ ...d, monitor_type: e.target.value }))} style={field}>
                        <option value="http">HTTP / HTTPS</option>
                        <option value="ping">ICMP Ping</option>
                        <option value="tcp">TCP Port</option>
                        <option value="dns">DNS Query</option>
                        <option value="snmp">SNMP Metrics</option>
                        <option value="ssh">SSH System Metrics</option>
                        <option value="db">PostgreSQL</option>
                        <option value="mongodb">MongoDB</option>
                        <option value="redis">Redis</option>
                        <option value="push">Push</option>
                      </select>
                    </div>
                    <div>
                      <label htmlFor="pref-def-env" style={{ fontSize: '12px', color: 'var(--text-secondary)', display: 'block', marginBottom: '4px' }}>
                        Default environment tag
                      </label>
                      <select id="pref-def-env" disabled={!canEdit} value={defaults.environment_tag}
                        onChange={e => setDefaults(d => ({ ...d, environment_tag: e.target.value }))} style={field}>
                        <option value="">None</option>
                        <option value="prod">prod</option>
                        <option value="staging">staging</option>
                        <option value="dev">dev</option>
                      </select>
                    </div>
                  </div>
                </fieldset>

                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    Stored checks
                  </legend>
                  <p style={{ fontSize: '12px', color: 'var(--text-secondary)', marginTop: 0, marginBottom: 'var(--space-3)' }}>
                    Snoomp deletes older checks and metrics of all monitors.
                  </p>
                  <div style={{ maxWidth: '240px' }}>
                    {numberField('pref-def-retention', 'Keep for', String(defaults.retention_days),
                      v => setDefaults(d => ({ ...d, retention_days: Number(parseDecimal(v) ?? 0) })), { suffix: 'days', placeholder: '90' })}
                  </div>
                </fieldset>

                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    Links in alerts and emails
                  </legend>
                  <label htmlFor="pref-def-url" style={{ fontSize: '12px', color: 'var(--text-secondary)', display: 'block', marginBottom: '4px' }}>
                    Address of Snoomp
                  </label>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
                    <input id="pref-def-url" type="url" autoComplete="off" spellCheck={false} disabled={!canEdit} value={defaults.public_url ?? ''}
                      placeholder={`Example: ${window.location.origin}`} style={{ ...field, flex: '1 1 240px', width: 'auto' }}
                      onChange={e => setDefaults(d => ({ ...d, public_url: e.target.value }))} />
                    {canEdit && defaults.public_url !== window.location.origin ? (
                      <button type="button" className="secondary" onClick={() => setDefaults(d => ({ ...d, public_url: window.location.origin }))}>Use this address</button>
                    ) : null}
                  </div>
                  <p style={{ fontSize: '12px', color: 'var(--text-muted)', margin: '8px 0 0' }}>
                    Alerts and password emails use this address in their links. If the field is empty, Snoomp uses APP_URL from the server.
                  </p>
                </fieldset>

                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    Alert delay
                  </legend>
                  <label htmlFor="pref-def-retries" style={{ fontSize: '12px', color: 'var(--text-secondary)', display: 'block', marginBottom: '4px' }}>
                    Failed checks in a row before an alert
                  </label>
                  <input id="pref-def-retries" type="number" inputMode="numeric" min={1} max={MAX_FAILED_CHECKS} step={1} disabled={!canEdit}
                    value={failedChecks} onChange={e => setFailedChecks(e.target.value)} aria-invalid={Boolean(failedChecksError)}
                    style={{ ...field, maxWidth: '160px', fontFamily: 'var(--font-mono)', borderColor: failedChecksError ? 'var(--color-down)' : 'var(--border)' }} />
                  {failedChecksError ? <p style={{ fontSize: '12px', color: 'var(--color-down)', margin: '4px 0 0' }}>{failedChecksError}</p> : null}
                  <p style={{ fontSize: '12px', color: 'var(--text-muted)', margin: '8px 0 0' }}>
                    With 1, the first failed check sends an alert. Monitors with their own number do not use this one. A recovery alert is sent at once.
                  </p>
                </fieldset>

                <fieldset style={{ ...card, border: `1px solid ${thresholdError ? 'var(--color-down)' : 'var(--border)'}` }}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    <Warning size={16} aria-hidden="true" /> Fleet alarm thresholds
                  </legend>
                  <p style={{ fontSize: '12px', color: 'var(--text-secondary)', marginTop: 0, marginBottom: 'var(--space-3)' }}>
                    These limits apply to monitors without their own limits. An empty field disables the limit.
                  </p>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 'var(--space-3)' }}>
                    {([
                      ['cpu_warn', 'CPU warning', '%'], ['cpu_crit', 'CPU critical', '%'],
                      ['mem_warn', 'Memory warning', '%'], ['mem_crit', 'Memory critical', '%'],
                      ['disk_warn', 'Disk warning', '%'], ['disk_crit', 'Disk critical', '%'],
                      ['latency_warn', 'Latency warning', 'ms'], ['latency_crit', 'Latency critical', 'ms'],
                    ] as const).map(([key, label, unit]) =>
                      numberField(`pref-th-${key}`, label, thresholds[key] ?? '',
                        v => setThresholds(t => ({ ...t, [key]: v })), { suffix: unit, placeholder: 'off' }),
                    )}
                  </div>
                  {thresholdError && (
                    <div style={{ marginTop: 'var(--space-3)', fontSize: '12px', color: 'var(--color-down)', display: 'flex', gap: '8px', alignItems: 'center' }}>
                      <WarningCircle size={16} aria-hidden="true" /> {thresholdError}
                    </div>
                  )}
                </fieldset>
              </div>
            )}

            {/* ── Tags ── */}
            {activeTab === 'tags' && (
              <div id="pref-panel-tags" role="tabpanel" aria-labelledby="pref-tab-tags" style={{ marginBottom: 'var(--space-4)' }}>
                <PreferencesTagsTab
                  canEdit={canEdit}
                  monitors={monitors}
                  allTags={allTags}
                  onRenameTag={onRenameTag}
                  onDeleteTag={onDeleteTag}
                  onAddTag={onAddTag}
                  apiUrl={apiUrl}
                  token={token}
                  appearance={appearance}
                  isLight={isLight}
                  onSavedSettings={(saved) => {
                    setAppearance(saved.appearance);
                    setStored(prev => {
                      if (!prev) return prev;
                      try {
                        return JSON.stringify({ ...JSON.parse(prev), appearance: saved.appearance });
                      } catch {
                        return prev;
                      }
                    });
                    onSaved(saved);
                  }}
                />
              </div>
            )}

            {activeTab === 'credentials' && (
              <div id="pref-panel-credentials" role="tabpanel" aria-labelledby="pref-tab-credentials" style={{ marginBottom: 'var(--space-4)' }}>
                <CredentialsTab apiUrl={apiUrl} token={token} monitors={monitors} onToast={onToast} />
              </div>
            )}

            {activeTab === 'users' && (
              <div id="pref-panel-users" role="tabpanel" aria-labelledby="pref-tab-users" style={{ marginBottom: 'var(--space-4)' }}>
                <UsersTab apiUrl={apiUrl} token={token} self={userProfile?.username ?? ''} onToast={onToast} />
              </div>
            )}

            {activeTab === 'log' && (
              <div id="pref-panel-log" role="tabpanel" aria-labelledby="pref-tab-log" style={{ marginBottom: 'var(--space-4)' }}>
                <ChangeLogTab apiUrl={apiUrl} token={token} monitors={monitors} onOpenMonitor={onOpenMonitor} onToast={onToast} />
              </div>
            )}

            {/* ── Backup & Restore ── */}
            {activeTab === 'backup' && (
              <div id="pref-panel-backup" role="tabpanel" aria-labelledby="pref-tab-backup" style={{ marginBottom: 'var(--space-4)' }}>
                {backupMsg && (
                  <div style={{
                    marginBottom: 'var(--space-4)',
                    padding: '12px 16px',
                    borderRadius: 'var(--radius-sm)',
                    fontSize: '14px',
                    display: 'flex',
                    alignItems: 'flex-start',
                    gap: '12px',
                    background: backupMsg.type === 'success' ? 'rgba(var(--up-rgb), 0.1)' : 'rgba(var(--down-rgb), 0.1)',
                    color: backupMsg.type === 'success' ? 'var(--color-up, #22c55e)' : 'var(--color-down, #ef4444)',
                    border: `1px solid ${backupMsg.type === 'success' ? 'rgba(var(--up-rgb), 0.2)' : 'rgba(var(--down-rgb), 0.2)'}`,
                  }}>
                    {backupMsg.type === 'success' ? <CheckCircle size={20} style={{ flexShrink: 0, marginTop: '1px' }} /> : <WarningCircle size={20} style={{ flexShrink: 0, marginTop: '1px' }} />}
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                      <span>{backupMsg.text}</span>
                    </div>
                  </div>
                )}

                <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
                  <DatabaseBackup apiUrl={apiUrl} token={token} />

                  {/* Export Section */}
                  <fieldset style={{
                    border: '1px solid var(--border)',
                    borderRadius: 'var(--radius-md)',
                    padding: 'var(--space-4)',
                    background: 'var(--surface-sunken)',
                  }}>
                    <legend style={{ fontSize: '12px', fontWeight: 700, color: 'var(--text-secondary)', padding: '0 8px', textTransform: 'uppercase', letterSpacing: '0.05em' }}>
                      Export
                    </legend>
                    <p style={{ margin: '0 0 var(--space-3)', fontSize: '14px', color: 'var(--text-secondary)' }}>
                      Save the monitors, channels, status pages, HCP endpoints and settings in a file. User accounts, history and credentials are not in it.
                    </p>
                    <button
                      type="button"
                      onClick={handleExportBackup}
                      disabled={exporting}
                      style={{
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: '8px',
                        padding: '8px 16px',
                        borderRadius: 'var(--radius-sm)',
                        background: 'var(--surface)',
                        border: '1px solid var(--border)',
                        color: 'var(--text-primary)',
                        cursor: exporting ? 'wait' : 'pointer',
                        fontSize: '14px',
                        fontWeight: 600,
                      }}
                    >
                      {exporting ? <CircleNotch size={16} className="spin" /> : <DownloadSimple size={16} />}
                      {exporting ? 'Generating JSON...' : 'Export Backup JSON'}
                    </button>
                  </fieldset>

                  {/* Import Section */}
                  <fieldset style={{
                    border: '1px solid var(--border)',
                    borderRadius: 'var(--radius-md)',
                    padding: 'var(--space-4)',
                    background: 'var(--surface-sunken)',
                  }}>
                    <legend style={{ fontSize: '12px', fontWeight: 700, color: 'var(--text-secondary)', padding: '0 8px', textTransform: 'uppercase', letterSpacing: '0.05em' }}>
                      Import
                    </legend>
                    <p style={{ margin: '0 0 var(--space-3)', fontSize: '12px', color: 'var(--text-secondary)' }}>
                      Load the data from a backup file.
                    </p>

                    <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)' }}>
                      <div>
                        <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, color: 'var(--text-muted)', marginBottom: '8px' }}>
                          Backup File (.json)
                        </label>
                        <input
                          type="file"
                          aria-label="Backup file"
                          accept=".json,application/json"
                          onChange={e => {
                            if (e.target.files && e.target.files[0]) {
                              setImportFile(e.target.files[0]);
                            }
                          }}
                          style={{
                            fontSize: '12px',
                            color: 'var(--text-secondary)',
                            background: 'var(--surface)',
                            border: '1px solid var(--border)',
                            borderRadius: 'var(--radius-sm)',
                            padding: '8px 12px',
                            width: '100%',
                            boxSizing: 'border-box',
                          }}
                        />
                      </div>

                      <div>
                        <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, color: 'var(--text-muted)', marginBottom: '8px' }}>
                          Restore Mode
                        </label>
                        <div style={{ display: 'flex', gap: 'var(--space-4)' }}>
                          <label style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '12px', cursor: 'pointer' }}>
                            <input
                              type="radio"
                              name="restoreMode"
                              value="merge"
                              checked={importMode === 'merge'}
                              onChange={() => setImportMode('merge')}
                            />
                            <span><strong>Merge</strong> (keep the current data)</span>
                          </label>
                          <label style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '12px', cursor: 'pointer' }}>
                            <input
                              type="radio"
                              name="restoreMode"
                              value="replace"
                              checked={importMode === 'replace'}
                              onChange={() => setImportMode('replace')}
                            />
                            <span style={{ color: 'var(--color-down, #ef4444)' }}><strong>Replace</strong> (delete the current data)</span>
                          </label>
                        </div>
                      </div>

                      <div style={{ marginTop: 'var(--space-2)' }}>
                        <button
                          type="button"
                          onClick={handleImportBackup}
                          disabled={importing || !importFile}
                          style={{
                            display: 'inline-flex',
                            alignItems: 'center',
                            gap: '8px',
                            padding: '8px 16px',
                            borderRadius: 'var(--radius-sm)',
                            background: importMode === 'replace' ? 'var(--color-down, #ef4444)' : 'var(--accent)',
                            border: 'none',
                            color: '#fff',
                            cursor: (importing || !importFile) ? 'not-allowed' : 'pointer',
                            opacity: (importing || !importFile) ? 0.6 : 1,
                            fontSize: '14px',
                            fontWeight: 600,
                          }}
                        >
                          {importing ? <CircleNotch size={16} className="spin" /> : <UploadSimple size={16} />}
                          {importing ? 'Importing & Restoring...' : `Restore from Backup (${importMode === 'replace' ? 'Wipe & Replace' : 'Merge'})`}
                        </button>
                      </div>
                    </div>
                  </fieldset>
                </div>
              </div>
            )}

            {/* ── Updates Tab ── */}
            {activeTab === 'updates' && (
              <div id="pref-panel-updates" role="tabpanel" aria-labelledby="pref-tab-updates" style={{ marginBottom: 'var(--space-4)', display: 'flex', flexDirection: 'column', gap: '16px' }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                  <div>
                    <h2 style={{ fontSize: '14px', fontWeight: 700, margin: 0, color: 'var(--text-primary)' }}>
                      Software version
                    </h2>
                    <p style={{ fontSize: '12px', color: 'var(--text-muted)', margin: '4px 0 0' }}>
                      Update Snoomp.
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => fetchUpdatesTab(true)}
                    disabled={checkingUpdates}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: '8px',
                      fontSize: '12px',
                      background: 'rgba(var(--overlay-rgb), 0.06)',
                      color: 'var(--text-primary)',
                      border: '1px solid var(--border)',
                      borderRadius: 'var(--radius-sm)',
                      padding: '8px 16px',
                      cursor: checkingUpdates ? 'not-allowed' : 'pointer',
                      fontWeight: 600
                    }}
                  >
                    <ArrowsClockwise size={16} className={checkingUpdates ? 'spin' : ''} />
                    {checkingUpdates ? 'Checking...' : 'Check for Updates'}
                  </button>
                </div>

                {checkingUpdates && !updateData ? (
                  <div style={{
                    padding: '36px 20px',
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    justifyContent: 'center',
                    gap: '12px',
                    color: 'var(--text-muted)',
                    border: '1px dashed var(--border)',
                    borderRadius: 'var(--radius-md)'
                  }}>
                    <CircleNotch size={24} className="spin" style={{ color: 'var(--accent-text)' }} />
                    <div style={{ fontSize: '14px' }}>Checking for updates…</div>
                  </div>
                ) : updateError && !updateData ? (
                  <div style={{
                    background: 'rgba(var(--down-rgb), 0.08)',
                    border: '1px solid rgba(var(--down-rgb), 0.25)',
                    borderRadius: 'var(--radius-md)',
                    padding: '16px',
                    display: 'flex',
                    alignItems: 'flex-start',
                    gap: '12px'
                  }}>
                    <Warning size={20} style={{ color: 'var(--down)', flexShrink: 0, marginTop: '4px' }} />
                    <div>
                      <div style={{ fontWeight: 600, fontSize: '14px', color: 'var(--down)' }}>The update check did not complete</div>
                      <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>{updateError}</div>
                    </div>
                  </div>
                ) : updateData ? (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
                    {updateData.has_update ? (
                      <div style={{
                        background: 'linear-gradient(135deg, rgba(var(--accent-rgb), 0.12), rgba(var(--accent-rgb), 0.08))',
                        border: '1px solid rgba(var(--accent-rgb), 0.3)',
                        borderRadius: 'var(--radius-md)',
                        padding: '16px',
                        display: 'flex',
                        alignItems: 'flex-start',
                        gap: '16px'
                      }}>
                        <ArrowCircleUp size={24} style={{ color: 'var(--accent-text)', flexShrink: 0, marginTop: '4px' }} />
                        <div style={{ flex: 1 }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                            <span style={{ fontWeight: 700, fontSize: '14px', color: 'var(--text-primary)' }}>
                              Update Available: v{updateData.latest_version}
                            </span>
                            <span style={{
                              fontSize: '12px',
                              background: 'rgba(var(--accent-rgb), 0.2)',
                              color: 'var(--accent-text)',
                              padding: '4px 8px',
                              borderRadius: '12px',
                              fontWeight: 600
                            }}>
                              Current: v{updateData.current_version}
                            </span>
                          </div>
                          {updateData.release_name && (
                            <div style={{ fontSize: '14px', color: 'var(--text-primary)', marginTop: '8px', fontWeight: 500 }}>
                              {updateData.release_name}
                            </div>
                          )}
                          {updateData.release_notes && (
                            <div style={{
                              marginTop: '8px',
                              fontSize: '12px',
                              color: 'var(--text-muted)',
                              maxHeight: '120px',
                              overflowY: 'auto',
                              whiteSpace: 'pre-wrap',
                              background: 'var(--surface-sunken)',
                              padding: '8px 12px',
                              borderRadius: 'var(--radius-sm)',
                              border: '1px solid var(--border)'
                            }}>
                              {updateData.release_notes}
                            </div>
                          )}
                          {updateData.html_url && (
                            <div style={{ marginTop: '8px' }}>
                              <a
                                href={updateData.html_url}
                                target="_blank"
                                rel="noopener noreferrer"
                                style={{
                                  display: 'inline-flex',
                                  alignItems: 'center',
                                  gap: '4px',
                                  fontSize: '12px',
                                  color: 'var(--accent-text)',
                                  textDecoration: 'none'
                                }}
                              >
                                Release notes <ArrowSquareOut size={12} />
                              </a>
                            </div>
                          )}
                        </div>
                      </div>
                    ) : (
                      <div style={{
                        background: 'rgba(var(--up-rgb), 0.08)',
                        border: '1px solid rgba(var(--up-rgb), 0.25)',
                        borderRadius: 'var(--radius-md)',
                        padding: '16px',
                        display: 'flex',
                        alignItems: 'center',
                        gap: '16px'
                      }}>
                        <CheckCircle size={24} style={{ color: 'var(--up)', flexShrink: 0 }} />
                        <div>
                          <div style={{ fontWeight: 600, fontSize: '14px', color: 'var(--up)' }}>
                            Snoomp is up to date
                          </div>
                          <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                            You have the latest version (v{updateData.current_version}).
                          </div>
                        </div>
                      </div>
                    )}

                    {canEdit && (
                      <details
                        open={Boolean(updateData.has_update)}
                        style={{
                          background: 'var(--bg-elevated, rgba(var(--overlay-rgb), 0.02))',
                          border: '1px solid var(--border)',
                          borderRadius: 'var(--radius-md)',
                          padding: '16px',
                        }}
                      >
                        <summary style={{ cursor: 'pointer', fontSize: '12px', fontWeight: 600, color: 'var(--text-primary)' }}>
                          Upgrade commands
                        </summary>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '12px', marginTop: '12px' }}>
                          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                              <span style={{ fontSize: '12px', color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: '4px' }}>
                                <TerminalWindow size={12} /> Docker Compose:
                              </span>
                              <button
                                type="button"
                                onClick={async () => {
                                  const cmd = updateData.upgrade_command_docker || 'cd /opt/snoomp && git pull && docker compose up -d --build';
                                  if (!(await copyToClipboard(cmd))) return;
                                  setCopiedDockerCmd(true);
                                  setTimeout(() => setCopiedDockerCmd(false), 2000);
                                }}
                                style={{
                                  display: 'flex',
                                  alignItems: 'center',
                                  gap: '4px',
                                  fontSize: '12px',
                                  background: copiedDockerCmd ? 'rgba(var(--up-rgb), 0.15)' : 'rgba(var(--overlay-rgb), 0.06)',
                                  color: copiedDockerCmd ? 'var(--up)' : 'var(--text-primary)',
                                  border: '1px solid',
                                  borderColor: copiedDockerCmd ? 'rgba(var(--up-rgb), 0.4)' : 'var(--border)',
                                  borderRadius: '4px',
                                  padding: '4px 8px',
                                  cursor: 'pointer'
                                }}
                              >
                                {copiedDockerCmd ? <Check size={12} /> : <Copy size={12} />}
                                {copiedDockerCmd ? 'Copied' : 'Copy'}
                              </button>
                            </div>
                            <code tabIndex={0} style={{
                              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
                              fontSize: '12px',
                              color: 'var(--accent-text)',
                              background: 'var(--surface-sunken)',
                              padding: '8px 8px',
                              borderRadius: '4px',
                              userSelect: 'all',
                              overflowX: 'auto',
                              whiteSpace: 'nowrap'
                            }}>
                              {updateData.upgrade_command_docker || 'cd /opt/snoomp && git pull && docker compose up -d --build'}
                            </code>
                          </div>

                          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                              <span style={{ fontSize: '12px', color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: '4px' }}>
                                <TerminalWindow size={12} /> Linux installer:
                              </span>
                              <button
                                type="button"
                                onClick={async () => {
                                  const cmd = updateData.upgrade_command_installer || 'curl -fsSL https://raw.githubusercontent.com/ardhanata/snoomp/main/install.sh | sudo bash';
                                  if (!(await copyToClipboard(cmd))) return;
                                  setCopiedInstallerCmd(true);
                                  setTimeout(() => setCopiedInstallerCmd(false), 2000);
                                }}
                                style={{
                                  display: 'flex',
                                  alignItems: 'center',
                                  gap: '4px',
                                  fontSize: '12px',
                                  background: copiedInstallerCmd ? 'rgba(var(--up-rgb), 0.15)' : 'rgba(var(--overlay-rgb), 0.06)',
                                  color: copiedInstallerCmd ? 'var(--up)' : 'var(--text-primary)',
                                  border: '1px solid',
                                  borderColor: copiedInstallerCmd ? 'rgba(var(--up-rgb), 0.4)' : 'var(--border)',
                                  borderRadius: '4px',
                                  padding: '4px 8px',
                                  cursor: 'pointer'
                                }}
                              >
                                {copiedInstallerCmd ? <Check size={12} /> : <Copy size={12} />}
                                {copiedInstallerCmd ? 'Copied' : 'Copy'}
                              </button>
                            </div>
                            <code tabIndex={0} style={{
                              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
                              fontSize: '12px',
                              color: 'var(--accent-text)',
                              background: 'var(--surface-sunken)',
                              padding: '8px 8px',
                              borderRadius: '4px',
                              userSelect: 'all',
                              overflowX: 'auto',
                              whiteSpace: 'nowrap'
                            }}>
                              {updateData.upgrade_command_installer || 'curl -fsSL https://raw.githubusercontent.com/ardhanata/snoomp/main/install.sh | sudo bash'}
                            </code>
                          </div>
                        </div>
                      </details>
                    )}
                  </div>
                ) : null}

                {/* Open Source & Icon Attribution */}
                <div style={{
                  padding: '12px 16px',
                  background: 'var(--bg-elevated)',
                  border: '1px solid var(--border)',
                  borderRadius: 'var(--radius-md)',
                  fontSize: '12px',
                  color: 'var(--text-muted)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: '8px'
                }}>
                  <span>Icon attribution: <strong>Phosphor Icons</strong> (MIT License) &amp; <strong>Iconamoon</strong> by Denis Sazonov (CC-BY-4.0).</span>
                  <a href="https://iconamoon.com" target="_blank" rel="noreferrer" style={{ color: 'var(--accent-text)', textDecoration: 'none' }}>
                    iconamoon.com &rarr;
                  </a>
                </div>
              </div>
            )}

            {canEdit && (savable || changed) ? (
              <div className="prefs-bar">
                <p className={error ? 'is-error' : ''} role={error ? 'alert' : undefined}>{error || (loading ? 'Loading…' : changed ? 'You have changes that are not saved.' : 'No changes')}</p>
                {changed ? <button type="button" className="secondary" disabled={saving} onClick={() => { setError(''); hydrateStored(); }}>Discard changes</button> : null}
                <button type="submit" className="primary" disabled={!changed || saving}>
                  <FloppyDisk size={16} aria-hidden="true" /> {saving ? 'Saving…' : 'Save changes'}
                </button>
              </div>
            ) : error ? <p className="fleet-error" role="alert">{error}</p> : null}
          </form>
        </div>
      </div>

    <NotificationDialog
      isOpen={isNotifDialogOpen}
      onClose={() => setIsNotifDialogOpen(false)}
      apiUrl={apiUrl}
      token={token}
      notification={selectedNotification}
      onSaved={() => {
        loadNotifications();
      }}
      onDeleted={() => {
        loadNotifications();
      }}
    />
  </>
  );
};

export default PreferencesPage;
