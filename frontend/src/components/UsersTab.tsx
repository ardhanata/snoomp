import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Plus, X } from '@phosphor-icons/react';
import '../styles/incidents.css';
import { confirmAction } from './ConfirmDialog';
import Dialog from './Dialog';
import IconButton from './IconButton';
import { Access, request } from '../lib/api';
import { copyToClipboard } from '../utils/clipboard';
import { formatDateTime } from '../utils/time';

interface User {
  id: number;
  username: string;
  email: string | null;
  role: Role;
  is_active: boolean;
  password_temporary: boolean;
  last_login_at: string | null;
}
type Role = 'admin' | 'editor' | 'viewer';

interface Props extends Access {
  /** Username of the person who looks at this page. */
  self: string;
  onToast: (text: string, tone?: 'success' | 'error') => void;
}

const ROLES: Record<Role, { label: string; can: string }> = {
  viewer: { label: 'Viewer', can: 'Can see the data, but cannot change it.' },
  editor: { label: 'Editor', can: 'Can also change monitors, HCP connections, status pages, incidents and maintenance.' },
  admin: { label: 'Administrator', can: 'Can also change settings, credentials and users.' },
};

/** 16 characters that people do not mix up when they read them: no 0, O, 1, l or I. */
const makePassword = () => {
  const letters = 'abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ', digits = '23456789', all = letters + digits;
  for (;;) {
    // Bytes above the last full round are left out, so that each character has the same chance.
    const limit = 256 - (256 % all.length);
    const text = [...crypto.getRandomValues(new Uint8Array(64))].filter(b => b < limit).slice(0, 16).map(b => all[b % all.length]).join('');
    if (text.length === 16 && /[a-z]/i.test(text) && /\d/.test(text)) return text;
  }
};

const Editor = ({ user, onClose, onSaved, ...access }: Access & { user?: User; onClose: () => void; onSaved: (text: string) => void }) => {
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState(user?.email ?? '');
  const [role, setRole] = useState<Role>(user?.role ?? 'viewer');
  const [active, setActive] = useState(user?.is_active ?? true);
  const [password, setPassword] = useState('');
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    event.stopPropagation(); // React hands it on to the form of Preferences
    setBusy(true); setError('');
    try {
      // Only what changed: the person can have changed their own email since this list loaded.
      if (user) await request(access, 'PUT', `/auth/users/${user.id}`, {
        ...(email !== (user.email ?? '') ? { email } : {}), ...(role !== user.role ? { role } : {}),
        ...(active !== user.is_active ? { is_active: active } : {}), ...(password ? { password } : {}),
      });
      else await request(access, 'POST', '/auth/register', { username: username.trim(), email, role, password });
      onSaved(user ? 'User saved' : 'User added');
    } catch (err: any) { setError(err.message); setBusy(false); }
  };
  const make = async () => {
    const made = makePassword();
    setPassword(made);
    setCopied(await copyToClipboard(made).then(ok => ok !== false, () => false));
  };

  return (
    <Dialog guardInput isOpen onClose={onClose} aria-labelledby="user-title" className="modal-content">
      <div className="modal-header">
        <h2 id="user-title" className="inc-dialog-title">{user ? `Edit ${user.username}` : 'Add user'}</h2>
        <IconButton icon={<X size={16} />} variant="neutral" size="sm" title="Close" aria-label="Close" onClick={onClose} />
      </div>
      <form onSubmit={save} autoComplete="off">
        {user ? null : <div className="form-group"><label htmlFor="user-name">Username</label><input id="user-name" required minLength={3} maxLength={50} spellCheck={false} autoComplete="off" value={username} onChange={e => setUsername(e.target.value)} /></div>}
        <div className="form-group">
          <label htmlFor="user-email">Email (optional)</label>
          <input id="user-email" type="email" maxLength={255} autoComplete="off" value={email} onChange={e => setEmail(e.target.value)} aria-describedby="user-email-hint" />
          <p id="user-email-hint" className="fleet-note">For password reset links.</p>
        </div>
        <div className="form-group">
          <label htmlFor="user-role">Role</label>
          <select id="user-role" value={role} onChange={e => setRole(e.target.value as Role)} aria-describedby="user-role-hint">
            {(Object.keys(ROLES) as Role[]).map(r => <option key={r} value={r}>{ROLES[r].label}</option>)}
          </select>
          <p id="user-role-hint" className="fleet-note">{ROLES[role].can}</p>
        </div>
        <div className="form-group">
          <label htmlFor="user-password">{user ? 'New temporary password (optional)' : 'Temporary password'}</label>
          <div className="credential-test">
            <input id="user-password" required={!user} minLength={8} maxLength={128} spellCheck={false} autoComplete="off" value={password} onChange={e => { setPassword(e.target.value); setCopied(false); }} aria-describedby="user-password-hint" />
            <button type="button" className="secondary" onClick={make}>Generate</button>
          </div>
          <p id="user-password-hint" className="fleet-note" role="status">{copied ? 'Copied. ' : ''}The person must replace it at the next sign-in.</p>
        </div>
        {user ? <label className="inc-all user-active"><input type="checkbox" checked={active} onChange={e => setActive(e.target.checked)} />Can sign in</label> : null}
        {error ? <p className="inc-error" role="alert">{error}</p> : null}
        <div className="form-actions">
          <button type="button" className="secondary" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button>
        </div>
      </form>
    </Dialog>
  );
};

const UsersTab: React.FC<Props> = ({ apiUrl, token, self, onToast }) => {
  const [users, setUsers] = useState<User[] | null>(null);
  const [error, setError] = useState('');
  const [editing, setEditing] = useState<User | 'new' | null>(null);
  const access = useMemo(() => ({ apiUrl, token }), [apiUrl, token]);
  const load = useCallback(async () => {
    try { setUsers(await request(access, 'GET', '/auth/users')); setError(''); } catch (err: any) { setError(err.message); }
  }, [access]);
  useEffect(() => { load(); }, [load]);

  const remove = async (user: User) => {
    if (!(await confirmAction({ title: `Delete ${user.username}?`, body: 'The entries in the change log stay. To stop the access for a time, edit the user and clear "Can sign in".', action: 'Delete user' }))) return;
    try { await request(access, 'DELETE', `/auth/users/${user.id}`); onToast('User deleted'); } catch (err: any) { onToast(err.message, 'error'); }
    load();
  };

  if (!users) return error ? <p className="inc-error" role="alert">The users did not load ({error}).</p> : <p className="fleet-empty" role="status">Loading the users…</p>;
  return (
    <>
      <div className="credential-head">
        <p>Give each person their own account. The change log then shows who did what.</p>
        <button type="button" className="primary" onClick={() => setEditing('new')}><Plus size={16} aria-hidden="true" />Add user</button>
      </div>
      <ul className="credential-list">
        {users.map(u => (
          <li key={u.id}>
            <div className="inc-what">
              <strong>{u.username}{u.username === self ? ' (you)' : ''}</strong>
              <small>{ROLES[u.role]?.label ?? u.role}{u.email ? `, ${u.email}` : ''}</small>
              <small>{u.last_login_at ? `Last sign-in ${formatDateTime(u.last_login_at)}` : 'No sign-in recorded'}</small>
              {u.is_active ? null : <small className="tone-down">Cannot sign in</small>}
              {u.is_active && u.password_temporary ? <small className="tone-warn">Has a temporary password</small> : null}
            </div>
            {u.username === self ? null : (
              <div className="inc-actions">
                <button type="button" className="secondary" aria-label={`Edit ${u.username}`} onClick={() => setEditing(u)}>Edit</button>
                <button type="button" className="secondary" aria-label={`Delete ${u.username}`} onClick={() => remove(u)}>Delete</button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {/* Out of the form of Preferences: a form in a form does not work. */}
      {editing ? createPortal(<Editor {...access} user={editing === 'new' ? undefined : editing} onClose={() => setEditing(null)} onSaved={text => { setEditing(null); onToast(text); load(); }} />, document.body) : null}
    </>
  );
};

export default UsersTab;
