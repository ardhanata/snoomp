import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { CheckCircle, Plus, X, XCircle } from '@phosphor-icons/react';
import '../styles/incidents.css';
import { confirmAction } from './ConfirmDialog';
import Dialog from './Dialog';
import IconButton from './IconButton';
import { Access, request } from '../lib/api';
import { permits, SharedCredential } from '../lib/credentials';
import { plural } from '../utils/plural';
import { formatDateTime } from '../utils/time';

interface Props extends Access {
  monitors: any[];
  onToast: (text: string, tone?: 'success' | 'error') => void;
}

const KIND_LABEL: Record<SharedCredential['kind'], string> = { ssh: 'SSH', snmp: 'SNMP', winrm: 'Windows (WinRM)' };
const HIDDEN = 'Saved. Type to replace it';

/** A request to the credentials of the server. */
const send = (access: Access, method: string, path: string, body?: unknown) => request(access, method, `/credentials${path}`, body);

/* ── Add or edit ──────────────────────────────────────────────────────── */
const Editor = ({ item, monitors, onClose, onSaved, ...access }: Omit<Props, 'onToast'> & { item?: SharedCredential; onClose: () => void; onSaved: (text: string) => void }) => {
  const [kind, setKind] = useState<'ssh' | 'snmp' | 'winrm'>(item?.kind ?? 'ssh');
  const [form, setForm] = useState({ name: item?.name ?? '', username: item?.username ?? '', password: '', private_key: '', community: '' });
  const [hosts, setHosts] = useState((item?.allowed_hosts ?? []).join('\n'));
  const [testOn, setTestOn] = useState('');
  const [tested, setTested] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState<'' | 'test' | 'save'>('');
  const [error, setError] = useState('');

  const field = (key: keyof typeof form) => ({
    id: `credential-${key}`, value: form[key],
    onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => { setForm(f => ({ ...f, [key]: e.target.value })); setTested(null); },
  });
  const stored = (key: string) => (item?.secrets.includes(key) ? HIDDEN : undefined);
  const rules = hosts.split(/[\n,]+/).map(h => h.trim()).filter(Boolean);
  const candidates = monitors.filter(m => m.type === kind && permits(rules, m.host)).sort((a, b) => a.name.localeCompare(b.name));
  const target = candidates.some(m => m.id === testOn) ? testOn : (candidates.find(m => m.credential_id && m.credential_id === item?.id) ?? candidates[0])?.id ?? '';
  const values = { ...form, kind, allowed_hosts: rules };

  const test = async () => {
    setBusy('test'); setTested(null); setError('');
    try {
      const result = await send(access, 'POST', '/test', { ...values, name: form.name || 'Test', id: item?.id, target_id: target });
      setTested({ ok: result.ok, text: result.ok ? 'Signed in' : result.error || 'The sign-in failed' });
    } catch (err: any) { setError(err.message); }
    setBusy('');
  };
  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    event.stopPropagation(); // React hands it on to the form of Preferences
    setBusy('save'); setError('');
    try {
      await send(access, item ? 'PUT' : 'POST', item ? `/${item.id}` : '', values);
      onSaved(item && item.monitors ? `Credential saved for ${plural(item.monitors, 'monitor')}` : 'Credential saved');
    } catch (err: any) { setError(err.message); setBusy(''); }
  };

  return (
    <Dialog guardInput isOpen onClose={onClose} aria-labelledby="credential-title" className="modal-content">
      <div className="modal-header">
        <h2 id="credential-title" className="inc-dialog-title">{item ? 'Edit credential' : 'Add credential'}</h2>
        <IconButton icon={<X size={16} />} variant="neutral" size="sm" title="Close" aria-label="Close" onClick={onClose} />
      </div>
      <form onSubmit={save} autoComplete="off">
        <div className="form-row">
          <div className="form-group"><label htmlFor="credential-name">Name</label><input {...field('name')} required maxLength={100} /></div>
          <div className="form-group">
            <label htmlFor="credential-kind">For</label>
            <select id="credential-kind" value={kind} disabled={Boolean(item)} onChange={e => setKind(e.target.value as 'ssh' | 'snmp' | 'winrm')}>
              <option value="ssh">SSH monitors</option><option value="snmp">SNMP monitors</option><option value="winrm">Windows (WinRM) monitors</option>
            </select>
          </div>
        </div>
        {kind === 'ssh' ? (
          <>
            <div className="form-row">
              <div className="form-group"><label htmlFor="credential-username">Username</label><input {...field('username')} required spellCheck={false} autoComplete="off" /></div>
              <div className="form-group"><label htmlFor="credential-password">Password</label><input {...field('password')} type="password" autoComplete="new-password" placeholder={stored('password')} /></div>
            </div>
            <div className="form-group">
              <label htmlFor="credential-private_key">Private key</label>
              <textarea {...field('private_key')} rows={3} spellCheck={false} placeholder={stored('private_key') ?? '-----BEGIN OPENSSH PRIVATE KEY-----'} className="credential-key" />
            </div>
          </>
        ) : kind === 'winrm' ? (
          <div className="form-row">
            <div className="form-group"><label htmlFor="credential-username">Username</label><input {...field('username')} required spellCheck={false} autoComplete="off" /></div>
            <div className="form-group"><label htmlFor="credential-password">Password</label><input {...field('password')} type="password" autoComplete="new-password" placeholder={stored('password')} /></div>
          </div>
        ) : (
          <div className="form-group"><label htmlFor="credential-community">Community string</label><input {...field('community')} type="password" autoComplete="new-password" placeholder={stored('community')} /></div>
        )}
        <div className="form-group">
          <label htmlFor="credential-hosts">Permitted addresses</label>
          <textarea id="credential-hosts" rows={3} required spellCheck={false} value={hosts} onChange={e => { setHosts(e.target.value); setTested(null); }} placeholder={'10.100.0.0/16\nserver1.kemenkeu.go.id'} aria-describedby="credential-hosts-hint" className="credential-key" />
          <p id="credential-hosts-hint" className="fleet-note">One address, network or host name on each line. Snoomp sends the credential to no other address.</p>
        </div>
        {candidates.length ? (
          <div className="form-group">
            <label htmlFor="credential-test">Test on a monitor</label>
            <div className="credential-test">
              <select id="credential-test" value={target} onChange={e => { setTestOn(e.target.value); setTested(null); }}>{candidates.map(m => <option key={m.id} value={m.id}>{m.name}</option>)}</select>
              <button type="button" className="secondary" onClick={test} disabled={busy !== ''}>{busy === 'test' ? 'Testing…' : 'Test'}</button>
            </div>
            <p className="credential-result" role="status">{tested ? <>{tested.ok ? <CheckCircle size={16} weight="fill" className="tone-up" aria-hidden="true" /> : <XCircle size={16} weight="fill" className="tone-down" aria-hidden="true" />}{tested.text}</> : null}</p>
          </div>
        ) : null}
        {error ? <p className="inc-error" role="alert">{error}</p> : null}
        <div className="form-actions">
          <button type="button" className="secondary" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={busy !== ''}>{busy === 'save' ? 'Saving…' : 'Save'}</button>
        </div>
      </form>
    </Dialog>
  );
};

/* ── Change existing monitors to a credential ─────────────────────────── */
const Assign = ({ item, monitors, onClose, onSaved, ...access }: Omit<Props, 'onToast'> & { item: SharedCredential; onClose: () => void; onSaved: (text: string) => void }) => {
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [search, setSearch] = useState('');
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const others = monitors.filter(m => m.type === item.kind && m.credential_id !== item.id);
  const permitted = others.filter(m => permits(item.allowed_hosts, m.host));
  const text = search.trim().toLowerCase();
  const shown = permitted
    .filter(m => !text || [m.name, m.host, m.config_json?.username, ...(m.tags ?? [])].some(v => String(v ?? '').toLowerCase().includes(text)))
    .sort((a, b) => a.name.localeCompare(b.name));
  const toggle = (ids: string[], on: boolean) => setSelected(old => { const next = new Set(old); ids.forEach(id => (on ? next.add(id) : next.delete(id))); return next; });

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    event.stopPropagation(); // React hands it on to the form of Preferences
    setSaving(true);
    try {
      await send(access, 'POST', `/${item.id}/monitors`, { target_ids: [...selected] });
      onSaved(`${plural(selected.size, 'monitor')} changed`);
    } catch (err: any) { setError(err.message); setSaving(false); }
  };
  return (
    <Dialog guardInput isOpen onClose={onClose} aria-labelledby="assign-title" className="modal-content">
      <div className="modal-header">
        <h2 id="assign-title" className="inc-dialog-title">Use {item.name}</h2>
        <IconButton icon={<X size={16} />} variant="neutral" size="sm" title="Close" aria-label="Close" onClick={onClose} />
      </div>
      <form onSubmit={save}>
        <p className="inc-dialog-facts">{item.kind === 'ssh' ? 'Snoomp deletes the username, password and key that each monitor has now.' : item.kind === 'winrm' ? 'Snoomp deletes the username and password that each monitor has now.' : 'Snoomp deletes the community string that each monitor has now.'}</p>
        <fieldset className="inc-picker">
          <legend>Monitors <span>{selected.size} selected</span></legend>
          <div className="inc-picker-head">
            <input type="search" aria-label="Search monitors" placeholder="Name, address, username or tag" value={search} onChange={e => setSearch(e.target.value)} />
            <label className="inc-all"><input type="checkbox" checked={shown.length > 0 && shown.every(m => selected.has(m.id))} disabled={!shown.length} onChange={e => toggle(shown.map(m => m.id), e.target.checked)} />All {shown.length}</label>
          </div>
          <ul>
            {shown.map(m => <li key={m.id}><label><input type="checkbox" checked={selected.has(m.id)} onChange={e => toggle([m.id], e.target.checked)} /><span>{m.name}</span><small>{m.config_json?.username ? `${m.config_json.username}, ` : ''}{m.host}</small></label></li>)}
            {shown.length ? null : <li className="fleet-empty">{permitted.length ? 'No monitors match.' : `All ${KIND_LABEL[item.kind]} monitors at the permitted addresses use it.`}</li>}
          </ul>
        </fieldset>
        {others.length > permitted.length ? <p className="inc-dialog-facts">{plural(others.length - permitted.length, 'more monitor')} at addresses that are not permitted.</p> : null}
        {error ? <p className="inc-error" role="alert">{error}</p> : null}
        <div className="form-actions">
          <button type="button" className="secondary" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={!selected.size || saving}>{saving ? 'Saving…' : `Change ${plural(selected.size, 'monitor')}`}</button>
        </div>
      </form>
    </Dialog>
  );
};

/* ── The section ──────────────────────────────────────────────────────── */
const CredentialsTab: React.FC<Props> = ({ apiUrl, token, monitors, onToast }) => {
  const [items, setItems] = useState<SharedCredential[] | null>(null);
  const [error, setError] = useState('');
  const [editing, setEditing] = useState<SharedCredential | 'new' | null>(null);
  const [assigning, setAssigning] = useState<SharedCredential | null>(null);
  const access = useMemo(() => ({ apiUrl, token }), [apiUrl, token]);
  const load = useCallback(async () => {
    try { setItems(await send(access, 'GET', '')); setError(''); } catch (err: any) { setError(err.message); }
  }, [access]);
  useEffect(() => { load(); }, [load]);

  const own = monitors.filter(m => (m.type === 'ssh' || m.type === 'snmp' || m.type === 'winrm') && !m.credential_id).length;
  const saved = (text: string) => { setEditing(null); setAssigning(null); onToast(text); load(); };
  const remove = async (item: SharedCredential) => {
    if (!(await confirmAction({ title: `Delete "${item.name}"?`, body: 'You cannot get the credential back.', action: 'Delete credential' }))) return;
    try { await send(access, 'DELETE', `/${item.id}`); onToast('Credential deleted'); } catch (err: any) { onToast(err.message, 'error'); }
    load();
  };
  if (!items) return error ? <p className="inc-error" role="alert">The credentials did not load ({error}).</p> : <p className="fleet-empty" role="status">Loading the credentials…</p>;
  return (
    <>
      <div className="credential-head">
        <p>One credential for many monitors: change the password here once. {own ? `${plural(own, 'SSH, SNMP, or WinRM monitor')} still ${own === 1 ? 'has its' : 'have their'} own.` : ''}</p>
        <button type="button" className="primary" onClick={() => setEditing('new')}><Plus size={16} aria-hidden="true" />Add credential</button>
      </div>
      {items.length ? (
        <ul className="credential-list">
          {items.map(c => (
            <li key={c.id}>
              <div className="inc-what">
                <strong>{c.name}</strong>
                <small>{KIND_LABEL[c.kind]}{c.username ? `, ${c.username}` : ''}, {plural(c.monitors, 'monitor')}</small>
                <small title={c.allowed_hosts.join(', ')}>Permitted: {c.allowed_hosts.slice(0, 3).join(', ')}{c.allowed_hosts.length > 3 ? ` and ${c.allowed_hosts.length - 3} more` : ''}</small>
                <small>Changed {formatDateTime(c.updated_at)}{c.updated_by ? ` by ${c.updated_by}` : ''}</small>
              </div>
              <div className="inc-actions">
                <button type="button" className="secondary" onClick={() => setAssigning(c)}>Use for monitors</button>
                <button type="button" className="secondary" onClick={() => setEditing(c)}>Edit</button>
                <button type="button" className="secondary" onClick={() => remove(c)} disabled={c.monitors > 0} title={c.monitors ? 'Monitors use this credential' : undefined}>Delete</button>
              </div>
            </li>
          ))}
        </ul>
      ) : <p className="fleet-empty">No shared credentials.</p>}
      {/* Out of the form of Preferences: a form in a form does not work. */}
      {createPortal(
        <>
          {editing ? <Editor {...access} monitors={monitors} item={editing === 'new' ? undefined : editing} onClose={() => setEditing(null)} onSaved={saved} /> : null}
          {assigning ? <Assign {...access} monitors={monitors} item={assigning} onClose={() => setAssigning(null)} onSaved={saved} /> : null}
        </>, document.body)}
    </>
  );
};

export default CredentialsTab;
