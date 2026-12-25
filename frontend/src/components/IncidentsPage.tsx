import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { CheckCircle, MagnifyingGlass, PencilSimple, Plus, Warning, Wrench, X, XCircle } from '@phosphor-icons/react';
import '../styles/fleet.css';
import '../styles/incidents.css';
import { confirmAction } from './ConfirmDialog';
import Dialog from './Dialog';
import IconButton from './IconButton';
import { MaintenanceDialog, useMaintenance } from './MaintenanceDialog';
import type { MaintenanceItem } from './MaintenanceDialog';
import { causeOf, Finding } from '../lib/findings';
import { plural } from '../utils/plural';
import { formatDateTime, formatDuration, formatMoment } from '../utils/time';
import { setUrlParams, useUrlParam } from '../utils/urlState';

export interface Incident {
  id: number;
  target_id: string;
  name: string;
  host: string;
  exists: boolean;
  system: string;
  status: string;
  started_at: string;
  ended_at: string | null;
  planned: boolean;
  cause: string | null;
  finding: Finding | null;
  note: string | null;
  owner: string | null;
  updated_by: string | null;
  updated_at: string | null;
}
interface Found { total: number; open: number; unexplained: number; matching: number; page: number; items: Incident[] }

interface IncidentsPageProps {
  monitors: any[];
  token: string | null;
  apiUrl: string;
  role: string;
  onOpenMonitor: (monitor: any) => void;
  onToast: (text: string, tone?: 'success' | 'error') => void;
}

/** The same list as in the server (models/incident.py). */
export const CAUSES = ['Network', 'Server', 'Storage', 'Database', 'Application', 'Power', 'Change or release', 'External service', 'False alarm', 'Other'];
const PERIODS: [string, string][] = [['24', '24 h'], ['168', '7 days'], ['720', '30 days'], ['2160', '90 days']];
/** Problems this close together often have one cause. */
const TOGETHER_MS = 5 * 60_000;

const headers = (token: string | null) => ({ 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) });
const detailOf = async (res: Response) => {
  const body = await res.json().catch(() => null);
  return typeof body?.detail === 'string' ? body.detail : `HTTP ${res.status}`;
};
const lengthOf = (i: Incident) => (i.ended_at ? new Date(i.ended_at).getTime() : Date.now()) - new Date(i.started_at).getTime();
const labelOf = (status: string) => (status === 'down' ? 'Down' : status === 'critical' ? 'Critical' : 'Warning');

export const IncidentIcon = ({ status }: { status: string }) => (
  status === 'down' || status === 'critical'
    ? <XCircle size={20} weight="fill" className="tone-down" aria-hidden="true" />
    : <Warning size={20} weight="fill" className="tone-warn" aria-hidden="true" />
);

/* ── Cause, note and owner ────────────────────────────────────────────── */
const Explain = ({ incidents, token, apiUrl, onClose, onSaved }: {
  incidents: Incident[]; token: string | null; apiUrl: string; onClose: () => void; onSaved: (text: string) => void;
}) => {
  const [people, setPeople] = useState<string[]>([]);
  // A value that all of them share is shown. Fields that nobody changes are not sent, so they stay different.
  const shared = (key: 'cause' | 'note' | 'owner') => (incidents.every(i => i[key] === incidents[0][key]) ? incidents[0][key] ?? '' : '');
  // Incidents that Snoomp explains in the same way need only a Save to confirm it.
  const suggested = incidents.every(i => !i.cause && i.finding?.cause === incidents[0].finding?.cause) ? incidents[0].finding?.cause ?? '' : '';
  const [draft, setDraft] = useState<Partial<Record<'cause' | 'note' | 'owner', string>>>(suggested ? { cause: suggested } : {});
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const value = (key: 'cause' | 'note' | 'owner') => draft[key] ?? shared(key);
  const field = (key: 'cause' | 'note' | 'owner') => ({
    id: `incident-${key}`, value: value(key),
    onChange: (e: React.ChangeEvent<HTMLSelectElement | HTMLTextAreaElement>) => setDraft(d => ({ ...d, [key]: e.target.value })),
  });

  useEffect(() => {
    fetch(`${apiUrl}/api/incidents/people`, { headers: headers(token) }).then(r => (r.ok ? r.json() : [])).then(setPeople).catch(() => { /* the current owner stays in the list */ });
  }, [apiUrl, token]);

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!Object.keys(draft).length) { onClose(); return; }
    setSaving(true);
    try {
      const res = await fetch(`${apiUrl}/api/incidents`, { method: 'PUT', headers: headers(token), body: JSON.stringify({ ids: incidents.map(i => i.id), ...draft }) });
      if (!res.ok) throw new Error(await detailOf(res));
      onSaved(`${plural(incidents.length, 'incident')} saved`);
    } catch (err: any) {
      setError(err.message);
      setSaving(false);
    }
  };
  const one = incidents.length === 1 ? incidents[0] : null;
  const owners = [...new Set([...people, value('owner')].filter(Boolean))];
  return (
    <Dialog guardInput isOpen onClose={onClose} aria-labelledby="explain-title" className="modal-content">
      <div className="modal-header">
        <h2 id="explain-title" className="inc-dialog-title">{one ? one.name : plural(incidents.length, 'incident')}</h2>
        <IconButton icon={<X size={16} />} variant="neutral" size="sm" title="Close" aria-label="Close" onClick={onClose} />
      </div>
      <form onSubmit={save}>
        {one ? <p className="inc-dialog-facts">{labelOf(one.status)} from {formatDateTime(one.started_at)}, {one.ended_at ? `for ${formatDuration(lengthOf(one))}` : 'still open'}</p>
          : <p className="inc-dialog-facts">Your changes apply to all of them. Fields that you do not change stay as they are.</p>}
        {one?.finding ? <p className="inc-finding"><strong>Snoomp found</strong> {one.finding.text}</p> : null}
        <div className="form-row">
          <div className="form-group">
            <label htmlFor="incident-cause">Cause</label>
            <select {...field('cause')}><option value="">Not recorded</option>{CAUSES.map(c => <option key={c}>{c}</option>)}</select>
            {suggested && value('cause') === suggested ? <p className="fleet-note">Suggested by Snoomp. Save to confirm it.</p> : null}
          </div>
          <div className="form-group">
            <label htmlFor="incident-owner">Owner</label>
            <select {...field('owner')}><option value="">Nobody</option>{owners.map(p => <option key={p}>{p}</option>)}</select>
          </div>
        </div>
        <div className="form-group">
          <label htmlFor="incident-note">Note</label>
          <textarea {...field('note')} rows={4} maxLength={2000} placeholder="What happened, and what fixed it" />
        </div>
        {one?.updated_by ? <p className="fleet-note">Last changed by {one.updated_by}, {formatDateTime(one.updated_at as string)}</p> : null}
        {error ? <p className="inc-error" role="alert">{error}</p> : null}
        <div className="form-actions">
          <button type="button" className="secondary" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>
        </div>
      </form>
    </Dialog>
  );
};

/* ── The list ─────────────────────────────────────────────────────────── */
const Problems = ({ monitors, token, apiUrl, role, onOpenMonitor, onToast }: IncidentsPageProps) => {
  const asked = useUrlParam('incPeriod', '720');
  const hours = PERIODS.some(p => p[0] === asked) ? asked : '720';
  const kind = useUrlParam('incKind', 'all');
  const state = useUrlParam('incState', 'all');
  const explained = useUrlParam('incCause', 'all');
  const target = useUrlParam('incMonitor', '');
  const [typed, setTyped] = useState(() => new URLSearchParams(window.location.search).get('incSearch') ?? '');
  const [search, setSearch] = useState(typed);
  const [found, setFound] = useState<Found | null>(null);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [editing, setEditing] = useState<Incident[] | null>(null);
  const canEdit = role !== 'viewer';

  useEffect(() => {
    const timer = setTimeout(() => { setSearch(typed); setUrlParams({ incSearch: typed || null }, true); }, 300);
    return () => clearTimeout(timer);
  }, [typed]);

  const query = new URLSearchParams({ hours, kind, state, explained, q: search, ...(target ? { target_id: target } : {}) }).toString();
  const load = useCallback(async (offset: number, signal?: AbortSignal) => {
    try {
      const res = await fetch(`${apiUrl}/api/incidents?${query}&offset=${offset}`, { headers: headers(token), signal });
      if (!res.ok) throw new Error(await detailOf(res));
      const next: Found = await res.json();
      setFound(old => (offset && old ? { ...next, items: [...old.items, ...next.items.filter(i => !old.items.some(o => o.id === i.id))] } : next));
      setError('');
    } catch (err: any) {
      if (!signal?.aborted) setError(err.message);
    }
  }, [apiUrl, token, query]);

  // A longer list than one page is not refreshed: the reader would lose the place.
  const longer = Boolean(found && found.items.length > found.page);
  useEffect(() => {
    const abort = new AbortController();
    setSelected(new Set());
    load(0, abort.signal);
    return () => abort.abort();
  }, [load]);
  useEffect(() => {
    if (longer) return;
    const timer = setInterval(() => { if (!document.hidden) load(0); }, 60_000);
    return () => clearInterval(timer);
  }, [load, longer]);

  const items = found?.items ?? [];
  const together = useMemo(() => {
    const starts = items.map(i => new Date(i.started_at).getTime());
    return items.map((_, n) => items.filter((__, k) => Math.abs(starts[k] - starts[n]) <= TOGETHER_MS).map(i => i.id));
  }, [items]);
  const toggle = (id: number) => setSelected(old => { const next = new Set(old); if (!next.delete(id)) next.add(id); return next; });
  const chip = (param: string, current: string, id: string, label: string, off = 'all') => (
    <button key={id} type="button" className={`filter-chip ${current === id ? 'active' : ''}`} aria-pressed={current === id} onClick={() => setUrlParams({ [param]: current === id && id !== off ? null : id === off ? null : id }, true)}>{label}</button>
  );
  const targetName = target ? monitors.find(m => m.id === target)?.name ?? 'one monitor' : '';
  const chosen = items.filter(i => selected.has(i.id));

  return (
    <>
      <div className="inc-filters">
        <div className="inc-search">
          <MagnifyingGlass size={16} aria-hidden="true" />
          <input type="search" aria-label="Search incidents" placeholder="Monitor, note or owner" value={typed} onChange={e => setTyped(e.target.value)} />
        </div>
        <div className="fleet-chips" role="group" aria-label="Period">{PERIODS.map(([id, label]) => <button key={id} type="button" className={`filter-chip ${hours === id ? 'active' : ''}`} aria-pressed={hours === id} onClick={() => setUrlParams({ incPeriod: id === '720' ? null : id }, true)}>{label}</button>)}</div>
        <div className="fleet-chips" role="group" aria-label="Show only">
          {chip('incState', state, 'open', 'Open')}
          {chip('incKind', kind, 'down', 'Down')}
          {chip('incCause', explained, 'no', 'Not confirmed')}
        </div>
        {target ? <button type="button" className="filter-chip active" onClick={() => setUrlParams({ incMonitor: null }, true)}>{targetName}<X size={12} aria-label="Show all monitors" /></button> : null}
      </div>
      {error ? <p className="fleet-error" role="alert">The incidents did not load ({error}).</p> : null}
      {found ? (
        <section className="fleet-panel" aria-label="Incidents">
          <div className="fleet-panel-head">
            <p className="inc-facts"><strong>{plural(found.total, 'incident')}</strong> <span>{found.open} open</span> <span>{found.unexplained} not confirmed</span></p>
            {canEdit && items.length ? (
              <label className="inc-all"><input type="checkbox" checked={items.every(i => selected.has(i.id))} onChange={e => setSelected(new Set(e.target.checked ? items.map(i => i.id) : []))} />Select all {items.length}</label>
            ) : null}
          </div>
          {items.length ? (
            <ul className="inc-list">
              {items.map((i, n) => (
                <li key={i.id} className={`inc-row ${selected.has(i.id) ? 'is-selected' : ''} ${canEdit ? '' : 'is-read-only'}`}>
                  {canEdit ? <input type="checkbox" aria-label={`Select ${i.name}, ${formatMoment(i.started_at)}`} checked={selected.has(i.id)} onChange={() => toggle(i.id)} /> : null}
                  <IncidentIcon status={i.status} />
                  <div className="inc-what">
                    {i.exists ? <button type="button" className="name-link" onClick={() => onOpenMonitor(monitors.find(m => m.id === i.target_id) ?? { id: i.target_id, name: i.name })}>{i.name}</button> : <strong>{i.name}</strong>}
                    <small>{labelOf(i.status)}{i.system ? `, ${i.system}` : ''}{i.planned ? ', in planned maintenance' : ''}</small>
                  </div>
                  <div className="inc-when">
                    <span>{formatMoment(i.started_at)}</span>
                    <small>{i.ended_at ? formatDuration(lengthOf(i)) : <strong className="tone-down">Open, {formatDuration(lengthOf(i))}</strong>}</small>
                    {canEdit && together[n].length > 1 ? <button type="button" className="link-button" onClick={() => setSelected(new Set(together[n]))}>Select {together[n].length} at this time</button> : null}
                  </div>
                  <div className="inc-why">
                    <span>{causeOf(i)}{i.owner ? <small> {i.owner}</small> : null}</span>
                    {i.note || i.finding ? <p title={i.note ?? i.finding?.text}>{i.note ?? i.finding?.text}</p> : null}
                  </div>
                  {canEdit ? <IconButton icon={<PencilSimple size={16} />} variant="neutral" size="sm" title="Edit cause and owner" aria-label={`Edit cause and owner of ${i.name}`} onClick={() => setEditing([i])} /> : null}
                </li>
              ))}
            </ul>
          ) : <p className="fleet-empty">{found.total ? 'No incidents match these filters.' : 'No incidents in this period.'}</p>}
          {items.length < found.matching ? <button type="button" className="fleet-more" onClick={() => load(items.length)}>Show more ({found.matching - items.length} left)</button> : null}
        </section>
      ) : error ? null : <p className="fleet-empty" role="status">Loading the incidents…</p>}
      {chosen.length ? (
        <div className="inc-bar" role="region" aria-label="Selected incidents">
          <strong>{chosen.length} selected</strong>
          <button type="button" className="secondary" onClick={() => setSelected(new Set())}>Clear</button>
          <button type="button" className="primary" onClick={() => setEditing(chosen)}>Set cause</button>
        </div>
      ) : null}
      {editing ? <Explain incidents={editing} token={token} apiUrl={apiUrl} onClose={() => setEditing(null)} onSaved={text => { setEditing(null); setSelected(new Set()); onToast(text); load(0); }} /> : null}
    </>
  );
};

/* ── Maintenance ──────────────────────────────────────────────────────── */
const STATES: [MaintenanceItem['state'], string][] = [['active', 'Now'], ['planned', 'Planned'], ['ended', 'Ended in the last 90 days']];

const MaintenanceList = ({ monitors, token, apiUrl, role, onToast, edit, version }: IncidentsPageProps & { edit: (item: MaintenanceItem) => void; version: number }) => {
  const { items, error, reload } = useMaintenance(apiUrl, token, version);
  const names = useMemo(() => new Map(monitors.map(m => [m.id, m.name])), [monitors]);
  const send = async (method: string, path: string, done: string) => {
    try {
      const res = await fetch(`${apiUrl}/api/maintenance/${path}`, { method, headers: headers(token) });
      if (!res.ok) throw new Error(await detailOf(res));
      onToast(done);
    } catch (err: any) {
      onToast(err.message, 'error');
    }
    reload();
  };
  const end = async (m: MaintenanceItem) => {
    if (await confirmAction({ title: 'End this maintenance now?', body: 'Checks count again, and new problems send alerts.', action: 'End maintenance' })) send('POST', `${m.id}/end`, 'Maintenance ended');
  };
  const remove = async (m: MaintenanceItem) => {
    const [title, body, action] = m.state === 'planned'
      ? ['Cancel this maintenance?', 'The monitors stay in normal operation.', 'Cancel maintenance']
      : ['Delete this maintenance?', 'The checks in this time count again for the availability.', 'Delete maintenance'];
    if (await confirmAction({ title, body, action })) send('DELETE', `${m.id}`, m.state === 'planned' ? 'Maintenance canceled' : 'Maintenance deleted');
  };
  if (!items) return error ? <p className="fleet-error" role="alert">The maintenance did not load ({error}).</p> : <p className="fleet-empty" role="status">Loading the maintenance…</p>;
  if (!items.length) return <section className="fleet-panel"><h2>No planned maintenance</h2><p className="fleet-empty">Checks in planned maintenance do not count for the SLA and send no alerts.</p></section>;
  return (
    <>
      {STATES.map(([state, title]) => {
        const list = items.filter(m => m.state === state);
        if (state === 'planned') list.reverse();  // the next one first
        return list.length ? (
          <section key={state} className="fleet-panel" aria-labelledby={`maintenance-${state}`}>
            <h2 id={`maintenance-${state}`}>{title}</h2>
            <ul className="inc-list">
              {list.map(m => {
                const known = m.target_ids.map(id => names.get(id)).filter(Boolean) as string[];
                return (
                  <li key={m.id} className="inc-work">
                    <div className="inc-what">
                      <strong>{m.reason}</strong>
                      <small title={known.join(', ')}>{plural(m.target_ids.length, 'monitor')}{known.length ? `: ${known.slice(0, 3).join(', ')}${m.target_ids.length > 3 ? ` and ${m.target_ids.length - 3} more` : ''}` : ''}</small>
                      {m.late ? <small className="tone-warn">Added after the start by {m.created_by}: {m.late_reason}</small> : null}
                    </div>
                    <div className="inc-when">
                      <span>{formatMoment(m.starts_at)} to {formatMoment(m.ends_at)}</span>
                      <small>{formatDuration(new Date(m.ends_at).getTime() - new Date(m.starts_at).getTime())}{m.late ? '' : `, by ${m.created_by}`}</small>
                    </div>
                    <div className="inc-actions">
                      {role !== 'viewer' && state !== 'ended' ? <button type="button" className="secondary" onClick={() => edit(m)}>{state === 'active' ? 'Change end' : 'Edit'}</button> : null}
                      {role !== 'viewer' && state === 'active' ? <button type="button" className="secondary" onClick={() => end(m)}>End now</button> : null}
                      {(role !== 'viewer' && state === 'planned') || (role === 'admin' && state === 'ended') ? <button type="button" className="secondary" onClick={() => remove(m)}>{state === 'planned' ? 'Cancel' : 'Delete'}</button> : null}
                    </div>
                  </li>
                );
              })}
            </ul>
          </section>
        ) : null;
      })}
    </>
  );
};

/* ── The page ─────────────────────────────────────────────────────────── */
const IncidentsPage: React.FC<IncidentsPageProps> = props => {
  const tab = useUrlParam('incTab', 'incidents') === 'maintenance' ? 'maintenance' : 'incidents';
  /** "Plan maintenance" on the page of a monitor opens the form with that monitor. */
  const planFor = useUrlParam('incPlan', '');
  const [form, setForm] = useState<{ item?: MaintenanceItem; targets: string[] } | null>(null);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    if (!planFor) return;
    setForm({ targets: [planFor] });
    setUrlParams({ incPlan: null }, true);
  }, [planFor]);
  const show = (next: string) => setUrlParams({ incTab: next === 'incidents' ? null : next }, true);
  return (
    <div className="inc anim-fade-in">
      <header className="inc-head">
        <h1>Incidents</h1>
        <div className="inc-tabs" role="group" aria-label="Show">
          <button type="button" aria-pressed={tab === 'incidents'} onClick={() => show('incidents')}><XCircle size={16} aria-hidden="true" />Incidents</button>
          <button type="button" aria-pressed={tab === 'maintenance'} onClick={() => show('maintenance')}><Wrench size={16} aria-hidden="true" />Maintenance</button>
        </div>
        {props.role !== 'viewer' ? <button type="button" className="primary" onClick={() => setForm({ targets: [] })}><Plus size={16} aria-hidden="true" />Plan maintenance</button> : null}
      </header>
      {tab === 'incidents' ? <Problems {...props} /> : <MaintenanceList {...props} version={version} edit={item => setForm({ item, targets: item.target_ids })} />}
      {form ? (
        <MaintenanceDialog
          item={form.item} targets={form.targets} monitors={props.monitors} token={props.token} apiUrl={props.apiUrl} isAdmin={props.role === 'admin'}
          onClose={() => setForm(null)}
          onSaved={() => { setForm(null); setVersion(v => v + 1); show('maintenance'); props.onToast('Maintenance saved'); }}
        />
      ) : null}
    </div>
  );
};

/* ── On the page of one monitor ───────────────────────────────────────── */
export const MonitorIncidents: React.FC<{ monitorId: string; status: string; token: string | null; apiUrl: string; onShowAll: () => void }> = ({ monitorId, status, token, apiUrl, onShowAll }) => {
  const [found, setFound] = useState<Found | null>(null);
  // A change of status is what opens or ends an incident.
  useEffect(() => {
    const abort = new AbortController();
    fetch(`${apiUrl}/api/incidents?hours=2160&target_id=${encodeURIComponent(monitorId)}`, { headers: headers(token), signal: abort.signal })
      .then(r => (r.ok ? r.json() : null)).then(setFound).catch(() => { /* the panel stays as it is */ });
    return () => abort.abort();
  }, [monitorId, status, token, apiUrl]);
  if (!found) return null;
  return (
    <section className="fleet-panel" aria-labelledby="monitor-incidents">
      <div className="fleet-panel-head">
        <h2 id="monitor-incidents">Incidents in the last 90 days</h2>
        {found.total ? <button type="button" className="link-button" onClick={onShowAll}>Show all {found.total}</button> : null}
      </div>
      {found.items.length ? (
        <ul className="inc-list">
          {found.items.slice(0, 3).map(i => (
            <li key={i.id} className="inc-brief">
              <IncidentIcon status={i.status} />
              <span>{labelOf(i.status)}, {formatMoment(i.started_at)}</span>
              <span className="fleet-reason"><strong>{causeOf(i)}</strong>{i.note || i.finding ? `: ${i.note ?? i.finding?.text}` : ''}</span>
              <span className="fleet-number">{i.ended_at ? formatDuration(lengthOf(i)) : 'Open'}</span>
            </li>
          ))}
        </ul>
      ) : <p className="inc-none"><CheckCircle size={20} weight="fill" className="tone-up" aria-hidden="true" />No incidents</p>}
    </section>
  );
};

export default IncidentsPage;
