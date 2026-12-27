import React, { useEffect, useMemo, useRef, useState } from 'react';
import { DownloadSimple, MagnifyingGlass } from '@phosphor-icons/react';
import '../styles/incidents.css';
import { Access, request } from '../lib/api';
import { downloadPdf } from '../lib/downloadPdf';
import { formatDateTime } from '../utils/time';

interface Change { field: string; old?: unknown; new?: unknown; secret?: boolean }
interface Entry {
  id: number;
  at: string;
  actor: string;
  ip: string | null;
  action: string;
  type: string;
  object_id: string | null;
  name: string;
  changes: Change[];
}
interface Found { items: Entry[]; more: boolean; actors: string[]; kinds: string[] }

interface Props extends Access {
  monitors: any[];
  onOpenMonitor: (monitor: any) => void;
  onToast: (text: string, tone?: 'success' | 'error') => void;
}

const SHOWN = 3;

const text = (value: unknown): string => {
  if (value === null || value === undefined || value === '' || (Array.isArray(value) && !value.length)) return 'empty';
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  if (Array.isArray(value)) return value.map(item => (item && typeof item === 'object' ? JSON.stringify(item) : String(item))).join(', ');
  if (typeof value === 'object') {
    try {
      return JSON.stringify(value);
    } catch {
      return String(value);
    }
  }
  if (typeof value === 'string' && /^\d{4}-\d\d-\d\dT[\d:.]+Z$/i.test(value) && !Number.isNaN(Date.parse(value))) {
    return formatDateTime(value);
  }
  return String(value);
};

const Changes = ({ items }: { items: Change[] }) => {
  const [all, setAll] = useState(false);
  const shown = all ? items : items.slice(0, SHOWN);
  return (
    <div className="log-changes">
      {shown.map((c, i) => <p key={i}><span>{c.field}:</span> {c.secret ? '(hidden)' : 'old' in c ? <>{text(c.old)} → {text(c.new)}</> : text(c.new)}</p>)}
      {items.length > SHOWN ? <button type="button" className="link-button" aria-expanded={all} onClick={() => setAll(!all)}>{all ? 'Show less' : `Show ${items.length - SHOWN} more`}</button> : null}
    </div>
  );
};

const ChangeLogTab: React.FC<Props> = ({ apiUrl, token, monitors, onOpenMonitor, onToast }) => {
  const [typed, setTyped] = useState('');
  const [filters, setFilters] = useState({ q: '', actor: '', kind: '', since: '', until: '' });
  const [found, setFound] = useState<Found | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const access = useMemo(() => ({ apiUrl, token }), [apiUrl, token]);
  const query = useMemo(() => new URLSearchParams(Object.entries(filters).filter(([, v]) => v)).toString(), [filters]);
  const wanted = useRef('');

  useEffect(() => {
    const timer = setTimeout(() => setFilters(f => (f.q === typed.trim() ? f : { ...f, q: typed.trim() })), 300);
    return () => clearTimeout(timer);
  }, [typed]);

  const load = async (before?: number) => {
    wanted.current = query;
    setBusy(true);
    const params = new URLSearchParams(query);
    if (before) params.set('before', String(before));
    const qs = params.toString();
    try {
      const page: Found = await request(access, 'GET', qs ? `/audit?${qs}` : '/audit');
      if (wanted.current !== query) return;
      setFound(old => (before && old ? { ...page, items: [...old.items, ...page.items] } : page));
      setError('');
    } catch (err: any) { if (wanted.current === query) setError(err.message); }
    setBusy(false);
  };
  useEffect(() => { load(); }, [query, access]); // eslint-disable-line react-hooks/exhaustive-deps

  const download = async () => {
    const result = await downloadPdf(`${apiUrl}/api/audit/export${query ? `?${query}` : ''}`, token, 'snoomp-change-log.csv');
    if (result.ok) onToast('Change log downloaded'); else onToast(result.error ?? 'The change log did not download.', 'error');
  };
  const set = (key: keyof typeof filters) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setFilters(f => ({ ...f, [key]: e.target.value }));
  const monitorOf = (e: Entry) => (e.type === 'Monitor' ? monitors.find(m => m.id === e.object_id) : undefined);

  return (
    <>
      <div className="log-filters">
        <div className="inc-search">
          <MagnifyingGlass size={16} aria-hidden="true" />
          <input type="search" aria-label="Search the change log" placeholder="Name, value or address" value={typed} onChange={e => setTyped(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') e.preventDefault(); }} />
        </div>
        <select aria-label="User" value={filters.actor} onChange={set('actor')}><option value="">All users</option>{found?.actors.map(a => <option key={a}>{a}</option>)}</select>
        <select aria-label="Type" value={filters.kind} onChange={set('kind')}><option value="">All types</option>{found?.kinds.map(k => <option key={k}>{k}</option>)}</select>
        <label>From<input type="date" value={filters.since} max={filters.until || undefined} onChange={set('since')} /></label>
        <label>To<input type="date" value={filters.until} min={filters.since || undefined} onChange={set('until')} /></label>
        <button type="button" className="secondary" onClick={download} disabled={!found?.items.length}><DownloadSimple size={16} aria-hidden="true" />Download CSV</button>
      </div>
      {error ? <p className="inc-error" role="alert">The change log did not load ({error}).</p> : null}
      {found?.items.length ? (
        <ul className="log-list" aria-busy={busy}>
          {found.items.map(e => (
            <li key={e.id}>
              <div className="log-when">{formatDateTime(e.at)}<small>{e.ip}</small></div>
              <div className="inc-what">
                <p className={/failed|refused/.test(e.action) ? 'tone-warn' : undefined}>
                  <strong>{e.actor}</strong> {e.type === 'Session' ? e.action : <>{e.action} {/^[A-Z]{2}/.test(e.type) ? e.type : e.type.toLowerCase()} {monitorOf(e)
                    ? <button type="button" className="link-button" onClick={() => onOpenMonitor(monitorOf(e))}>{e.name}</button>
                    : e.type === e.name ? null : <strong>{e.name}</strong>}</>}
                </p>
                {e.changes.length ? <Changes items={e.changes} /> : null}
              </div>
            </li>
          ))}
        </ul>
      ) : found ? <p className="fleet-empty">{query ? 'No entries match these filters.' : 'No entries yet.'}</p> : error ? null : <p className="fleet-empty" role="status">Loading the change log…</p>}
      {found?.more ? <button type="button" className="fleet-more" disabled={busy} onClick={() => load(found.items[found.items.length - 1].id)}>Show more</button> : null}
      <p className="fleet-note log-note">Snoomp keeps entries for one year.</p>
    </>
  );
};

export default ChangeLogTab;
