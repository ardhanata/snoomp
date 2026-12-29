import { confirmAction } from './ConfirmDialog';
import React, { useState, useEffect } from 'react';
import { X, PaperPlaneTilt, FloppyDisk, Trash, CircleNotch, CheckCircle, Warning, Bell, ArrowSquareOut } from '@phosphor-icons/react';
import Dialog from './Dialog';
import IconButton from './IconButton';
import { REDACTED } from '../lib/settings';

export interface NotificationItem {
  id?: string;
  name: string;
  type: string;
  is_default?: boolean;
  active?: boolean;
  config?: Record<string, any>;
}

interface NotificationDialogProps {
  isOpen: boolean;
  onClose: () => void;
  apiUrl: string;
  token: string | null;
  notification: NotificationItem | null;
  onSaved: () => void;
  onDeleted?: () => void;
}

const NOTIFICATION_TYPES = [
  {
    group: 'Universal',
    options: [
      { value: 'webhook', label: 'Webhook' },
      { value: 'apprise', label: 'Apprise (other services)' },
    ],
  },
  {
    group: 'Chat Platforms',
    options: [
      { value: 'discord', label: 'Discord' },
      { value: 'telegram', label: 'Telegram' },
      { value: 'slack', label: 'Slack' },
      { value: 'teams', label: 'Microsoft Teams' },
    ],
  },
  {
    group: 'Email',
    options: [
      { value: 'smtp', label: 'Email (SMTP)' },
    ],
  },
  {
    group: 'Push Services',
    options: [
      { value: 'gotify', label: 'Gotify' },
      { value: 'ntfy', label: 'Ntfy' },
      { value: 'pushover', label: 'Pushover' },
    ],
  },
];

export const NotificationDialog: React.FC<NotificationDialogProps> = ({
  isOpen,
  onClose,
  apiUrl,
  token,
  notification,
  onSaved,
  onDeleted,
}) => {
  const [name, setName] = useState('');
  const [type, setType] = useState('discord');
  const [isDefault, setIsDefault] = useState(false);
  const [applyExisting, setApplyExisting] = useState(false);
  const [config, setConfig] = useState<Record<string, any>>({});

  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ success: boolean; message: string } | null>(null);
  const [error, setError] = useState('');

  const isEditing = Boolean(notification && notification.id);

  const [validatingApprise, setValidatingApprise] = useState(false);
  const [appriseValidation, setAppriseValidation] = useState<{ valid: boolean; message: string; schemas?: string[] } | null>(null);

  const APPRISE_PRESETS = [
    { label: 'PagerDuty', template: 'pagerduty://apikey@routingkey' },
    { label: 'Opsgenie', template: 'opsgenie://apikey' },
    { label: 'Discord', template: 'discord://WebhookID/WebhookToken' },
    { label: 'Telegram', template: 'tgram://BotToken/ChatID' },
    { label: 'Slack', template: 'slack://TokenA/TokenB/TokenC' },
    { label: 'Matrix', template: 'matrixs://user:password@matrix.org/#room' },
    { label: 'Mattermost', template: 'mmosts://mattermost.example.com/token?channel=alerts' },
    { label: 'Twilio SMS', template: 'twilio://AccountSid:AuthToken@FromPhone/ToPhone' },
    { label: 'Pushover', template: 'pover://UserKey@AppToken' },
    { label: 'Gotify', template: 'gotifys://gotify.example.com/AppToken' },
    { label: 'Ntfy', template: 'ntfys://ntfy.sh/topic_name' },
  ];

  const applyApprisePreset = (template: string) => {
    const curr = (config.appriseURL || '').trim();
    if (!curr || curr === REDACTED) {
      updateConfig('appriseURL', template);
    } else {
      updateConfig('appriseURL', `${curr}\n${template}`);
    }
  };

  const handleValidateApprise = async () => {
    const uriVal = (config.appriseURL || '').trim();
    if (!uriVal) {
      setAppriseValidation({ valid: false, message: 'Enter an Apprise address.' });
      return;
    }
    setValidatingApprise(true);
    setAppriseValidation(null);
    try {
      const res = await fetch(`${apiUrl}/api/notifications/apprise/validate`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({ uris: uriVal }),
      });
      const data = await res.json();
      if (res.ok && data.valid) {
        setAppriseValidation({
          valid: true,
          message: data.message || `The address is correct (${data.count})`,
          schemas: data.schemas || [],
        });
      } else {
        setAppriseValidation({
          valid: false,
          message: data.error || data.detail || 'The address is not correct.',
        });
      }
    } catch (err: any) {
      setAppriseValidation({ valid: false, message: err.message || 'Validation request failed' });
    } finally {
      setValidatingApprise(false);
    }
  };

  useEffect(() => {
    if (isOpen) {
      setError('');
      setTestResult(null);
      setAppriseValidation(null);
      if (notification) {
        setName(notification.name || '');
        setType(notification.type || 'discord');
        setIsDefault(Boolean(notification.is_default));
        setApplyExisting(false);
        setConfig(notification.config || {});
      } else {
        setName('');
        setType('discord');
        setIsDefault(false);
        setApplyExisting(false);
        setConfig({});
      }
    }
  }, [isOpen, notification]);

  // A stored URL comes back as dots, which type="url" would refuse to submit.
  const urlType = (value?: string) => (value === REDACTED ? 'text' : 'url');

  const handleTypeChange = (nextType: string) => {
    setType(nextType);
    setTestResult(null);
    setAppriseValidation(null);
    if (notification && nextType === notification.type) {
      setConfig(notification.config || {});
    } else {
      setConfig(nextType === 'smtp' ? { smtpSecure: true } : {});
    }
  };

  const updateConfig = (field: string, value: any) => {
    setConfig(prev => ({ ...prev, [field]: value }));
  };

  const handleTest = async () => {
    if (!name.trim()) {
      setError('Enter a name.');
      return;
    }
    setError('');
    setTesting(true);
    setTestResult(null);

    try {
      const res = await fetch(`${apiUrl}/api/notifications/test`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({
          name: name.trim(),
          type,
          config,
          // Lets the server fill in stored secrets that this form only shows as dots.
          notification_id: notification?.id,
        }),
      });

      const data = await res.json();
      if (!res.ok) {
        setTestResult({ success: false, message: data.detail || 'Could not send the test alert.' });
      } else {
        setTestResult({ success: true, message: data.message || 'Test alert sent.' });
      }
    } catch (err: any) {
      setTestResult({ success: false, message: err.message || 'Snoomp cannot connect to the server. Try again.' });
    } finally {
      setTesting(false);
    }
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) {
      setError('Enter a name.');
      return;
    }

    setSaving(true);
    setError('');

    try {
      const url = isEditing
        ? `${apiUrl}/api/notifications/${notification?.id}`
        : `${apiUrl}/api/notifications`;

      const method = isEditing ? 'PUT' : 'POST';

      const res = await fetch(url, {
        method,
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({
          name: name.trim(),
          type,
          config,
          is_default: isDefault,
          active: notification?.active ?? true,
          apply_existing: applyExisting,
        }),
      });

      if (!res.ok) {
        const data = await res.json();
        throw new Error(data.detail || 'Could not save the channel.');
      }

      onSaved();
      onClose();
    } catch (err: any) {
      setError(err.message);
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async () => {
    if (!notification?.id) return;
    if (!(await confirmAction({
      title: `Delete the channel "${name}"?`,
      body: 'The monitors stop their alerts to this channel.',
      action: 'Delete channel',
    }))) {
      return;
    }

    setSaving(true);
    setError('');
    try {
      const res = await fetch(`${apiUrl}/api/notifications/${notification.id}`, {
        method: 'DELETE',
        headers: {
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
      });

      if (!res.ok) {
        const data = await res.json();
        throw new Error(data.detail || 'Could not delete the channel.');
      }

      if (onDeleted) onDeleted();
      onClose();
    } catch (err: any) {
      setError(err.message);
    } finally {
      setSaving(false);
    }
  };

  const fieldStyle: React.CSSProperties = {
    width: '100%',
    padding: '8px 12px',
    borderRadius: 'var(--radius-sm, 8px)',
    border: '1px solid var(--border)',
    background: 'var(--bg-secondary)',
    color: 'var(--text-primary)',
    fontSize: '14px',
    boxSizing: 'border-box',
  };

  const labelStyle: React.CSSProperties = {
    display: 'block',
    fontSize: '12px',
    fontWeight: 500,
    color: 'var(--text-secondary)',
    marginBottom: '4px',
  };

  return (
    <Dialog
      guardInput
      isOpen={isOpen}
      onClose={onClose}
      aria-labelledby="notification-dialog-title"
      style={{
        width: '560px',
        maxWidth: '95vw',
        background: 'var(--bg-surface)',
        borderRadius: 'var(--radius-lg, 12px)',
        border: '1px solid var(--border)',
        boxShadow: '0 20px 40px rgba(0, 0, 0, 0.45)',
        color: 'var(--text-primary)',
        padding: 0,
        overflow: 'hidden',
      }}
    >
      <form onSubmit={handleSave} style={{ display: 'flex', flexDirection: 'column', height: '100%', maxHeight: '88vh' }}>
        {/* Header */}
        <div style={{
          padding: '16px 20px',
          borderBottom: '1px solid var(--border)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          background: 'var(--bg-card)',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Bell size={20} style={{ color: 'var(--accent-text)' }} />
            <h3 id="notification-dialog-title" style={{ margin: 0, fontSize: '16px', fontWeight: 600 }}>
              {isEditing ? 'Edit notification channel' : 'Add notification channel'}
            </h3>
          </div>
          <IconButton
            icon={<X size={16} />}
            variant="neutral"
            size="sm"
            title="Close dialog"
            aria-label="Close dialog"
            onClick={onClose}
          />
        </div>

        {/* Scrollable Body */}
        <div style={{ padding: '20px', overflowY: 'auto', flex: 1, display: 'flex', flexDirection: 'column', gap: '16px' }}>
          {error && (
            <div style={{
              padding: '8px 16px',
              borderRadius: '8px',
              background: 'rgba(var(--down-rgb), 0.15)',
              border: '1px solid rgba(var(--down-rgb), 0.3)',
              color: 'var(--down)',
              fontSize: '14px',
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
            }}>
              <Warning size={16} />
              <span>{error}</span>
            </div>
          )}

          {testResult && (
            <div style={{
              padding: '8px 16px',
              borderRadius: '8px',
              background: testResult.success ? 'rgba(var(--up-rgb), 0.15)' : 'rgba(var(--down-rgb), 0.15)',
              border: `1px solid ${testResult.success ? 'rgba(var(--up-rgb), 0.3)' : 'rgba(var(--down-rgb), 0.3)'}`,
              color: testResult.success ? 'var(--up)' : 'var(--down)',
              fontSize: '14px',
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
            }}>
              {testResult.success ? <CheckCircle size={16} /> : <Warning size={16} />}
              <span>{testResult.message}</span>
            </div>
          )}

          {/* Type Select */}
          <div>
            <label style={labelStyle}>Notification Type</label>
            <select
              value={type}
              onChange={e => handleTypeChange(e.target.value)}
              style={fieldStyle}
            >
              {NOTIFICATION_TYPES.map(grp => (
                <optgroup key={grp.group} label={grp.group}>
                  {grp.options.map(opt => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </optgroup>
              ))}
            </select>
          </div>

          {/* Friendly Name */}
          <div>
            <label style={labelStyle}>Friendly Name *</label>
            <input
              type="text"
              required
              placeholder="Example: DevOps Alerts, SRE Discord, Telegram Group"
              value={name}
              onChange={e => setName(e.target.value)}
              style={fieldStyle}
            />
          </div>

          {/* ── Dynamic Provider Forms (Apprise Alert Engine) ── */}

          {/* Discord */}
          {type === 'discord' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div>
                <label style={labelStyle}>Discord Webhook URL *</label>
                <input
                  type={urlType(config.discordWebhookUrl)}
                  required
                  placeholder="https://discord.com/api/webhooks/..."
                  value={config.discordWebhookUrl || ''}
                  onChange={e => updateConfig('discordWebhookUrl', e.target.value)}
                  style={fieldStyle}
                />
              </div>
              <div>
                <label style={labelStyle}>Bot Username (Optional)</label>
                <input
                  type="text"
                  placeholder="Snoomp Bot"
                  value={config.discordUsername || ''}
                  onChange={e => updateConfig('discordUsername', e.target.value)}
                  style={fieldStyle}
                />
              </div>
              <div>
                <label style={labelStyle}>Text before the message (optional)</label>
                <input
                  type="text"
                  placeholder="<@&role_id>"
                  value={config.discordPrefixMessage || ''}
                  onChange={e => updateConfig('discordPrefixMessage', e.target.value)}
                  style={fieldStyle}
                />
              </div>
            </div>
          )}

          {/* Telegram */}
          {type === 'telegram' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div>
                <label style={labelStyle}>Bot Token *</label>
                <input
                  type="password"
                  required
                  placeholder="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
                  value={config.telegramBotToken || ''}
                  onChange={e => updateConfig('telegramBotToken', e.target.value)}
                  style={fieldStyle}
                />
                <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
                  Get a token from @BotFather.
                </span>
              </div>
              <div>
                <label style={labelStyle}>Chat ID *</label>
                <input
                  type="text"
                  required
                  placeholder="Example: 123456789 or -100123456789"
                  value={config.telegramChatID || ''}
                  onChange={e => updateConfig('telegramChatID', e.target.value)}
                  style={fieldStyle}
                />
                <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
                  Get the ID from @userinfobot.
                </span>
              </div>
            </div>
          )}

          {/* Slack */}
          {type === 'slack' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div>
                <label style={labelStyle}>Webhook URL *</label>
                <input
                  type={urlType(config.slackwebhookURL)}
                  required
                  placeholder="https://hooks.slack.com/services/..."
                  value={config.slackwebhookURL || ''}
                  onChange={e => updateConfig('slackwebhookURL', e.target.value)}
                  style={fieldStyle}
                />
              </div>
              <div>
                <label style={labelStyle}>Channel (Optional)</label>
                <input
                  type="text"
                  placeholder="#alerts"
                  value={config.slackchannel || ''}
                  onChange={e => updateConfig('slackchannel', e.target.value)}
                  style={fieldStyle}
                />
              </div>
              <div>
                <label style={labelStyle}>Bot Username (Optional)</label>
                <input
                  type="text"
                  placeholder="Snoomp"
                  value={config.slackusername || ''}
                  onChange={e => updateConfig('slackusername', e.target.value)}
                  style={fieldStyle}
                />
              </div>
            </div>
          )}

          {/* SMTP / Email */}
          {type === 'smtp' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr', gap: '12px' }}>
                <div>
                  <label style={labelStyle}>Hostname *</label>
                  <input
                    type="text"
                    required
                    placeholder="smtp.example.com"
                    value={config.smtpHost || ''}
                    onChange={e => updateConfig('smtpHost', e.target.value)}
                    style={fieldStyle}
                  />
                </div>
                <div>
                  <label style={labelStyle}>Port *</label>
                  <input
                    type="number"
                    required
                    placeholder="587"
                    value={config.smtpPort || 587}
                    onChange={e => updateConfig('smtpPort', parseInt(e.target.value) || 587)}
                    style={fieldStyle}
                  />
                </div>
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px' }}>
                <div>
                  <label style={labelStyle}>Username</label>
                  <input
                    type="text"
                    placeholder="user@example.com"
                    value={config.smtpUsername || ''}
                    onChange={e => updateConfig('smtpUsername', e.target.value)}
                    style={fieldStyle}
                  />
                </div>
                <div>
                  <label style={labelStyle}>Password</label>
                  <input
                    type="password"
                    placeholder="••••••••"
                    value={config.smtpPassword || ''}
                    onChange={e => updateConfig('smtpPassword', e.target.value)}
                    style={fieldStyle}
                  />
                </div>
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px' }}>
                <div>
                  <label style={labelStyle}>From Email</label>
                  <input
                    type="email"
                    placeholder="snoomp-alerts@example.com"
                    value={config.smtpFrom || ''}
                    onChange={e => updateConfig('smtpFrom', e.target.value)}
                    style={fieldStyle}
                  />
                </div>
                <div>
                  <label style={labelStyle}>Recipient Email *</label>
                  <input
                    type="email"
                    required
                    placeholder="oncall@example.com"
                    value={config.smtpTo || ''}
                    onChange={e => updateConfig('smtpTo', e.target.value)}
                    style={fieldStyle}
                  />
                </div>
              </div>
              <label style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '14px', cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={Boolean(config.smtpSecure)}
                  onChange={e => updateConfig('smtpSecure', e.target.checked)}
                />
                Use TLS
              </label>
              {(config.smtpUsername || config.smtpPassword) && !config.smtpSecure && (
                <div
                  role="alert"
                  style={{
                    padding: '8px 12px',
                    borderRadius: '8px',
                    background: 'rgba(var(--warn-rgb), 0.15)',
                    border: '1px solid rgba(var(--warn-rgb), 0.35)',
                    color: 'var(--color-warning)',
                    fontSize: '12px',
                    display: 'flex',
                    alignItems: 'center',
                    gap: '8px',
                  }}
                >
                  <Warning size={16} aria-hidden="true" style={{ flexShrink: 0 }} />
                  <span>TLS is turned off. SMTP credentials will be sent without encryption.</span>
                </div>
              )}
            </div>
          )}

          {/* Webhook */}
          {type === 'webhook' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div>
                <label style={labelStyle}>Post URL *</label>
                <input
                  type={urlType(config.webhookURL)}
                  required
                  placeholder="https://api.example.com/alerts"
                  value={config.webhookURL || ''}
                  onChange={e => updateConfig('webhookURL', e.target.value)}
                  style={fieldStyle}
                />
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px' }}>
                <div>
                  <label style={labelStyle}>Method</label>
                  <select
                    value={config.httpMethod || 'POST'}
                    onChange={e => updateConfig('httpMethod', e.target.value)}
                    style={fieldStyle}
                  >
                    <option value="POST">POST</option>
                    <option value="GET">GET</option>
                  </select>
                </div>
                <div>
                  <label style={labelStyle}>Encoding</label>
                  <select
                    value={config.webhookContentType || 'json'}
                    onChange={e => updateConfig('webhookContentType', e.target.value)}
                    style={fieldStyle}
                  >
                    <option value="json">JSON (Default)</option>
                    <option value="form-data">Multipart / Form-Data</option>
                  </select>
                </div>
              </div>
              <div>
                <label style={labelStyle}>Additional Headers (JSON format)</label>
                <input
                  type="text"
                  placeholder='{"Authorization": "Bearer token"}'
                  value={config.webhookAdditionalHeaders || ''}
                  onChange={e => updateConfig('webhookAdditionalHeaders', e.target.value)}
                  style={{ ...fieldStyle, fontFamily: 'monospace' }}
                />
              </div>
            </div>
          )}

          {/* Teams */}
          {type === 'teams' && (
            <div>
              <label style={labelStyle}>Webhook URL *</label>
              <input
                type={urlType(config.teamsWebhookURL)}
                required
                placeholder="https://outlook.office.com/webhook/..."
                value={config.teamsWebhookURL || ''}
                onChange={e => updateConfig('teamsWebhookURL', e.target.value)}
                style={fieldStyle}
              />
            </div>
          )}

          {/* Pushover */}
          {type === 'pushover' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div>
                <label style={labelStyle}>User Key *</label>
                <input
                  type="password"
                  required
                  placeholder="Your 30-char user key"
                  value={config.pushoveruserkey || ''}
                  onChange={e => updateConfig('pushoveruserkey', e.target.value)}
                  style={fieldStyle}
                />
              </div>
              <div>
                <label style={labelStyle}>Application Token *</label>
                <input
                  type="password"
                  required
                  placeholder="Your 30-char API token"
                  value={config.pushoverapptoken || ''}
                  onChange={e => updateConfig('pushoverapptoken', e.target.value)}
                  style={fieldStyle}
                />
              </div>
            </div>
          )}

          {/* Gotify */}
          {type === 'gotify' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div>
                <label style={labelStyle}>Server URL *</label>
                <input
                  type={urlType(config.gotifyserverurl)}
                  required
                  placeholder="https://gotify.example.com"
                  value={config.gotifyserverurl || ''}
                  onChange={e => updateConfig('gotifyserverurl', e.target.value)}
                  style={fieldStyle}
                />
              </div>
              <div>
                <label style={labelStyle}>Application Token *</label>
                <input
                  type="password"
                  required
                  placeholder="App token created in Gotify"
                  value={config.gotifyapplicationToken || ''}
                  onChange={e => updateConfig('gotifyapplicationToken', e.target.value)}
                  style={fieldStyle}
                />
              </div>
            </div>
          )}

          {/* Ntfy */}
          {type === 'ntfy' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div>
                <label style={labelStyle}>Server URL</label>
                <input
                  type={urlType(config.ntfyserverurl)}
                  placeholder="https://ntfy.sh (default)"
                  value={config.ntfyserverurl || ''}
                  onChange={e => updateConfig('ntfyserverurl', e.target.value)}
                  style={fieldStyle}
                />
              </div>
              <div>
                <label style={labelStyle}>Topic *</label>
                <input
                  type="text"
                  required
                  placeholder="my_secret_alerts_topic"
                  value={config.ntfytopic || ''}
                  onChange={e => updateConfig('ntfytopic', e.target.value)}
                  style={fieldStyle}
                />
              </div>
            </div>
          )}

          {/* Apprise (Universal Engine) */}
          {type === 'apprise' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
              <div>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
                  <label style={{ ...labelStyle, marginBottom: 0 }}>Apprise Destination URI(s) *</label>
                  <button
                    type="button"
                    onClick={handleValidateApprise}
                    disabled={validatingApprise || !config.appriseURL || config.appriseURL === REDACTED}
                    style={{
                      background: 'none',
                      border: '1px solid var(--border)',
                      borderRadius: '4px',
                      padding: '4px 8px',
                      fontSize: '12px',
                      color: 'var(--accent-text)',
                      cursor: config.appriseURL ? 'pointer' : 'default',
                      display: 'flex',
                      alignItems: 'center',
                      gap: '4px',
                      opacity: config.appriseURL ? 1 : 0.6
                    }}
                  >
                    {validatingApprise && <CircleNotch size={12} className="spin" />}
                    <span>Validate Syntax</span>
                  </button>
                </div>

                {/* Quick-Select Provider Presets */}
                <div style={{ marginBottom: '8px' }}>
                  <div style={{ fontSize: '12px', color: 'var(--text-secondary)', marginBottom: '4px', fontWeight: 500 }}>
                    Examples:
                  </div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px' }}>
                    {APPRISE_PRESETS.map(p => (
                      <button
                        key={p.label}
                        type="button"
                        onClick={() => applyApprisePreset(p.template)}
                        style={{
                          fontSize: '12px',
                          padding: '4px 8px',
                          borderRadius: '4px',
                          border: '1px solid var(--border)',
                          background: 'var(--bg-secondary)',
                          color: 'var(--text-primary)',
                          cursor: 'pointer',
                          transition: 'all 0.15s ease'
                        }}
                      >
                        + {p.label}
                      </button>
                    ))}
                  </div>
                </div>

                <textarea
                  required
                  rows={3}
                  placeholder={`Example: twilio://AccountSid:AuthToken@FromPhone/ToPhone\nor pagerduty://apikey@routingkey\n(one per line or comma-separated)`}
                  value={config.appriseURL || ''}
                  onChange={e => updateConfig('appriseURL', e.target.value)}
                  style={{ ...fieldStyle, fontFamily: 'monospace', fontSize: '12px', resize: 'vertical' }}
                />

                {/* Validation Feedback Banner */}
                {appriseValidation && (
                  <div style={{
                    marginTop: '8px',
                    padding: '8px 12px',
                    borderRadius: '8px',
                    fontSize: '12px',
                    display: 'flex',
                    alignItems: 'center',
                    gap: '8px',
                    background: appriseValidation.valid ? 'rgba(var(--up-rgb), 0.1)' : 'rgba(var(--down-rgb), 0.1)',
                    border: `1px solid ${appriseValidation.valid ? 'rgba(var(--up-rgb), 0.3)' : 'rgba(var(--down-rgb), 0.3)'}`,
                    color: appriseValidation.valid ? 'var(--up)' : 'var(--down)'
                  }}>
                    {appriseValidation.valid ? <CheckCircle size={16} /> : <Warning size={16} />}
                    <span>{appriseValidation.message}</span>
                    {appriseValidation.schemas && appriseValidation.schemas.length > 0 && (
                      <span style={{ marginLeft: 'auto', fontSize: '12px', opacity: 0.85 }}>
                        Schemas: {appriseValidation.schemas.join(', ')}
                      </span>
                    )}
                  </div>
                )}

                <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '8px' }}>
                  <span>Write one address on each line.</span>
                  <div style={{ marginTop: '4px' }}>
                    <a
                      href="https://github.com/caronc/apprise/wiki#notification-services"
                      target="_blank"
                      rel="noopener noreferrer"
                      style={{ color: 'var(--accent-text)', textDecoration: 'underline', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                    >
                      List of services <ArrowSquareOut size={12} />
                    </a>
                  </div>
                </div>
              </div>

              <div>
                <label style={labelStyle}>Title (optional)</label>
                <input
                  type="text"
                  placeholder="Example: Snoomp Production"
                  value={config.title || ''}
                  onChange={e => updateConfig('title', e.target.value)}
                  style={fieldStyle}
                />
              </div>
            </div>
          )}

          {/* Channel Assignment Toggles */}
          <div style={{ marginTop: '8px', paddingTop: '16px', borderTop: '1px solid var(--border)', display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <label style={{ display: 'flex', alignItems: 'center', gap: '12px', fontSize: '14px', cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={isDefault}
                onChange={e => setIsDefault(e.target.checked)}
                style={{ width: '16px', height: '16px' }}
              />
              <div>
                <div style={{ fontWeight: 600, color: 'var(--text-primary)' }}>Default channel</div>
                <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
                  New monitors use this channel.
                </div>
              </div>
            </label>

            <label style={{ display: 'flex', alignItems: 'center', gap: '12px', fontSize: '14px', cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={applyExisting}
                onChange={e => setApplyExisting(e.target.checked)}
                style={{ width: '16px', height: '16px' }}
              />
              <div>
                <div style={{ fontWeight: 600, color: 'var(--text-primary)' }}>Add to all monitors</div>
                <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
                  All current monitors use this channel.
                </div>
              </div>
            </label>
          </div>
        </div>

        {/* Footer Actions */}
        <div style={{
          padding: '12px 20px',
          borderTop: '1px solid var(--border)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          background: 'var(--bg-card)',
        }}>
          <div>
            {isEditing && (
              <button
                type="button"
                onClick={handleDelete}
                disabled={saving || testing}
                style={{
                  padding: '8px 16px',
                  borderRadius: '8px',
                  border: '1px solid rgba(var(--down-rgb), 0.4)',
                  background: 'rgba(var(--down-rgb), 0.1)',
                  color: 'var(--down)',
                  fontSize: '14px',
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'center',
                  gap: '8px',
                }}
              >
                <Trash size={16} />
                Delete
              </button>
            )}
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
            <button
              type="button"
              onClick={handleTest}
              disabled={testing || saving}
              style={{
                padding: '8px 16px',
                borderRadius: '8px',
                border: '1px solid var(--border)',
                background: 'var(--bg-secondary)',
                color: 'var(--text-primary)',
                fontSize: '14px',
                fontWeight: 500,
                cursor: 'pointer',
                display: 'flex',
                alignItems: 'center',
                gap: '8px',
              }}
            >
              {testing ? <CircleNotch size={16} className="spin" /> : <PaperPlaneTilt size={16} />}
              Test
            </button>

            <button
              type="submit"
              disabled={saving || testing}
              style={{
                padding: '8px 16px',
                borderRadius: '8px',
                border: 'none',
                background: 'var(--accent)',
                color: '#fff',
                fontSize: '14px',
                fontWeight: 600,
                cursor: 'pointer',
                display: 'flex',
                alignItems: 'center',
                gap: '8px',
              }}
            >
              {saving ? <CircleNotch size={16} className="spin" /> : <FloppyDisk size={16} />}
              Save
            </button>
          </div>
        </div>
      </form>
    </Dialog>
  );
};

export default NotificationDialog;
