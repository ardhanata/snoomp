import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { X } from '@phosphor-icons/react';
import '../styles/incidents.css';
import Dialog from './Dialog';
import IconButton from './IconButton';
import { plural } from '../utils/plural';
import { systemOf } from '../utils/tags';

export interface MaintenanceItem {
  id: number;
  reason: string;
  target_ids: string[];
  starts_at: string;
  ends_at: string;
  state: 'planned' | 'active' | 'ended';
  created_by: string;
  late: boolean;
  late_reason: string | null;
}

const auth = (token: string | null): Record<string, string> => (token ? { Authorization: `Bearer ${token}` } : {});

export function useMaintenance(apiUrl: string, token: string | null, version: number) {
  const [items, setItems] = useState<MaintenanceItem[] | null>(null);
  const [error, setError] = useState('');
  const load = useCallback(async () => {
    try {
      const res = await fetch(`${apiUrl}/api/maintenance`, { headers: auth(token) });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setItems(await res.json());
      setError('');
    } catch (err: any) {
      setError(err.message);
    }
  }, [apiUrl, token]);
  useEffect(() => {
    load();
    const timer = setInterval(() => { if (!document.hidden) load(); }, 60_000);
    return () => clearInterval(timer);
  }, [load, version]);
  return { items, error, reload: load };
}

/** What a date field wants: the local time, without a zone. */
const toField = (date: Date) => new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);

export const MaintenanceDialog: React.FC<{
  item?: MaintenanceItem; targets: string[]; monitors: any[]; token: string | null; apiUrl: string; isAdmin: boolean; onClose: () => void; onSaved: () => void;
}> = ({ item, targets, monitors, token, apiUrl, isAdmin, onClose, onSaved }) => {
  const active = item?.state === 'active';
  const [reason, setReason] = useState(item?.reason ?? '');
  const [start, setStart] = useState(() => (item ? toField(new Date(item.starts_at)) : ''));
  const [end, setEnd] = useState(() => (item ? toField(new Date(item.ends_at)) : ''));
  const [lateReason, setLateReason] = useState('');
  const [selected, setSelected] = useState<Set<string>>(new Set(targets));
  const [search, setSearch] = useState('');
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  const late = !item && start !== '' && new Date(start).getTime() < Date.now() - 2 * 60_000;
  const shown = useMemo(() => {
    const text = search.trim().toLowerCase();
    return monitors
      .filter(m => !text || [m.name, m.host, ...(m.tags ?? [])].some(v => String(v ?? '').toLowerCase().includes(text)))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [monitors, search]);
  const allShown = shown.length > 0 && shown.every(m => selected.has(m.id));
  const toggle = (ids: string[], on: boolean) => setSelected(old => { const next = new Set(old); ids.forEach(id => (on ? next.add(id) : next.delete(id))); return next; });

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (new Date(end) <= new Date(start)) { setError('The end must be after the start.'); return; }
    if (!selected.size) { setError('Select at least one monitor.'); return; }
    if (late && !isAdmin) { setError('The start is in the past. Only an administrator can add maintenance that has started.'); return; }
    setSaving(true);
    try {
      const res = await fetch(`${apiUrl}/api/maintenance${item ? `/${item.id}` : ''}`, {
        method: item ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json', ...auth(token) },
        body: JSON.stringify({ reason, starts_at: new Date(start).toISOString(), ends_at: new Date(end).toISOString(), target_ids: [...selected], ...(late ? { late_reason: lateReason } : {}) }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        throw new Error(typeof body?.detail === 'string' ? body.detail : body?.detail?.[0]?.msg ?? `HTTP ${res.status}`);
      }
      onSaved();
    } catch (err: any) {
      setError(err.message);
      setSaving(false);
    }
  };

  return (
    <Dialog guardInput isOpen onClose={onClose} aria-labelledby="maintenance-title" className="modal-content" style={{ width: '640px' }}>
      <div className="modal-header">
        <h2 id="maintenance-title" className="inc-dialog-title">{active ? 'Change the end' : item ? 'Edit maintenance' : 'Plan maintenance'}</h2>
        <IconButton icon={<X size={16} />} variant="neutral" size="sm" title="Close" aria-label="Close" onClick={onClose} />
      </div>
      <form onSubmit={save}>
        <p className="inc-dialog-facts">{active ? item?.reason : 'Checks in this time do not count for the SLA, and problems send no alerts.'}</p>
        {active ? null : (
          <div className="form-group">
            <label htmlFor="maintenance-reason">Work</label>
            <input id="maintenance-reason" required minLength={3} maxLength={200} value={reason} onChange={e => setReason(e.target.value)} aria-describedby="maintenance-reason-hint" />
            <p id="maintenance-reason-hint" className="fleet-note">Public status pages show this text.</p>
          </div>
        )}
        <div className="form-row">
          {active ? null : (
            <div className="form-group">
              <label htmlFor="maintenance-start">Start</label>
              <input id="maintenance-start" type="datetime-local" required value={start} onChange={e => setStart(e.target.value)} />
            </div>
          )}
          <div className="form-group">
            <label htmlFor="maintenance-end">End</label>
            <input id="maintenance-end" type="datetime-local" required min={start || undefined} value={end} onChange={e => setEnd(e.target.value)} />
          </div>
        </div>
        {late ? (
          isAdmin ? (
            <div className="form-group">
              <label htmlFor="maintenance-late">Why it was not planned before the start</label>
              <input id="maintenance-late" required minLength={3} maxLength={300} value={lateReason} onChange={e => setLateReason(e.target.value)} />
              <p className="fleet-note">Snoomp records this with your name, and corrects the availability.</p>
            </div>
          ) : <p className="inc-error" role="alert">The start is in the past. Only an administrator can add maintenance that has started.</p>
        ) : null}
        {active ? null : (
          <fieldset className="inc-picker">
            <legend>Monitors <span>{selected.size} selected</span></legend>
            <div className="inc-picker-head">
              <input type="search" aria-label="Search monitors" placeholder="Name, address or tag" value={search} onChange={e => setSearch(e.target.value)} />
              <label className="inc-all"><input type="checkbox" checked={allShown} disabled={!shown.length} onChange={e => toggle(shown.map(m => m.id), e.target.checked)} />All {shown.length}</label>
            </div>
            <ul>
              {shown.map(m => (
                <li key={m.id}><label><input type="checkbox" checked={selected.has(m.id)} onChange={e => toggle([m.id], e.target.checked)} /><span>{m.name}</span><small>{systemOf(m.tags) ?? ''}</small></label></li>
              ))}
              {shown.length ? null : <li className="fleet-empty">No monitors match.</li>}
            </ul>
          </fieldset>
        )}
        {error ? <p className="inc-error" role="alert">{error}</p> : null}
        <div className="form-actions">
          <button type="button" className="secondary" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={saving || (late && !isAdmin)}>{saving ? 'Saving…' : active ? 'Save' : `Save for ${plural(selected.size, 'monitor')}`}</button>
        </div>
      </form>
    </Dialog>
  );
};
