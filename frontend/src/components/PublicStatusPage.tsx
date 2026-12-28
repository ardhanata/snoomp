import React, { useCallback, useEffect, useRef, useState } from 'react';
import { CheckCircle, Warning, Wrench, XCircle } from '@phosphor-icons/react';
import '../styles/fleet.css';
import '../styles/status.css';
import { HistoryStrip, StripLegend } from './HistoryStrip';
import type { History } from './HistoryStrip';
import { SnoompLogo, SnoompLoader } from './SnoompLogo';
import { applyAppearanceTokens, isSafeLogoUrl } from '../lib/theme';
import { plural } from '../utils/plural';
import { systemOf } from '../utils/tags';
import { percent } from '../utils/percent';
import { asUtc, formatDate, formatDuration, formatMoment, formatTime, formatTimeWithSeconds } from '../utils/time';

const API_URL = import.meta.env.VITE_API_URL || (typeof window !== 'undefined' ? window.location.origin : '');
const REFRESH_MS = 30_000;
const DAY_MS = 86_400_000;
/** A new page starts with this many days, also if most of them have no data yet. */
const MIN_DAYS = 30;

type State = 'down' | 'degraded' | 'up' | 'maintenance' | 'unknown';
const LABEL: Record<State, string> = { down: 'Down', degraded: 'Degraded', up: 'Operational', maintenance: 'Maintenance', unknown: 'No data' };
const stateOf = (status: string): State => (
  status === 'up' || status === 'down' || status === 'maintenance' ? status : ['warning', 'degraded', 'critical'].includes(status) ? 'degraded' : 'unknown'
);

interface Branding {
  brand_name?: string;
  brand_logo?: string;
  accent_color?: string;
  theme_preset?: string;
}

interface Service { id: string; name: string; tags?: string[]; group?: string | null; status: string }
interface Outage { target_id: string; started_at: string; ended_at: string | null }
interface Work { id: number; reason: string; target_ids: string[]; starts_at: string; ends_at: string }
interface StatusData {
  page: { name: string; description?: string; logo_url?: string };
  branding?: Branding;
  monitors: Service[];
  history: { start: string; days: Record<string, History & { uptime: number | null }>; outage_days: number; outages: Outage[]; maintenance: Work[] };
}

/** Reads a public address again every 30 seconds. `missing` means that the page does not exist. */
function usePublic<T>(path: string) {
  const [data, setData] = useState<T | null>(null);
  const [problem, setProblem] = useState<'missing' | 'offline' | null>(null);
  const [updated, setUpdated] = useState<Date | null>(null);
  useEffect(() => {
    const abort = new AbortController();
    const load = async () => {
      try {
        const res = await fetch(`${API_URL}/api/status-pages/${path}`, { signal: abort.signal });
        if (res.status === 404) { setData(null); setProblem('missing'); return; }
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        setData(await res.json());
        setUpdated(new Date());
        setProblem(null);
      } catch {
        if (!abort.signal.aborted) setProblem('offline');
      }
    };
    load();
    const timer = setInterval(load, REFRESH_MS);
    return () => { abort.abort(); clearInterval(timer); };
  }, [path]);
  return { data, problem, updated };
}

const StateIcon = ({ state, size = 20 }: { state: State; size?: number }) => (
  state === 'down' ? <XCircle size={size} weight="fill" className="tone-down" aria-hidden="true" />
    : state === 'up' ? <CheckCircle size={size} weight="fill" className="tone-up" aria-hidden="true" />
      : state === 'maintenance' ? <Wrench size={size} weight="fill" className="tone-work" aria-hidden="true" />
      : <Warning size={size} weight="fill" className={state === 'degraded' ? 'tone-warn' : 'tone-muted'} aria-hidden="true" />
);

const summary = (total: number, down: number, degraded: number): [State, string] => {
  if (!total) return ['unknown', 'This page has no services'];
  if (down) return ['down', down === total && total > 1 ? 'All services are down' : `${plural(down, 'service')} ${down === 1 ? 'is' : 'are'} down`];
  if (degraded) return ['degraded', `${plural(degraded, 'service')} ${degraded === 1 ? 'is' : 'are'} degraded`];
  return ['up', 'All services operate correctly'];
};

const Shell: React.FC<{ children: React.ReactNode }> = ({ children }) => <main className="status-page"><div className="status-body">{children}</div></main>;

const Message = ({ problem }: { problem: 'missing' | 'offline' | null }) => (
  <Shell>
    {problem === null ? <div className="status-message" aria-live="polite"><SnoompLoader label="Loading the status…" width={96} /></div> : (
      <div className="status-message">
        <h1>{problem === 'missing' ? 'Page not found' : 'The status did not load'}</h1>
        <p>{problem === 'missing' ? 'This page does not exist, or it is private.' : 'Snoomp cannot connect to the server. It tries again every 30 seconds.'}</p>
      </div>
    )}
  </Shell>
);

/* ── One service ──────────────────────────────────────────────────────── */
const ServiceRow = ({ service, history, start, skip, count }: { service: Service; history?: History & { uptime: number | null }; start: number; skip: number; count: number }) => {
  const track = useRef<HTMLDivElement>(null);
  const [day, setDay] = useState<number | null>(null);
  const state = stateOf(service.status);
  const shown = history ? { down: history.down.slice(skip), warn: history.warn.slice(skip), planned: history.planned?.slice(skip) } : undefined;
  const down = day === null ? null : shown?.down[day] ?? null;
  const move = useCallback((event: React.PointerEvent) => {
    const area = track.current?.getBoundingClientRect();
    if (area) setDay(Math.min(count - 1, Math.max(0, Math.floor(((event.clientX - area.left) / area.width) * count))));
  }, [count]);
  return (
    <li className="status-service">
      <h3>{service.name}</h3>
      <span className="status-state"><StateIcon state={state} size={16} />{LABEL[state]}</span>
      <div className="status-track" ref={track} onPointerMove={move} onPointerLeave={() => setDay(null)}>
        <HistoryStrip history={shown} count={count} label={history && history.uptime !== null ? `${percent(history.uptime)} available in the last ${count} days` : 'No history'} />
        {day !== null ? (
          <div className="chart-tip" style={{ left: `clamp(96px, ${((day + 0.5) / count) * 100}%, calc(100% - 96px))`, top: '100%', marginTop: '4px' }}>
            <strong>{formatDate(start + (skip + day) * DAY_MS)}</strong>
            <span>{down === null ? (shown?.planned?.[day] ? 'Planned maintenance' : 'No data') : down > 0 ? `Down ${formatDuration(down * DAY_MS)}` : 'No outage'}</span>
          </div>
        ) : null}
      </div>
      <span className="status-uptime">{history && history.uptime !== null ? percent(history.uptime) : 'n/a'}</span>
    </li>
  );
};

/* ── Outages, per day and service ─────────────────────────────────────── */
const Outages = ({ outages, services, days }: { outages: Outage[]; services: Service[]; days: number }) => {
  const [all, setAll] = useState(false);
  const names = new Map(services.map(s => [s.id, s.name]));
  const byDay = new Map<string, Map<string, Outage[]>>();
  for (const outage of outages) {
    const name = names.get(outage.target_id);
    if (!name) continue;
    const day = formatDate(outage.started_at);
    const entries = byDay.get(day) ?? new Map<string, Outage[]>();
    entries.set(name, [...(entries.get(name) ?? []), outage]);
    byDay.set(day, entries);
  }
  const length = (o: Outage) =>
    (o.ended_at ? new Date(asUtc(o.ended_at)).getTime() : Date.now()) - new Date(asUtc(o.started_at)).getTime();
  const text = (list: Outage[]) => {
    const total = formatDuration(list.reduce((sum, o) => sum + length(o), 0));
    const open = list.find(o => !o.ended_at);
    if (open) return `Down since ${formatTime(open.started_at)} (${formatDuration(length(open))})${list.length > 1 ? `, ${plural(list.length - 1, 'earlier outage')}` : ''}`;
    if (list.length > 1) return `${list.length} outages, ${total} in total`;
    return `Down for ${total}, ${formatTime(list[0].started_at)} to ${formatTime(list[0].ended_at as string)}`;
  };
  const shown = [...byDay].slice(0, all ? undefined : 5);
  return (
    <section className="status-section">
      <h2>Outages in the last {days} days</h2>
      {shown.length ? shown.map(([day, entries]) => (
        <div key={day} className="status-day">
          <h3>{day}</h3>
          <ul>{[...entries].map(([name, list]) => <li key={name}><strong>{name}</strong><span>{text(list)}</span></li>)}</ul>
        </div>
      )) : <p className="fleet-empty">No outages.</p>}
      {byDay.size > 5 ? <button type="button" className="fleet-more" onClick={() => setAll(v => !v)}>{all ? 'Show less' : `Show all ${byDay.size} days`}</button> : null}
    </section>
  );
};

/* ── The page ─────────────────────────────────────────────────────────── */
const PublicStatusPage: React.FC<{ slug: string }> = ({ slug }) => {
  const { data, problem, updated } = usePublic<StatusData>(`public/${encodeURIComponent(slug)}`);
  const name = data?.page.name;
  const branding = data?.branding;
  useEffect(() => { if (name) document.title = name; }, [name]);
  useEffect(() => {
    if (branding?.theme_preset || branding?.accent_color) {
      applyAppearanceTokens({
        theme_preset: branding.theme_preset,
        accent_color: branding.accent_color,
      });
    }
  }, [branding?.theme_preset, branding?.accent_color]);
  if (!data) return <Message problem={problem} />;

  const { page, history } = data;
  // A paused monitor says nothing about its service.
  const services = data.monitors.filter(m => m.status !== 'paused');
  const states = services.map(s => stateOf(s.status));
  const down = states.filter(s => s === 'down').length;
  const degraded = states.filter(s => s === 'degraded').length;
  const [state, sentence] = summary(services.length, down, degraded);
  const namesOf = (wanted: State) => {
    const names = services.filter(s => stateOf(s.status) === wanted).map(s => s.name);
    return names.length ? `${LABEL[wanted]}: ${names.slice(0, 5).join(', ')}${names.length > 5 ? ` and ${names.length - 5} more` : ''}` : null;
  };

  const known = services.map(s => history.days[s.id]).filter(Boolean);
  const total = known[0]?.down.length ?? MIN_DAYS;
  const firstDay = Math.min(total, ...known.map(h => h.down.findIndex((v, i) => v !== null || h.planned?.[i])).filter(i => i >= 0));
  const count = Math.max(MIN_DAYS, total - firstDay);
  const skip = Math.max(0, total - count);
  const shares = known.map(h => h.uptime).filter((v): v is number => v !== null);
  const mean = shares.length ? shares.reduce((sum, v) => sum + v, 0) / shares.length : null;

  const groups = new Map<string, Service[]>();
  for (const s of services) {
    const group = s.group || systemOf(s.tags) || 'Other services';
    groups.set(group, [...(groups.get(group) ?? []), s]);
  }
  const start = new Date(asUtc(history.start)).getTime();
  const logoUrl = isSafeLogoUrl(page.logo_url) || isSafeLogoUrl(branding?.brand_logo);
  const customBrandName = branding?.brand_name?.trim();
  const hasCustomBrandName = Boolean(customBrandName && customBrandName.toLowerCase() !== 'snoomp');

  return (
    <Shell>
      <header className="status-head">
        {logoUrl ? (
          <img src={logoUrl} alt="" height="32" style={{ maxWidth: '160px', objectFit: 'contain' }} />
        ) : hasCustomBrandName ? (
          <span style={{ fontSize: '20px', fontWeight: 700, color: 'var(--text)', letterSpacing: '-0.02em' }}>{customBrandName}</span>
        ) : (
          <SnoompLogo width={96} />
        )}
        <div><strong>{page.name}</strong>{page.description ? <span>{page.description}</span> : null}</div>
      </header>

      <section className={`status-now is-${state}`}>
        <h1><StateIcon state={state} size={32} />{sentence}</h1>
        {(['down', 'degraded', 'maintenance'] as State[]).map(wanted => (namesOf(wanted) ? <p key={wanted}>{namesOf(wanted)}</p> : null))}
        <p className="status-updated" role="status">
          {problem === 'offline' ? `The update did not complete. This is the status of ${updated ? formatTime(updated) : 'earlier'}.` : updated ? `Updated ${formatTimeWithSeconds(updated)}. This page updates every 30 seconds.` : null}
        </p>
      </section>

      {history.maintenance.length ? (
        <section className="status-section">
          <h2>Planned maintenance</h2>
          {history.maintenance.map(w => (
            <div key={w.id} className="status-day">
              <h3>{formatMoment(w.starts_at)} to {formatMoment(w.ends_at)}</h3>
              <ul><li><strong>{w.reason}</strong><span>{services.filter(s => w.target_ids.includes(s.id)).map(s => s.name).join(', ')}</span></li></ul>
            </div>
          ))}
        </section>
      ) : null}

      <section className="status-section">
        <div className="status-section-head">
          <h2>Services</h2>
          <p>Last {count} days{mean === null ? '' : <>, average availability <strong>{percent(mean)}</strong></>}</p>
        </div>
        {[...groups].sort((a, b) => a[0].localeCompare(b[0])).map(([group, list]) => (
          <div key={group} className="status-group">
            {groups.size > 1 ? <p className="status-group-name">{group}</p> : null}
            <ul>{list.map(s => <ServiceRow key={s.id} service={s} history={history.days[s.id]} start={start} skip={skip} count={count} />)}</ul>
          </div>
        ))}
        <div className="status-ends" aria-hidden="true"><span>{formatDate(start + skip * DAY_MS)}</span><span>Today</span></div>
        <StripLegend warn="Degraded" />
      </section>

      <Outages outages={history.outages} services={services} days={history.outage_days} />
    </Shell>
  );
};

/** /status without a name: the list of public pages, or the page itself if there is only one. */
export const PublicStatusIndex: React.FC = () => {
  const { data, problem } = usePublic<{ pages: { name: string; slug: string; description?: string; services: number; down: number; degraded: number }[]; branding?: Branding }>('public');
  useEffect(() => { document.title = 'Status pages'; }, []);
  const branding = data?.branding;
  useEffect(() => {
    if (branding?.theme_preset || branding?.accent_color) {
      applyAppearanceTokens({
        theme_preset: branding.theme_preset,
        accent_color: branding.accent_color,
      });
    }
  }, [branding?.theme_preset, branding?.accent_color]);
  if (!data) return <Message problem={problem} />;
  if (data.pages.length === 1) return <PublicStatusPage slug={data.pages[0].slug} />;
  const indexLogoUrl = isSafeLogoUrl(branding?.brand_logo);
  const indexBrandName = branding?.brand_name?.trim();
  const hasCustomIndexBrand = Boolean(indexBrandName && indexBrandName.toLowerCase() !== 'snoomp');
  return (
    <Shell>
      <header className="status-head">
        {indexLogoUrl ? (
          <img src={indexLogoUrl} alt={indexBrandName || 'Status'} height="32" style={{ maxWidth: '160px', objectFit: 'contain' }} />
        ) : hasCustomIndexBrand ? (
          <span style={{ fontSize: '20px', fontWeight: 700, color: 'var(--text)', letterSpacing: '-0.02em' }}>{indexBrandName}</span>
        ) : (
          <SnoompLogo width={96} />
        )}
      </header>
      <h1 className="status-title">Status pages</h1>
      {data.pages.length ? (
        <ul className="status-index">
          {data.pages.map(p => {
            const [state, sentence] = summary(p.services, p.down, p.degraded);
            return (
              <li key={p.slug}>
                <a href={`/status/${encodeURIComponent(p.slug)}`}>
                  <StateIcon state={state} size={24} />
                  <span><strong>{p.name}</strong>{p.description ? <small>{p.description}</small> : null}</span>
                  <span className="status-index-state">{sentence}</span>
                </a>
              </li>
            );
          })}
        </ul>
      ) : <p className="fleet-empty">There are no public status pages.</p>}
    </Shell>
  );
};

export default PublicStatusPage;
