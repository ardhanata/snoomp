import { useEffect, useState } from 'react';
import { CheckCircle, WarningCircle } from '@phosphor-icons/react';
import { formatDateTime } from '../utils/time';

interface BackupState {
  available: boolean;
  ok: boolean;
  last_at: string | null;
  size: number | null;
  count: number;
  error: string | null;
}

const size = (bytes: number) => (bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} GB` : `${(bytes / 1024 ** 2).toFixed(1)} MB`);

/** State of the daily database backup. Administrators only, as the server allows. */
export default function DatabaseBackup({ apiUrl, token }: { apiUrl: string; token: string | null }) {
  const [state, setState] = useState<BackupState | null>(null);

  useEffect(() => {
    let current = true;
    fetch(`${apiUrl}/api/backup/status`, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then(res => (res.ok ? res.json() : null))
      .then(data => { if (current) setState(data); })
      .catch(() => { /* the section stays hidden */ });
    return () => { current = false; };
  }, [apiUrl, token]);

  if (!state) return null;
  const Icon = state.ok ? CheckCircle : WarningCircle;
  const text = !state.available ? 'The daily backup is not installed on this server.'
    : state.last_at ? `Last backup: ${formatDateTime(state.last_at)}, ${size(state.size || 0)}. Backups on the server: ${state.count}.`
      : 'There is no backup yet.';

  return (
    <section className="backup-state" aria-labelledby="backup-state-title">
      <h2 id="backup-state-title">Daily database backup</h2>
      <p className="backup-state-line">
        <Icon size={20} weight="fill" aria-hidden="true" className={state.ok ? 'is-ok' : 'is-warn'} />
        <span>{text}</span>
      </p>
      {state.error ? <p className="backup-state-note">{state.error}</p> : null}
      <p className="backup-state-note">
        Every day at 01:00 WIB. It contains all data, with user accounts and history. Credentials are encrypted: to restore, you also need the key file of this server.
      </p>
    </section>
  );
}
