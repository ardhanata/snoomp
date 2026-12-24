import { confirmAction } from './ConfirmDialog';
import React, { useEffect, useMemo, useState } from 'react';
import {
  X, Sliders, Shield, Palette, Bell, Gear, Tag,
  CheckCircle, Warning, WarningCircle, FloppyDisk, Info, PaperPlaneTilt, CircleNotch,
  Plus, PencilSimple, Database, DownloadSimple, UploadSimple, ArrowCircleUp, ArrowSquareOut,
  TerminalWindow, Copy, Check, ArrowsClockwise, User
} from '@phosphor-icons/react';
import Dialog from './Dialog';
import IconButton from './IconButton';
import { copyToClipboard } from '../utils/clipboard';
import PreferencesTagsTab from './PreferencesTagsTab';
import { NotificationDialog, NotificationItem } from './NotificationDialog';
import {
  DEFAULT_SETTINGS, InstanceSettings, REDACTED,
  fetchSettings, saveSettings, testDiscord, parseDecimal,
} from '../lib/settings';

export interface SlaConfig {
  normal: number;
  warning: number;
  critical: number;
}

interface UserPreferencesModalProps {
  isOpen: boolean;
  onClose: () => void;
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
  monitors?: any[];
  allTags?: string[];
  onRenameTag?: (oldTag: string, newTag: string) => void;
  onDeleteTag?: (tagToDelete: string) => void;
  onAddTag?: (newTag: string) => void;
  isLight?: boolean;
}

type TabId = 'account' | 'sla' | 'appearance' | 'notifications' | 'defaults' | 'tags' | 'backup' | 'updates';

const TABS: { id: TabId; label: string; icon: typeof Shield }[] = [
  { id: 'account', label: 'Account', icon: User },
  { id: 'sla', label: 'SLA', icon: Shield },
  { id: 'appearance', label: 'Appearance', icon: Palette },
  { id: 'notifications', label: 'Notifications', icon: Bell },
  { id: 'defaults', label: 'Defaults', icon: Gear },
  { id: 'tags', label: 'Tags', icon: Tag },
  { id: 'backup', label: 'Backup & Restore', icon: Database },
  { id: 'updates', label: 'Updates', icon: ArrowCircleUp },
];

/** Percentages are entered as text so a half-typed "99." isn't clobbered. */
type SlaDraft = { normal: string; warning: string; critical: string };
type ThresholdDraft = Record<string, string>;

const pct = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });

function toDraft(n: number | null | undefined): string {
  return n === null || n === undefined ? '' : String(n);
}

export const UserPreferencesModal: React.FC<UserPreferencesModalProps> = ({
  isOpen, onClose, apiUrl, token, onTokenChange, role, onSaved, accent, onAccentChange,
  monitors = [], allTags = [], onRenameTag, onDeleteTag, onAddTag, isLight,
}) => {
  const [activeTab, setActiveTab] = useState<TabId>('sla');
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const canEdit = role === 'admin';

  // Drafts, so a partially typed value is never coerced mid-keystroke.
  const [sla, setSla] = useState<SlaDraft>({ normal: '', warning: '', critical: '' });
  const [thresholds, setThresholds] = useState<ThresholdDraft>({});
  const [discord, setDiscord] = useState(DEFAULT_SETTINGS.discord);
  const [defaults, setDefaults] = useState(DEFAULT_SETTINGS.defaults);
  const [appearance, setAppearance] = useState(DEFAULT_SETTINGS.appearance);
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
  const [savingAccount, setSavingAccount] = useState(false);
  const [accountNotice, setAccountNotice] = useState('');
  const [accountError, setAccountError] = useState('');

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
    setAccountNotice('');
    if (accountPassword && (accountPassword.length < 8 || !/[A-Za-z]/.test(accountPassword) || !/[0-9]/.test(accountPassword))) {
      setAccountError('New password must be at least 8 characters, with a letter and a number.');
      return;
    }
    if (accountPassword && accountPassword !== accountConfirmPassword) {
      setAccountError('New password confirmation does not match.');
      return;
    }
    setSavingAccount(true);
    try {
      const payload: { email?: string | null; password?: string } = {
        email: accountEmail.trim() || null,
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
        setAccountNotice('Account settings and recovery email saved successfully.');
      } else {
        const err = await res.json().catch(() => ({}));
        setAccountError(err.detail || 'Failed to save account profile.');
      }
    } catch {
      setAccountError('Failed to connect to the server.');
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
      setUpdateError(e.message || 'Failed to check for updates.');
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
        throw new Error(errData.detail || `Export failed with status ${res.status}`);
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
        text: `Export saved to your device's Downloads folder as "${filename}" (${sizeKb} KB).`,
      });
    } catch (e: any) {
      setBackupMsg({ type: 'error', text: e.message || 'Failed to export backup.' });
    } finally {
      setExporting(false);
    }
  };

  const handleImportBackup = async () => {
    if (!importFile) {
      setBackupMsg({ type: 'error', text: 'Please select a backup JSON file to import.' });
      return;
    }
    if (importMode === 'replace') {
      const confirmed = await confirmAction({
        title: 'Replace everything with this backup?',
        body: 'All monitors, notification channels and status pages are deleted before the import. This cannot be undone.',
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
        throw new Error(data.detail || `Import failed with status ${res.status}`);
      }
      const targetCount = data.stats?.targets ?? data.imported?.targets ?? 0;
      const channelCount = data.stats?.notification_channels ?? data.imported?.notifications ?? 0;
      const pageCount = data.stats?.status_pages ?? data.imported?.status_pages ?? 0;
      const restoreMode = data.mode || importMode;
      setBackupMsg({
        type: 'success',
        text: `Backup restored successfully (${restoreMode} mode): ${targetCount} targets, ${channelCount} channels, ${pageCount} status pages imported. Reloading...`,
      });
      loadNotifications();
      fetchSettings(apiUrl, token).then(s => hydrate(s)).catch(() => {});
      setTimeout(() => {
        window.location.reload();
      }, 1500);
    } catch (e: any) {
      setBackupMsg({ type: 'error', text: e.message || 'Failed to import backup.' });
    } finally {
      setImporting(false);
    }
  };

  const hydrate = (s: InstanceSettings) => {
    setSla({
      normal: toDraft(s.sla.normal),
      warning: toDraft(s.sla.warning),
      critical: toDraft(s.sla.critical),
    });
    setThresholds(Object.fromEntries(
      Object.entries(s.thresholds).map(([k, v]) => [k, toDraft(v)]),
    ));
    setDiscord(s.discord);
    setDefaults(s.defaults);
    setAppearance(s.appearance);
  };

  // Load on open — settings are instance-wide, so another admin may have
  // changed them since this tab was last opened.
  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    setError('');
    setNotice('');
    setLoading(true);
    fetchSettings(apiUrl, token)
      .then(s => { if (!cancelled) hydrate(s); })
      .catch(e => { if (!cancelled) setError(e.message || 'Could not load settings'); })
      .finally(() => { if (!cancelled) setLoading(false); });

    loadNotifications();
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
    if (normal === null || warning === null || critical === null) return 'All three SLA targets are required.';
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

  const blockingError = activeTab === 'sla' ? slaError
    : activeTab === 'defaults' ? thresholdError
      : '';

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canEdit) return;
    if (slaError) { setActiveTab('sla'); setError(slaError); return; }
    if (thresholdError) { setActiveTab('defaults'); setError(thresholdError); return; }

    setSaving(true);
    setError('');
    setNotice('');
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
        defaults,
        appearance,
      });
      hydrate(saved);
      onSaved(saved);
      setNotice('Settings saved for everyone on this instance.');
    } catch (err: any) {
      setError(err.message || 'Could not save settings');
    } finally {
      setSaving(false);
    }
  };

  const handleTestDiscord = async () => {
    setTesting(true);
    setError('');
    setNotice('');
    try {
      const res = await testDiscord(apiUrl, token);
      setNotice(res.detail || 'Test alert sent.');
    } catch (err: any) {
      setError(err.message || 'Test alert failed');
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

  return (
    <>
      <Dialog
        guardInput
        isOpen={isOpen}
        onClose={onClose}
      aria-labelledby="pref-modal-title"
      className="pref-modal-dialog"
      style={{ padding: 0, margin: 'auto', background: 'transparent', border: 'none', maxWidth: '660px', width: '100%' }}
    >
      <div style={{ width: '100%', maxHeight: '90vh', overflowY: 'auto', padding: 'var(--space-5)', background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: 'var(--radius-md)' }}>

          {/* Header */}
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 'var(--space-4)', gap: 'var(--space-3)' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '12px', minWidth: 0 }}>
              <div style={{ padding: '8px', borderRadius: 'var(--radius-md)', background: 'var(--accent-dim)', color: 'var(--accent-text)', flexShrink: 0 }}>
                <Sliders size={20} aria-hidden="true" />
              </div>
              <div style={{ minWidth: 0 }}>
                <h3 id="pref-modal-title" style={{ margin: 0, fontSize: '20px', fontWeight: 700, color: 'var(--text-primary)' }}>
                  Preferences
                </h3>
                <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
                  Instance-wide: these apply to every operator
                </span>
              </div>
            </div>
            <IconButton
              icon={<X size={20} />}
              variant="neutral"
              size="sm"
              title="Close preferences"
              aria-label="Close preferences"
              onClick={onClose}
            />
          </div>

          {!canEdit && (
            <div role="status" style={{ ...card, borderColor: 'var(--border)', marginBottom: 'var(--space-3)', fontSize: '12px', color: 'var(--text-secondary)', display: 'flex', gap: '8px', alignItems: 'center' }}>
              <Info size={16} aria-hidden="true" />
              These settings are instance-wide. Only an admin can change them.
            </div>
          )}

          {/* Tabs */}
          <div role="tablist" aria-label="Preference sections"
            style={{ display: 'flex', gap: '4px', background: 'var(--bg-void)', padding: '4px', borderRadius: 'var(--radius-md)', border: '1px solid var(--border)', marginBottom: 'var(--space-4)', flexWrap: 'wrap' }}>
            {TABS.map(tab => {
              const Icon = tab.icon;
              const isActive = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  id={`pref-tab-${tab.id}`}
                  aria-selected={isActive}
                  aria-controls={`pref-panel-${tab.id}`}
                  onClick={() => setActiveTab(tab.id)}
                  style={{
                    flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '8px',
                    padding: '8px 8px', borderRadius: 'var(--radius-sm)', fontSize: '12px', fontWeight: 600,
                    whiteSpace: 'nowrap', cursor: 'pointer', border: 'none',
                    background: isActive ? 'var(--bg-secondary)' : 'transparent',
                    color: isActive ? 'var(--accent-text)' : 'var(--text-secondary)',
                    transition: 'background-color var(--t-fast), color var(--t-fast)',
                  }}
                >
                  <Icon size={16} aria-hidden="true" />
                  <span>{tab.label}</span>
                </button>
              );
            })}
          </div>

          {/* Async feedback. aria-live so a save result is announced, not just
              shown: the button that triggered it may be off-screen. */}
          {(error || notice) && (
            <div
              role="status"
              aria-live="polite"
              style={{
                ...card,
                marginBottom: 'var(--space-3)',
                borderColor: error ? 'var(--color-down)' : 'var(--color-up)',
                color: error ? 'var(--color-down)' : 'var(--color-up)',
                fontSize: '12px', display: 'flex', gap: '8px', alignItems: 'flex-start',
              }}
            >
              {error ? <WarningCircle size={16} aria-hidden="true" style={{ flexShrink: 0, marginTop: 0 }} />
                : <CheckCircle size={16} aria-hidden="true" style={{ flexShrink: 0, marginTop: 0 }} />}
              <span>{error || notice}</span>
            </div>
          )}

          <form onSubmit={handleSave}>

            {/* ── ACCOUNT ── */}
            {activeTab === 'account' && (
              <div id="pref-panel-account" role="tabpanel" aria-labelledby="pref-tab-account"
                style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)', marginBottom: 'var(--space-4)' }}>

                {accountNotice && (
                  <div
                    role="status"
                    style={{
                      ...card,
                      borderColor: 'var(--color-up)',
                      color: 'var(--color-up)',
                      fontSize: '12px',
                      display: 'flex',
                      gap: '8px',
                      alignItems: 'center',
                    }}
                  >
                    <CheckCircle size={16} aria-hidden="true" />
                    <span>{accountNotice}</span>
                  </div>
                )}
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
                        Username and active role permissions.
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
                    Used to receive password reset links if you forget your credentials.
                  </p>

                  <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)' }}>
                    <div>
                      <label htmlFor="account-email" style={{ display: 'block', fontSize: '12px', fontWeight: 600, marginBottom: '8px', color: 'var(--text-secondary)' }}>
                        Email Address
                      </label>
                      <input
                        id="account-email"
                        type="email"
                        placeholder="e.g. admin@example.com"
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
                        Leave blank if you only wish to update your recovery email address.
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
                    Higher is better, so these must descend: Normal &gt; Warning &gt; Critical.
                    Individual monitors can override them under Alarm Thresholds when you edit a monitor.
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
            {activeTab === 'appearance' && (
              <div id="pref-panel-appearance" role="tabpanel" aria-labelledby="pref-tab-appearance"
                style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)', marginBottom: 'var(--space-4)' }}>
                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    <Palette size={16} aria-hidden="true" /> Chart series colours
                  </legend>
                  <p style={{ fontSize: '12px', color: 'var(--text-secondary)', marginTop: 0, marginBottom: 'var(--space-3)' }}>
                    Applied to the CPU, memory and disk series on every resource chart.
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
                        {/* Hex is editable too — colour pickers are awkward for
                            matching an existing brand palette. */}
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
                    <div style={{ display: 'flex', alignItems: 'flex-end', gap: '4px', height: '48px' }} role="img" aria-label="Preview of the three selected chart colours">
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

                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    Your accent colour
                  </legend>
                  <p style={{ fontSize: '12px', color: 'var(--text-secondary)', marginTop: 0, marginBottom: 'var(--space-3)' }}>
                    Stored in this browser only: it does not change what anyone else sees, and
                    applies as soon as you pick it.
                  </p>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-3)', flexWrap: 'wrap' }}>
                    {['#2563eb', '#3b82f6', '#8b5cf6', '#10b981', '#f59e0b', '#ec4899', '#06b6d4'].map(c => (
                      <button
                        key={c}
                        type="button"
                        aria-label={`Use accent colour ${c}`}
                        aria-pressed={accent.toLowerCase() === c}
                        onClick={() => onAccentChange(c)}
                        style={{
                          width: '32px', height: '32px', borderRadius: '50%', background: c,
                          cursor: 'pointer', flexShrink: 0,
                          border: accent.toLowerCase() === c
                            ? '2px solid var(--text-primary)'
                            : '2px solid transparent',
                          outlineOffset: '2px',
                        }}
                      />
                    ))}
                    <input
                      aria-label="Custom accent colour"
                      type="color"
                      value={accent}
                      onChange={e => onAccentChange(e.target.value)}
                      style={{ width: '44px', height: '32px', padding: '4px', borderRadius: 'var(--radius-sm)', border: '1px solid var(--border)', background: 'var(--bg-secondary)', cursor: 'pointer' }}
                    />
                  </div>
                </fieldset>
              </div>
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
                    Set up notification channels (Discord, Telegram, Slack, Email / SMTP, Webhooks, Teams, etc.) to receive instant alerts when monitors change state.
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
                      No notification channels configured yet. Click "Setup Notification" below to add one.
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
                    Setup Notification
                  </button>
                </fieldset>

                {/* ── Global Discord Relay (Optional) ── */}
                <fieldset style={card}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    <Bell size={16} aria-hidden="true" /> Global Discord Relay (Instance-wide)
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
                        Critical channel webhook: down transitions, pings the on-call role
                      </label>
                      <input
                        id="pref-webhook-critical"
                        type="url"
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
                        Warning channel webhook: degraded and threshold breaches, never pings
                      </label>
                      <input
                        id="pref-webhook-warning"
                        type="url"
                        inputMode="url"
                        spellCheck={false}
                        autoComplete="off"
                        disabled={!canEdit || !discord.enabled}
                        value={discord.webhook_warning}
                        placeholder="Falls back to the critical channel if empty"
                        onChange={e => setDiscord(d => ({ ...d, webhook_warning: e.target.value }))}
                        style={{ ...field, fontFamily: 'var(--font-mono)', fontSize: '12px' }}
                      />
                    </div>
                    <div style={{ maxWidth: '260px' }}>
                      {numberField('pref-oncall-role', 'On-call group ID', discord.oncall_role_id,
                        v => setDiscord(d => ({ ...d, oncall_role_id: v })),
                        { placeholder: '123456789012345678', hint: 'Mentioned once per critical batch' })}
                    </div>
                  </div>

                  {(discord.webhook_critical === REDACTED || discord.webhook_warning === REDACTED) && (
                    <p style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: 'var(--space-3)', marginBottom: 0 }}>
                      A stored webhook is shown as {REDACTED}. Leave it as-is to keep it, or paste a new URL to replace it.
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
                      Save first: the test uses the stored webhook.
                    </span>
                  </div>
                </fieldset>

                <p style={{ fontSize: '12px', color: 'var(--text-muted)', margin: 0 }}>
                  Snoomp posts alerts to any endpoint that accepts a Discord-compatible
                  webhook payload. Per-monitor destinations are configured on the monitor
                  itself and are unaffected by this section. Environment variables still act
                  as the fallback when a field here is blank.
                </p>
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
                    Pre-filled when you add a monitor. Changing them never touches existing monitors.
                  </p>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 'var(--space-3)' }}>
                    {numberField('pref-def-interval', 'Check interval', String(defaults.check_interval),
                      v => setDefaults(d => ({ ...d, check_interval: Number(parseDecimal(v) ?? 0) })), { suffix: 'seconds', placeholder: '60' })}
                    {numberField('pref-def-timeout', 'Request timeout', String(defaults.request_timeout),
                      v => setDefaults(d => ({ ...d, request_timeout: Number(parseDecimal(v) ?? 0) })), { suffix: 'seconds', placeholder: '10' })}
                    {numberField('pref-def-retries', 'Retries before down', String(defaults.retries),
                      v => setDefaults(d => ({ ...d, retries: Number(parseDecimal(v) ?? 0) })), { placeholder: '0', hint: '0 alerts on the first failure' })}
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
                    {numberField('pref-def-retention', 'Heartbeat retention', String(defaults.retention_days),
                      v => setDefaults(d => ({ ...d, retention_days: Number(parseDecimal(v) ?? 0) })), { suffix: 'days', placeholder: '90' })}
                  </div>
                </fieldset>

                <fieldset style={{ ...card, border: `1px solid ${thresholdError ? 'var(--color-down)' : 'var(--border)'}` }}>
                  <legend style={{ ...legend, color: 'var(--text-primary)', padding: '0 8px' }}>
                    <Warning size={16} aria-hidden="true" /> Fleet alarm thresholds
                  </legend>
                  <p style={{ fontSize: '12px', color: 'var(--text-secondary)', marginTop: 0, marginBottom: 'var(--space-3)' }}>
                    Applied to every monitor that has not set its own. Leave a field blank to disable
                    that check entirely.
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
                    onSaved(saved);
                  }}
                />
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
                      {backupMsg.type === 'success' && (
                        <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
                          Press <kbd style={{ background: 'var(--surface)', padding: '0px 4px', borderRadius: '4px', border: '1px solid var(--border)', fontSize: '12px' }}>Ctrl + J</kbd> (or <kbd style={{ background: 'var(--surface)', padding: '0px 4px', borderRadius: '4px', border: '1px solid var(--border)', fontSize: '12px' }}>Cmd + Option + L</kbd>) in your browser to view the saved file.
                        </span>
                      )}
                    </div>
                  </div>
                )}

                <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
                  {/* Export Section */}
                  <fieldset style={{
                    border: '1px solid var(--border)',
                    borderRadius: 'var(--radius-md)',
                    padding: 'var(--space-4)',
                    background: 'var(--surface-sunken)',
                  }}>
                    <legend style={{ fontSize: '12px', fontWeight: 700, color: 'var(--text-secondary)', padding: '0 8px', textTransform: 'uppercase', letterSpacing: '0.05em' }}>
                      Export Instance Data
                    </legend>
                    <p style={{ margin: '0 0 var(--space-3)', fontSize: '14px', color: 'var(--text-secondary)' }}>
                      Export all targets, notification channels, status pages, and system settings into a portable, database-agnostic JSON file.
                    </p>
                    <div style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: '8px',
                      marginBottom: 'var(--space-3)',
                      padding: '8px 12px',
                      background: 'var(--surface)',
                      border: '1px solid var(--border)',
                      borderRadius: 'var(--radius-sm)',
                      fontSize: '12px',
                      color: 'var(--text-secondary)'
                    }}>
                      <Info size={16} style={{ color: 'var(--accent-text)', flexShrink: 0 }} />
                      <span>
                        <strong>Save Destination:</strong> Automatically saved to your local computer's <strong>Downloads</strong> folder as <code>snoomp-backup-YYYY-MM-DD.json</code>.
                      </span>
                    </div>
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
                      Import / Restore Data
                    </legend>
                    <p style={{ margin: '0 0 var(--space-3)', fontSize: '12px', color: 'var(--text-secondary)' }}>
                      Restore instance configuration from an exported JSON file. Choose between merging with existing data or completely replacing all configurations.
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
                            <span><strong>Merge</strong> (Upsert without deleting other items)</span>
                          </label>
                          <label style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '12px', cursor: 'pointer' }}>
                            <input
                              type="radio"
                              name="restoreMode"
                              value="replace"
                              checked={importMode === 'replace'}
                              onChange={() => setImportMode('replace')}
                            />
                            <span style={{ color: 'var(--color-down, #ef4444)' }}><strong>Replace</strong> (Wipe and replace cleanly)</span>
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
                    <h3 style={{ fontSize: '14px', fontWeight: 700, margin: 0, color: 'var(--text-primary)' }}>
                      Software & Release Status
                    </h3>
                    <p style={{ fontSize: '12px', color: 'var(--text-muted)', margin: '4px 0 0' }}>
                      Monitor available updates and upgrade your Snoomp instance.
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
                    <div style={{ fontSize: '14px' }}>Checking GitHub releases repository...</div>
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
                      <div style={{ fontWeight: 600, fontSize: '14px', color: 'var(--down)' }}>Unable to verify updates</div>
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
                                View full release notes on GitHub <ArrowSquareOut size={12} />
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
                            You are running the latest version (v{updateData.current_version}).
                          </div>
                        </div>
                      </div>
                    )}

                    {/* Upgrade Instructions Box */}
                    <div style={{
                      background: 'var(--bg-elevated, rgba(var(--overlay-rgb), 0.02))',
                      border: '1px solid var(--border)',
                      borderRadius: 'var(--radius-md)',
                      padding: '16px',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: '12px'
                    }}>
                      <div style={{ fontSize: '12px', fontWeight: 600, color: 'var(--text-primary)' }}>
                        Instance Upgrade Commands
                      </div>

                      {/* Docker Command */}
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                          <span style={{ fontSize: '12px', color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: '4px' }}>
                            <TerminalWindow size={12} /> Standard Docker Stack:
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
                        <code style={{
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

                      {/* Turnkey Installer Command */}
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                          <span style={{ fontSize: '12px', color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: '4px' }}>
                            <TerminalWindow size={12} /> Turnkey Linux Bootstrap:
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
                        <code style={{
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

            {/* Footer */}
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 'var(--space-3)', alignItems: 'center' }}>
              {loading && <span style={{ fontSize: '12px', color: 'var(--text-muted)', marginRight: 'auto' }}>Loading...</span>}
              <button type="button" onClick={onClose}
                style={{ padding: '12px 16px', borderRadius: 'var(--radius-sm)', background: 'transparent', border: '1px solid var(--border)', color: 'var(--text-secondary)', cursor: 'pointer', fontSize: '14px', fontWeight: 600 }}>
                {canEdit ? 'Cancel' : 'Close'}
              </button>
              {canEdit && activeTab !== 'account' && activeTab !== 'tags' && activeTab !== 'backup' && activeTab !== 'updates' && (
                <button
                  type="submit"
                  /* Stays enabled while invalid so the message is reachable —
                     a disabled button gives no clue why it is disabled. */
                  aria-disabled={saving || Boolean(blockingError)}
                  style={{
                    padding: '12px 24px', borderRadius: 'var(--radius-sm)',
                    background: blockingError ? 'var(--surface-raised)' : 'var(--accent)',
                    border: blockingError ? '1px solid var(--border)' : 'none',
                    color: blockingError ? 'var(--text-muted)' : '#fff',
                    cursor: saving ? 'wait' : 'pointer',
                    fontSize: '14px', fontWeight: 700, display: 'flex', alignItems: 'center', gap: '8px',
                  }}
                >
                  {saving
                    ? <><CircleNotch size={16} className="spin" aria-hidden="true" /> Saving...</>
                    : <><FloppyDisk size={16} aria-hidden="true" /> Save Preferences</>}
                </button>
              )}
            </div>

          </form>
        </div>
    </Dialog>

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

export default UserPreferencesModal;
