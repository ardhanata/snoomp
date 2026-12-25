import { formatDate } from '../utils/time';
import React, { useEffect, useState } from 'react';
import {
  X,
  ArrowsClockwise,
  ArrowCircleUp,
  CheckCircle,
  Warning,
  ArrowSquareOut,
  TerminalWindow,
  Copy,
  Check,
  ShieldCheck,
  CircleNotch,
  Calendar,
  Stack
} from '@phosphor-icons/react';
import { copyToClipboard } from '../utils/clipboard';
import Dialog from './Dialog';
import IconButton from './IconButton';

export interface UpdateInfo {
  current_version: string;
  latest_version: string;
  has_update: boolean;
  release_name: string | null;
  release_notes: string | null;
  html_url: string | null;
  published_at: string | null;
  checked_at: string | null;
  cached?: boolean;
  upgrade_command_docker?: string;
  upgrade_command_installer?: string;
  error?: string | null;
  warning?: string | null;
}

interface UpdateModalProps {
  isOpen: boolean;
  onClose: () => void;
  apiUrl: string;
  token?: string | null;
  currentAppVersion?: string;
  canEdit?: boolean;
  onUpdateDetected?: (info: UpdateInfo) => void;
}

export const UpdateModal: React.FC<UpdateModalProps> = ({
  isOpen,
  onClose,
  apiUrl,
  token,
  currentAppVersion,
  canEdit = false,
  onUpdateDetected
}) => {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [updateInfo, setUpdateInfo] = useState<UpdateInfo | null>(null);
  const [copiedDocker, setCopiedDocker] = useState(false);
  const [copiedInstaller, setCopiedInstaller] = useState(false);

  const fetchUpdates = async (force: boolean = false) => {
    setLoading(true);
    setError(null);
    try {
      const url = `${apiUrl}/api/system/check-updates${force ? '?force=true' : ''}`;
      const res = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
      if (!res.ok) {
        throw new Error(`Server returned HTTP ${res.status}`);
      }
      const data: UpdateInfo = await res.json();
      setUpdateInfo(data);
      if (data.error) {
        setError(data.error);
      }
      if (onUpdateDetected && data.has_update) {
        onUpdateDetected(data);
      }
    } catch (err: any) {
      setError(err?.message || 'The update check did not complete');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (isOpen) {
      fetchUpdates(false);
    }
  }, [isOpen]);

  const handleCopy = async (text: string, type: 'docker' | 'installer') => {
    if (!text) return;
    if (!(await copyToClipboard(text))) return;
    if (type === 'docker') {
      setCopiedDocker(true);
      setTimeout(() => setCopiedDocker(false), 2000);
    } else {
      setCopiedInstaller(true);
      setTimeout(() => setCopiedInstaller(false), 2000);
    }
  };

  const dockerCmd = updateInfo?.upgrade_command_docker || 'cd /opt/snoomp && git pull && docker compose up -d --build';
  const installerCmd = updateInfo?.upgrade_command_installer || 'curl -fsSL https://raw.githubusercontent.com/ardhanata/snoomp/main/install.sh | sudo bash';

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      className="modal-content"
      style={{
        maxWidth: '560px',
        width: '95%',
        padding: 0,
        overflow: 'hidden',
        display: 'flex',
        flexDirection: 'column',
        borderRadius: 'var(--radius-lg, 12px)',
        border: '1px solid var(--border)',
        background: 'var(--bg-elevated)',
        boxShadow: '0 20px 40px rgba(0, 0, 0, 0.45)'
      }}
      aria-labelledby="update-modal-title"
    >
      {/* Modal Header */}
      <div style={{
        padding: '16px 20px',
        borderBottom: '1px solid var(--border)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        background: 'rgba(var(--overlay-rgb), 0.02)'
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <div style={{
            width: '32px',
            height: '32px',
            borderRadius: '8px',
            background: 'var(--accent-glow, rgba(var(--accent-rgb), 0.12))',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            color: 'var(--accent-text)'
          }}>
            <ShieldCheck size={20} />
          </div>
          <div>
            <h2 id="update-modal-title" style={{ fontSize: '14px', fontWeight: 700, margin: 0, color: 'var(--text-primary)' }}>
              Software Updates
            </h2>
            <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
              Software version
            </div>
          </div>
        </div>
        <IconButton
          icon={<X size={20} />}
          variant="neutral"
          size="sm"
          title="Close dialog"
          aria-label="Close dialog"
          onClick={onClose}
        />
      </div>

      {/* Modal Body */}
      <div style={{
        padding: '20px',
        overflowY: 'auto',
        maxHeight: 'calc(80vh - 120px)',
        display: 'flex',
        flexDirection: 'column',
        gap: '16px'
      }}>
        {loading && !updateInfo ? (
          <div style={{
            padding: '40px 20px',
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
            gap: '12px',
            color: 'var(--text-muted)'
          }}>
            <CircleNotch size={28} className="spin" style={{ color: 'var(--accent-text)' }} />
            <div style={{ fontSize: '14px', fontWeight: 500 }}>Checking for updates…</div>
          </div>
        ) : error && !updateInfo ? (
          <div style={{
            background: 'rgba(var(--down-rgb), 0.08)',
            border: '1px solid rgba(var(--down-rgb), 0.25)',
            borderRadius: '12px',
            padding: '16px',
            display: 'flex',
            alignItems: 'flex-start',
            gap: '12px'
          }}>
            <Warning size={20} style={{ color: 'var(--down)', flexShrink: 0, marginTop: '4px' }} />
            <div>
              <div style={{ fontWeight: 600, fontSize: '14px', color: 'var(--down)' }}>The update check did not complete</div>
              <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>{error}</div>
              {currentAppVersion && (
                <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '8px' }}>
                  Current version: {currentAppVersion}
                </div>
              )}
            </div>
          </div>
        ) : updateInfo ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            {/* Status Card */}
            {updateInfo.has_update ? (
              <div style={{
                background: 'linear-gradient(135deg, rgba(var(--accent-rgb), 0.12), rgba(var(--accent-rgb), 0.08))',
                border: '1px solid rgba(var(--accent-rgb), 0.3)',
                borderRadius: '12px',
                padding: '16px 16px',
                display: 'flex',
                alignItems: 'flex-start',
                gap: '16px'
              }}>
                <ArrowCircleUp size={24} style={{ color: 'var(--accent-text)', flexShrink: 0, marginTop: '4px' }} />
                <div style={{ flex: 1 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                    <span style={{ fontWeight: 700, fontSize: '14px', color: 'var(--text-primary)' }}>
                      Update Available: v{updateInfo.latest_version}
                    </span>
                    <span style={{
                      fontSize: '12px',
                      background: 'rgba(var(--accent-rgb), 0.2)',
                      color: 'var(--accent-text)',
                      padding: '4px 8px',
                      borderRadius: '12px',
                      fontWeight: 600
                    }}>
                      Current: v{updateInfo.current_version}
                    </span>
                  </div>

                  {updateInfo.release_name && (
                    <div style={{ fontSize: '14px', color: 'var(--text-primary)', marginTop: '8px', fontWeight: 500 }}>
                      {updateInfo.release_name}
                    </div>
                  )}

                  {updateInfo.published_at && (
                    <div style={{ display: 'flex', alignItems: 'center', gap: '4px', fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                      <Calendar size={12} />
                      Published {formatDate(updateInfo.published_at)}
                    </div>
                  )}

                  {updateInfo.release_notes && (
                    <div style={{
                      marginTop: '8px',
                      fontSize: '12px',
                      color: 'var(--text-muted)',
                      maxHeight: '140px',
                      overflowY: 'auto',
                      whiteSpace: 'pre-wrap',
                      background: 'var(--surface-sunken)',
                      padding: '8px 12px',
                      borderRadius: '8px',
                      border: '1px solid var(--border)'
                    }}>
                      {updateInfo.release_notes}
                    </div>
                  )}
                </div>
              </div>
            ) : (
              <div style={{
                background: 'rgba(var(--up-rgb), 0.08)',
                border: '1px solid rgba(var(--up-rgb), 0.25)',
                borderRadius: '12px',
                padding: '16px 16px',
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
                    You have the latest version (v{updateInfo.current_version}).
                  </div>
                </div>
              </div>
            )}

            {updateInfo.warning && (
              <div style={{
                fontSize: '12px',
                color: 'var(--warn)',
                background: 'rgba(var(--warn-rgb), 0.1)',
                padding: '8px 12px',
                borderRadius: '8px',
                border: '1px solid rgba(var(--warn-rgb), 0.2)'
              }}>
                {updateInfo.warning}
              </div>
            )}

            {canEdit && (
              <details open={Boolean(updateInfo.has_update)}>
                <summary style={{ fontSize: '12px', fontWeight: 600, color: 'var(--text-primary)', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <Stack size={16} style={{ color: 'var(--accent-text)' }} />
                  Upgrade instructions
                </summary>

                <div style={{ display: 'flex', flexDirection: 'column', gap: '12px', marginTop: '12px' }}>
                  <div style={{
                    background: 'var(--surface-sunken)',
                    border: '1px solid var(--border)',
                    borderRadius: '8px',
                    padding: '8px 12px',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '8px'
                  }}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                      <span style={{ fontSize: '12px', color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: '4px' }}>
                        <TerminalWindow size={12} /> Docker Compose:
                      </span>
                      <button
                        type="button"
                        onClick={() => handleCopy(dockerCmd, 'docker')}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          gap: '4px',
                          fontSize: '12px',
                          background: copiedDocker ? 'rgba(var(--up-rgb), 0.15)' : 'rgba(var(--overlay-rgb), 0.06)',
                          color: copiedDocker ? 'var(--up)' : 'var(--text-primary)',
                          border: '1px solid',
                          borderColor: copiedDocker ? 'rgba(var(--up-rgb), 0.4)' : 'var(--border)',
                          borderRadius: '4px',
                          padding: '4px 8px',
                          cursor: 'pointer'
                        }}
                      >
                        {copiedDocker ? <Check size={12} /> : <Copy size={12} />}
                        {copiedDocker ? 'Copied' : 'Copy'}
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
                      {dockerCmd}
                    </code>
                  </div>

                  <div style={{
                    background: 'var(--surface-sunken)',
                    border: '1px solid var(--border)',
                    borderRadius: '8px',
                    padding: '8px 12px',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '8px'
                  }}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                      <span style={{ fontSize: '12px', color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: '4px' }}>
                        <TerminalWindow size={12} /> Linux installer:
                      </span>
                      <button
                        type="button"
                        onClick={() => handleCopy(installerCmd, 'installer')}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          gap: '4px',
                          fontSize: '12px',
                          background: copiedInstaller ? 'rgba(var(--up-rgb), 0.15)' : 'rgba(var(--overlay-rgb), 0.06)',
                          color: copiedInstaller ? 'var(--up)' : 'var(--text-primary)',
                          border: '1px solid',
                          borderColor: copiedInstaller ? 'rgba(var(--up-rgb), 0.4)' : 'var(--border)',
                          borderRadius: '4px',
                          padding: '4px 8px',
                          cursor: 'pointer'
                        }}
                      >
                        {copiedInstaller ? <Check size={12} /> : <Copy size={12} />}
                        {copiedInstaller ? 'Copied' : 'Copy'}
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
                      {installerCmd}
                    </code>
                  </div>
                </div>
              </details>
            )}
          </div>
        ) : null}
      </div>

      {/* Footer Actions */}
      <div style={{
        padding: '12px 20px',
        borderTop: '1px solid var(--border)',
        background: 'rgba(var(--overlay-rgb), 0.02)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        gap: '12px'
      }}>
        <button
          type="button"
          onClick={() => fetchUpdates(true)}
          disabled={loading}
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
            fontSize: '12px',
            background: 'rgba(var(--overlay-rgb), 0.06)',
            color: 'var(--text-primary)',
            border: '1px solid var(--border)',
            borderRadius: '8px',
            padding: '8px 12px',
            cursor: loading ? 'not-allowed' : 'pointer'
          }}
        >
          <ArrowsClockwise size={16} className={loading ? 'spin' : ''} />
          {loading ? 'Checking...' : 'Check Again'}
        </button>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          {updateInfo?.html_url && (
            <a
              href={updateInfo.html_url}
              target="_blank"
              rel="noopener noreferrer"
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: '4px',
                fontSize: '12px',
                color: 'var(--accent-text)',
                textDecoration: 'none',
                padding: '8px 12px',
                borderRadius: '8px'
              }}
            >
              Release Notes <ArrowSquareOut size={12} />
            </a>
          )}
          <button
            type="button"
            onClick={onClose}
            style={{
              fontSize: '12px',
              background: 'var(--accent)',
              color: 'var(--btn-primary-text)',
              fontWeight: 600,
              border: 'none',
              borderRadius: '8px',
              padding: '8px 16px',
              cursor: 'pointer'
            }}
          >
            Close
          </button>
        </div>
      </div>
    </Dialog>
  );
};

export default UpdateModal;
