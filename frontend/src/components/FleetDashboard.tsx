import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { CaretDown, CaretRight, CheckCircle, FileText, Warning, XCircle } from '@phosphor-icons/react';
import '../styles/fleet.css';
import { HistoryStrip, StripLegend } from './HistoryStrip';
import type { History } from './HistoryStrip';
import { causeOf, Finding } from '../lib/findings';
import { percent } from '../utils/percent';
import { plural } from '../utils/plural';
import { isSiteTag, normalizeTags, systemOf } from '../utils/tags';
import { asUtc, formatDuration, formatMoment, formatTime } from '../utils/time';
import { setUrlParams, useUrlParam } from '../utils/urlState';

interface MonitorHistory extends History {
  ms: (number | null)[];
  checks: number;
  failed: number;
}
interface Problem { target_id: string; status: string; cause: string | null; finding?: Finding | null; started_at: string; ended_at: string | null }
interface Reading { value: number; warn: number | null; crit: number | null }
type Resource = 'disk' | 'mem' | 'cpu';
export interface HcpEndpoint { id: string; name: string; problems: { state: 'critical' | 'warning'; name: string; text: string }[] }
interface Fleet {
  hours: number;
  start: string;
  bucket_seconds: number;
  bucket_count: number;
  monitors: Record<string, MonitorHistory>;
  problems: Problem[];
  resources: Record<string, Partial<Record<Resource, Reading>>>;
  hcp: HcpEndpoint[];
}

interface FleetDashboardProps {
  monitors: any[];
  token: string | null;
  apiUrl: string;
  /** The sidebar narrows the monitors. HCP has no tags, so its problems show only without a filter. */
  filtered: boolean;
  onSelect: (monitor: any) => void;
  onOpenHcp: (endpointId: string) => void;
  onOpenIncidents: () => void;
  /** Downloads the report of the same period. */
  onDownload: (hours: string) => void;
  downloading: boolean;
}

const PERIODS: [string, string, string][] = [['24', '24 h', 'the last 24 hours'], ['168', '7 days', 'the last 7 days'], ['720', '30 days', 'the last 30 days']];
const SLOW_MS = 1000;
const LIMIT_STATES = ['warning', 'degraded', 'critical'];

type State = 'down' | 'critical' | 'warning' | 'slow' | 'up' | 'maintenance' | 'paused';
const STATE_LABEL: Record<State, string> = { down: 'Down', critical: 'Critical', warning: 'Warning', slow: 'Slow', up: 'Up', maintenance: 'In maintenance', paused: 'Paused' };
const STATE_ORDER: State[] = ['down', 'critical', 'warning', 'slow', 'up', 'maintenance', 'paused'];
const LIST_SIZE = 8;

const stateOf = (m: any): State => {
  if (!m.enabled || m.status === 'off') return 'paused';
  if (m.status === 'maintenance') return 'maintenance';
  if (m.status === 'down') return 'down';
  if (m.status === 'critical') return 'critical';
  if (LIMIT_STATES.includes(m.status)) return 'warning';
  return m.response_time_ms >= SLOW_MS ? 'slow' : 'up';
};

const StateIcon = ({ state }: { state: State }) => (
  state === 'down' || state === 'critical' ? <XCircle size={20} weight="fill" className="tone-down" aria-hidden="true" />
    : state === 'up' ? <CheckCircle size={20} weight="fill" className="tone-up" aria-hidden="true" />
      : <Warning size={20} weight="fill" className="tone-warn" aria-hidden="true" />
);

const ms = (value: number | null | undefined) => (value === null || value === undefined ? 'No data' : `${value < 10 ? value.toFixed(1) : Math.round(value).toLocaleString('en-GB')} ms`);
const quantile = (sorted: number[], share: number) => sorted[Math.min(sorted.length - 1, Math.ceil(sorted.length * share) - 1)];
const average = (values: number[]) => values.reduce((sum, v) => sum + v, 0) / values.length;

/**
 * Share of monitors with a problem, not of checks: one missed check on many monitors at once has a
 * common cause, and as a share of checks it would look the same as one missed check on one monitor.
 */
const combine = (items: MonitorHistory[], count: number): MonitorHistory => {
  const slots = Array.from({ length: count }, (_, i) => {
    const known = items.filter(item => item.down[i] !== null);
    if (!known.length) return { down: null, warn: null, planned: items.some(item => item.planned?.[i]) };
    const down = known.filter(item => (item.down[i] as number) > 0).length;
    const warn = known.filter(item => item.down[i] === 0 && (item.warn[i] ?? 0) > 0).length;
    return { down: down / known.length, warn: warn / known.length, planned: false };
  });
  return {
    down: slots.map(s => s.down), warn: slots.map(s => s.warn), planned: slots.map(s => s.planned), ms: Array(count).fill(null),
    checks: items.reduce((sum, h) => sum + h.checks, 0), failed: items.reduce((sum, h) => sum + h.failed, 0),
  };
};
const availability = (items: MonitorHistory[]) => {
  const known = items.filter(h => h.checks > 0);
  return known.length ? average(known.map(h => (1 - h.failed / h.checks) * 100)) : null;
};

const useFleet = (apiUrl: string, token: string | null, hours: string) => {
  const [fleet, setFleet] = useState<Fleet | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const abort = new AbortController();
    const load = async () => {
      try {
        const res = await fetch(`${apiUrl}/api/dashboard/fleet?hours=${hours}`, {
          headers: token ? { Authorization: `Bearer ${token}` } : {}, signal: abort.signal,
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        setFleet(await res.json());
        setError(null);
      } catch (err: any) {
        if (!abort.signal.aborted) setError(err.message);
      }
    };
    load();
    const timer = setInterval(() => { if (!document.hidden) load(); }, 60_000);
    return () => { abort.abort(); clearInterval(timer); };
  }, [apiUrl, token, hours]);
  // While another period loads, the old one stays on screen with its own time axis.
  return { fleet, error };
};

/* ── What is wrong now ────────────────────────────────────────────────── */
const States = ({ byState }: { byState: Record<State, any[]> }) => {
  const present = STATE_ORDER.filter(s => byState[s].length);
  return (
    <div className="fleet-states-block">
      <div className="fleet-states" aria-hidden="true">
        {present.map(s => <span key={s} className={`fill-${s}`} style={{ flexGrow: byState[s].length }} />)}
      </div>
      <ul className="strip-legend" aria-label="Monitors by status">
        {present.map(s => <li key={s}><i className={`fill-${s}`} />{STATE_LABEL[s]} <strong>{byState[s].length}</strong></li>)}
      </ul>
    </div>
  );
};

const Now = ({ byState, total, hcpProblems, facts }: { byState: Record<State, any[]>; total: number; hcpProblems: number; facts: React.ReactNode }) => {
  const count = (state: State) => byState[state].length;
  const limited = count('critical') + count('warning');
  const active = total - count('paused') - count('maintenance');
  const [state, text]: [State, string] = count('down') ? ['down', `${count('down')} of ${plural(active, 'monitor')} ${count('down') === 1 ? 'is' : 'are'} down`]
    : limited ? [count('critical') ? 'critical' : 'warning', `${plural(limited, 'monitor')} ${limited === 1 ? 'is' : 'are'} above a limit`]
      : count('slow') ? ['slow', `${plural(count('slow'), 'monitor')} ${count('slow') === 1 ? 'is' : 'are'} slow`]
        : hcpProblems ? ['warning', `HCP storage has ${plural(hcpProblems, 'problem')}`]
          : ['up', active === 1 ? '1 monitor is up' : `All ${plural(active, 'monitor')} are up`];
  return (
    <div className="fleet-now">
      <h1><StateIcon state={state} />{active || hcpProblems ? text : 'No active monitors'}</h1>
      <p className="fleet-facts">{facts}</p>
    </div>
  );
};

const Attention = ({ byState, since, findings, hcp, onSelect, onOpenHcp }: {
  byState: Record<State, any[]>; since: Record<string, string>; findings: Record<string, Finding>; hcp: HcpEndpoint[]; onSelect: (m: any) => void; onOpenHcp: (id: string) => void;
}) => {
  const [all, setAll] = useState(false);
  const items = [
    ...STATE_ORDER.slice(0, 4).flatMap(state => byState[state].map(m => ({
      key: m.id, state, name: m.name, place: m.host, open: () => onSelect(m),
      reason: state === 'slow' ? `Response time ${ms(m.response_time_ms)}` : findings[m.id]?.text ?? m.error ?? 'No details',
      lasted: state !== 'slow' && since[m.id] ? formatDuration(Date.now() - new Date(asUtc(since[m.id])).getTime()) : '',
    }))),
    ...hcp.flatMap(endpoint => endpoint.problems.map(p => ({
      key: `${endpoint.id}/${p.name}`, state: p.state as State, name: p.name, place: `HCP ${endpoint.name}`,
      open: () => onOpenHcp(endpoint.id), reason: p.text, lasted: '',
    }))),
  ].sort((a, b) => STATE_ORDER.indexOf(a.state) - STATE_ORDER.indexOf(b.state));
  if (!items.length) return null;
  return (
    <section className="fleet-panel" aria-labelledby="fleet-attention">
      <h2 id="fleet-attention">Problems now</h2>
      <ul className="fleet-list">
        {(all ? items : items.slice(0, LIST_SIZE)).map(item => (
          <li key={item.key}>
            <button type="button" className="fleet-problem" onClick={item.open}>
              <StateIcon state={item.state} />
              <span className="fleet-name">{item.name}<small>{STATE_LABEL[item.state]}, {item.place}</small></span>
              <span className="fleet-reason">{item.reason}</span>
              <span className="fleet-number">{item.lasted}</span>
            </button>
          </li>
        ))}
      </ul>
      {items.length > LIST_SIZE ? <button type="button" className="fleet-more" onClick={() => setAll(v => !v)}>{all ? 'Show less' : `Show all ${items.length}`}</button> : null}
    </section>
  );
};

/* ── Timeline ─────────────────────────────────────────────────────────── */
interface Row { key: string; name: string; history: MonitorHistory; monitor?: any; members?: { name: string; history: MonitorHistory }[] }

const slotTimes = (fleet: Fleet) => {
  const start = new Date(asUtc(fleet.start)).getTime();
  return Array.from({ length: fleet.bucket_count }, (_, i) => new Date(start + i * fleet.bucket_seconds * 1000));
};

const slotLabel = (fleet: Fleet, index: number) => {
  const from = slotTimes(fleet)[index];
  const to = new Date(from.getTime() + fleet.bucket_seconds * 1000);
  const day = formatMoment(from).split(',')[0];
  return fleet.bucket_seconds >= 86400 ? day : `${day}, ${formatTime(from)} to ${formatTime(to)}`;
};

const TimeAxis = ({ fleet }: { fleet: Fleet }) => {
  const times = slotTimes(fleet);
  const step = fleet.hours === 24 ? 8 : fleet.hours === 168 ? 8 : 5;
  const first = fleet.hours === 720 ? 0 : times.findIndex(t => t.getMinutes() === 0 && t.getHours() % (fleet.hours === 24 ? 4 : 24) === 0);
  return (
    <div className="fleet-axis" aria-hidden="true">
      {times.map((t, i) => (i >= first && (i - first) % step === 0 && i <= fleet.bucket_count - step / 2
        ? <span key={i} style={{ left: `${(i / fleet.bucket_count) * 100}%` }}>{fleet.hours === 24 ? formatTime(t) : formatMoment(t).split(',')[0]}</span>
        : null))}
    </div>
  );
};

const Timeline = ({ fleet, monitors, hover, setHover, onSelect }: {
  fleet: Fleet; monitors: any[]; hover: number | null; setHover: (index: number | null) => void; onSelect: (m: any) => void;
}) => {
  const [groupBy, setGroupBy] = useState<'system' | 'site'>('system');
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [tip, setTip] = useState<{ row: string; left: number; top: number; line: number } | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const track = useRef<HTMLDivElement>(null);
  const count = fleet.bucket_count;

  const { rows, peaks } = useMemo(() => {
    const groups = new Map<string, any[]>();
    for (const m of monitors) {
      const name = groupBy === 'system' ? systemOf(m.tags) ?? 'No system' : normalizeTags(m.tags).find(isSiteTag)?.toUpperCase() ?? 'No site';
      groups.set(name, [...(groups.get(name) ?? []), m]);
    }
    const empty: MonitorHistory = { down: Array(count).fill(null), warn: Array(count).fill(null), ms: Array(count).fill(null), checks: 0, failed: 0 };
    const rank = (m: any) => STATE_ORDER.indexOf(stateOf(m));
    const share = (h: MonitorHistory) => (h.checks ? h.failed / h.checks : 0);
    const list: Row[] = [...groups].map(([name, members]) => {
      const items = members
        .map(monitor => ({ key: monitor.id, name: monitor.name, monitor, history: fleet.monitors[monitor.id] ?? empty }))
        .sort((a, b) => rank(a.monitor) - rank(b.monitor) || share(b.history) - share(a.history) || a.name.localeCompare(b.name));
      return { key: `group:${name}`, name, history: combine(items.map(i => i.history), count), members: items };
    });
    list.sort((a, b) => share(b.history) - share(a.history) || a.name.localeCompare(b.name));
    const known = monitors.map(m => fleet.monitors[m.id]).filter(Boolean);
    return {
      rows: list,
      peaks: Array.from({ length: count }, (_, i) => {
        const down = known.filter(h => (h.down[i] ?? 0) > 0).length;
        return { down, warn: known.filter(h => (h.warn[i] ?? 0) > 0 && !((h.down[i] ?? 0) > 0)).length };
      }),
    };
  }, [fleet, monitors, groupBy, count]);

  const single = rows.length === 1;
  const isOpen = (row: Row) => single || Boolean(open[row.key]);
  const shown: (Row & { child?: boolean })[] = rows.flatMap(row => (isOpen(row) ? [row, ...(row.members as Row[]).map(m => ({ ...m, child: true }))] : [row]));
  const allOpen = rows.every(isOpen);
  const top = Math.max(1, ...peaks.map(p => p.down + p.warn));

  const move = (event: React.PointerEvent) => {
    const area = track.current?.getBoundingClientRect();
    const outer = box.current?.getBoundingClientRect();
    const row = (event.target as Element).closest<HTMLElement>('[data-row]');
    if (!area || !outer || !row || event.clientX < area.left || event.clientX >= area.right) return leave();
    const index = Math.floor(((event.clientX - area.left) / area.width) * count);
    setHover(index);
    setTip({
      row: row.dataset.row as string, line: area.left - outer.left + ((index + 0.5) / count) * area.width,
      left: Math.min(Math.max(event.clientX - outer.left, 136), outer.width - 136), top: row.getBoundingClientRect().bottom - outer.top + 4,
    });
  };
  const leave = () => { setHover(null); setTip(null); };

  const details = () => {
    if (!tip || hover === null) return null;
    const when = <strong>{slotLabel(fleet, hover)}</strong>;
    if (tip.row === 'peaks') return <>{when}<span>{plural(peaks[hover].down, 'monitor')} down</span><span>{peaks[hover].warn} above a limit</span></>;
    const row = shown.find(r => r.key === tip.row);
    if (!row) return null;
    const down = row.history.down[hover];
    const failing = (row.members ?? []).filter(m => (m.history.down[hover] ?? 0) > 0);
    const limited = (row.members ?? []).filter(m => m.history.down[hover] === 0 && (m.history.warn[hover] ?? 0) > 0);
    if (row.members && down !== null) {
      return (
        <>
          {when}
          <span>{row.name}: {plural(row.members.length, 'monitor')}</span>
          {failing.length ? <span>{failing.length} with failed checks</span> : <span>No failed checks</span>}
          {limited.length ? <span>{limited.length} above a limit</span> : null}
          {[...failing, ...limited].slice(0, 4).map(m => <span key={m.name}>{m.name}</span>)}
          {failing.length + limited.length > 4 ? <span>and {failing.length + limited.length - 4} more</span> : null}
        </>
      );
    }
    return (
      <>
        {when}
        <span>{row.name}</span>
        {down === null ? <span>{row.history.planned?.[hover] ? 'Planned maintenance' : 'No data'}</span> : <span>{down > 0 ? `${(down * 100).toFixed(down < 0.1 ? 1 : 0)}% of checks failed` : 'No failed checks'}</span>}
        {(row.history.warn[hover] ?? 0) > 0 ? <span>{Math.round((row.history.warn[hover] as number) * 100) || '<1'}% above a limit</span> : null}
        {row.monitor && row.history.ms[hover] !== null ? <span>Response time {ms(row.history.ms[hover])}</span> : null}
      </>
    );
  };

  return (
    <section className="fleet-panel" aria-labelledby="fleet-timeline">
      <div className="fleet-panel-head">
        <h2 id="fleet-timeline">Availability timeline</h2>
        <div className="fleet-chips" role="group" aria-label="Group rows by">
          <button type="button" className={`filter-chip ${groupBy === 'system' ? 'active' : ''}`} aria-pressed={groupBy === 'system'} onClick={() => setGroupBy('system')}>By system</button>
          <button type="button" className={`filter-chip ${groupBy === 'site' ? 'active' : ''}`} aria-pressed={groupBy === 'site'} onClick={() => setGroupBy('site')}>By site</button>
          {single ? null : <button type="button" className="filter-chip" onClick={() => setOpen(allOpen ? {} : Object.fromEntries(rows.map(r => [r.key, true])))}>{allOpen ? 'Collapse all' : 'Expand all'}</button>}
        </div>
      </div>
      <div className="fleet-timeline" ref={box} onPointerMove={move} onPointerLeave={leave}>
        <div className="fleet-row fleet-peaks" data-row="peaks">
          <span className="fleet-row-name">Monitors with a problem</span>
          <div className="fleet-track" ref={track}>
            <span className="fleet-peak-max" aria-hidden="true">{top}</span>
            <svg viewBox={`0 0 ${count * 10} 48`} preserveAspectRatio="none" role="img" aria-label={`Monitors with a problem over time, ${top} at most`}>
              {peaks.map((p, i) => {
                const downHeight = (p.down / top) * 48;
                const warnHeight = (p.warn / top) * 48;
                return p.down + p.warn ? (
                  <React.Fragment key={i}>
                    <rect className="strip-down" x={i * 10 + 1} width={8} y={48 - downHeight} height={downHeight} />
                    <rect className="strip-warn" x={i * 10 + 1} width={8} y={48 - downHeight - warnHeight} height={warnHeight} />
                  </React.Fragment>
                ) : null;
              })}
            </svg>
          </div>
        </div>
        {shown.map(row => {
          const up = availability(row.members ? row.members.map(m => m.history) : [row.history]);
          const text = up === null ? 'No data' : percent(up);
          return (
            <button
              key={row.key} type="button" data-row={row.key} className={`fleet-row ${row.child ? 'is-child' : ''}`}
              aria-expanded={row.members && !single ? isOpen(row) : undefined}
              onClick={() => (row.monitor ? onSelect(row.monitor) : setOpen(o => ({ ...o, [row.key]: !o[row.key] })))}
            >
              <span className="fleet-row-name">
                {row.members && !single ? (isOpen(row) ? <CaretDown size={12} aria-hidden="true" /> : <CaretRight size={12} aria-hidden="true" />) : null}
                <span title={row.name}>{row.name}</span>
                {row.members ? <small>{row.members.length}<span className="sr-only"> monitors</span></small> : null}
              </span>
              <div className="fleet-track"><HistoryStrip history={row.history} count={count} label={`${row.name}: ${up === null ? 'no data' : `${text} available, ${plural(row.history.failed, 'failed check')}`}`} /></div>
              <span className="fleet-number">{text}</span>
            </button>
          );
        })}
        <div className="fleet-row fleet-axis-row"><span className="fleet-row-name" /><TimeAxis fleet={fleet} /><span /></div>
        {tip && hover !== null ? (
          <>
            <i className="fleet-cursor" style={{ left: tip.line }} />
            <div className="chart-tip" style={{ left: tip.left, top: tip.top }}>{details()}</div>
          </>
        ) : null}
      </div>
      <StripLegend warn="Above a limit" />
      <p className="fleet-note">Bar height: the share of {groupBy === 'system' ? 'the system' : 'the site'} that had a problem, or the share of checks for one monitor.</p>
    </section>
  );
};

/* ── Response times ───────────────────────────────────────────────────── */
/** Path through the points; a gap where data is missing. */
export const linePath = (values: (number | null)[], top: number, height: number) => {
  let pen = false;
  return values.map((v, i) => {
    if (v === null) { pen = false; return ''; }
    const command = pen ? 'L' : 'M';
    pen = true;
    // The dot of a point without neighbours: a line of no length with round ends.
    return `${command}${i * 10 + 5} ${(height - (v / top) * height).toFixed(1)}${command === 'M' ? 'h0.01' : ''}`;
  }).join('');
};

const ResponseTimes = ({ fleet, monitors, hover, setHover, onSelect }: {
  fleet: Fleet; monitors: any[]; hover: number | null; setHover: (index: number | null) => void; onSelect: (m: any) => void;
}) => {
  const count = fleet.bucket_count;
  const { median, high, slowest } = useMemo(() => {
    const known = monitors.map(m => ({ m, h: fleet.monitors[m.id] })).filter(x => x.h);
    const slots = Array.from({ length: count }, (_, i) => known.map(x => x.h.ms[i]).filter((v): v is number => v !== null).sort((a, b) => a - b));
    return {
      median: slots.map(s => (s.length ? quantile(s, 0.5) : null)),
      high: slots.map(s => (s.length ? quantile(s, 0.95) : null)),
      slowest: known.map(({ m, h }) => {
        const values = h.ms.filter((v): v is number => v !== null);
        return { m, values: h.ms, mean: values.length ? average(values) : 0 };
      }).filter(x => x.mean > 0).sort((a, b) => b.mean - a.mean).slice(0, 5),
    };
  }, [fleet, monitors, count]);
  const values = high.filter((v): v is number => v !== null);
  // A ping takes 1 ms and a page 500 ms. Only a scale in powers of ten shows both.
  const powers = Math.max(1, Math.ceil(Math.log10(Math.max(1, ...values))));
  const level = (v: number) => Math.log10(Math.max(1, v)) / powers;
  const y = (v: number) => (140 - level(v) * 140).toFixed(1);
  const band = high.map((v, i) => (v === null || median[i] === null ? '' : `M${i * 10} ${y(v)}h10V${y(median[i] as number)}h-10z`)).join('');

  return (
    <section className="fleet-panel" aria-labelledby="fleet-response">
      <div className="fleet-panel-head">
        <h2 id="fleet-response">Response time</h2>
        <p className="fleet-note">
          {hover !== null ? `${slotLabel(fleet, hover)}: median ${ms(median[hover])}, slowest 5% from ${ms(high[hover])}` : null}
        </p>
      </div>
      {values.length ? (
        <>
          <div className="fleet-chart" onPointerLeave={() => setHover(null)} onPointerMove={e => {
            const area = e.currentTarget.getBoundingClientRect();
            setHover(Math.min(count - 1, Math.max(0, Math.floor(((e.clientX - area.left) / area.width) * count))));
          }}>
            {Array.from({ length: powers + 1 }, (_, p) => <span key={p} className="fleet-grid" style={{ top: `${(1 - p / powers) * 140}px` }}>{(10 ** p).toLocaleString('en-GB')} ms</span>)}
            <svg viewBox={`0 0 ${count * 10} 140`} preserveAspectRatio="none" role="img" aria-label={`Median response time of all monitors, now ${ms(median[count - 1])}`}>
              <path className="fleet-band" d={band} />
              <path className="fleet-line" d={linePath(median.map(v => (v === null ? null : level(v))), 1, 140)} vectorEffect="non-scaling-stroke" />
            </svg>
            {hover !== null ? <i className="fleet-cursor" style={{ left: `${((hover + 0.5) / count) * 100}%` }} /> : null}
          </div>
          <div className="fleet-chart-axis"><TimeAxis fleet={fleet} /></div>
          <ul className="strip-legend" aria-label="Legend"><li><i className="key-line" />Median</li><li><i className="key-band" />Up to the slowest 5%</li></ul>
          <h3>Slowest monitors</h3>
          <ul className="fleet-list">
            {slowest.map(({ m, values: own, mean }) => (
              <li key={m.id}>
                <button type="button" className="fleet-slow" onClick={() => onSelect(m)}>
                  <span className="fleet-name">{m.name}</span>
                  <svg viewBox={`0 0 ${count * 10} 20`} preserveAspectRatio="none" aria-hidden="true">
                    <path className="fleet-line" d={linePath(own, Math.max(1, ...own.map(v => v ?? 0)) * 1.1, 20)} vectorEffect="non-scaling-stroke" />
                  </svg>
                  <span className="fleet-number">{ms(mean)}</span>
                </button>
              </li>
            ))}
          </ul>
        </>
      ) : <p className="fleet-empty">No response times in this period.</p>}
    </section>
  );
};

/* ── Host resources ───────────────────────────────────────────────────── */
const RESOURCES: [Resource, string][] = [['disk', 'Disk'], ['mem', 'Memory'], ['cpu', 'CPU']];

const Resources = ({ fleet, monitors, onSelect }: { fleet: Fleet; monitors: any[]; onSelect: (m: any) => void }) => {
  const [kind, setKind] = useState<Resource>('disk');
  const hosts = monitors
    .map(m => ({ m, reading: fleet.resources[m.id]?.[kind] }))
    .filter((x): x is { m: any; reading: Reading } => Boolean(x.reading))
    .sort((a, b) => b.reading.value - a.reading.value);
  return (
    <section className="fleet-panel" aria-labelledby="fleet-resources">
      <div className="fleet-panel-head">
        <h2 id="fleet-resources">Host resources</h2>
        <div className="fleet-chips" role="group" aria-label="Resource">
          {RESOURCES.map(([id, label]) => <button key={id} type="button" className={`filter-chip ${kind === id ? 'active' : ''}`} aria-pressed={kind === id} onClick={() => setKind(id)}>{label}</button>)}
        </div>
      </div>
      {hosts.length ? (
        <>
          <ul className="fleet-list">
            {hosts.slice(0, 10).map(({ m, reading }) => {
              const level = reading.crit !== null && reading.value >= reading.crit ? 'critical' : reading.warn !== null && reading.value >= reading.warn ? 'warning' : 'normal';
              return (
                <li key={m.id}>
                  <button type="button" className="fleet-host" onClick={() => onSelect(m)}>
                    <span className="fleet-name">{m.name}</span>
                    <span className="fleet-number">{level === 'normal' ? null : <StateIcon state={level} />}{Math.round(reading.value)}%{level === 'normal' ? null : <span className="sr-only">, {level}</span>}</span>
                    <span className="fleet-bar">
                      <i className={`level-${level}`} style={{ width: `${Math.min(100, reading.value)}%` }} />
                      {reading.warn !== null && reading.warn < 100 ? <b style={{ left: `${reading.warn}%` }} /> : null}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
          <ul className="strip-legend" aria-label="Legend"><li><i className="key-limit" />Warning limit</li><li>{hosts.length > 10 ? `The 10 highest of ${hosts.length} hosts` : 'Latest readings'}</li></ul>
        </>
      ) : <p className="fleet-empty">No host sent this data in the last hour.</p>}
    </section>
  );
};

/* ── Earlier problems ─────────────────────────────────────────────────── */
const Earlier = ({ problems, monitors, onSelect, onOpenIncidents }: { problems: Problem[]; monitors: any[]; onSelect: (m: any) => void; onOpenIncidents: () => void }) => {
  const [all, setAll] = useState(false);
  const byId = new Map(monitors.map(m => [m.id, m]));
  const items = problems.filter(p => p.ended_at && byId.has(p.target_id));
  return (
    <section className="fleet-panel" aria-labelledby="fleet-earlier">
      <div className="fleet-panel-head"><h2 id="fleet-earlier">Earlier problems</h2><button type="button" className="link-button" onClick={onOpenIncidents}>All incidents</button></div>
      {items.length ? (
        <ul className="fleet-list">
          {(all ? items : items.slice(0, LIST_SIZE)).map(p => {
            const m = byId.get(p.target_id);
            const state: State = p.status === 'down' ? 'down' : p.status === 'critical' ? 'critical' : 'warning';
            return (
              <li key={`${p.target_id}${p.started_at}`}>
                <button type="button" className="fleet-problem is-past" onClick={() => onSelect(m)}>
                  <StateIcon state={state} />
                  <span className="fleet-name" title={m.name}>{m.name}</span>
                  <span className="fleet-reason">{STATE_LABEL[state]}, {formatMoment(p.started_at)}{p.cause || p.finding ? `. ${causeOf(p)}${!p.cause && p.finding ? `: ${p.finding.text}` : ''}` : ''}</span>
                  <span className="fleet-number">{formatDuration(new Date(p.ended_at as string).getTime() - new Date(p.started_at).getTime())}</span>
                </button>
              </li>
            );
          })}
        </ul>
      ) : <p className="fleet-empty">No earlier problems in this period.</p>}
      {items.length > LIST_SIZE ? <button type="button" className="fleet-more" onClick={() => setAll(v => !v)}>{all ? 'Show less' : `Show all ${items.length}`}</button> : null}
    </section>
  );
};

export const FleetDashboard: React.FC<FleetDashboardProps> = ({ monitors, token, apiUrl, filtered, onSelect, onOpenHcp, onOpenIncidents, onDownload, downloading }) => {
  const asked = useUrlParam('period', '24');
  const period = PERIODS.find(p => p[0] === asked) ?? PERIODS[0];
  const { fleet, error } = useFleet(apiUrl, token, period[0]);
  const [hover, setHoverState] = useState<number | null>(null);
  const setHover = useCallback((index: number | null) => setHoverState(index), []);

  const byState = useMemo(() => {
    const result = Object.fromEntries(STATE_ORDER.map(s => [s, [] as any[]])) as Record<State, any[]>;
    for (const m of monitors) result[stateOf(m)].push(m);
    return result;
  }, [monitors]);
  const findings = useMemo(() => Object.fromEntries((fleet?.problems ?? []).filter(p => !p.ended_at && p.finding).map(p => [p.target_id, p.finding as Finding])), [fleet]);
  const since = useMemo(() => Object.fromEntries((fleet?.problems ?? []).filter(p => !p.ended_at).map(p => [p.target_id, p.started_at])), [fleet]);
  const active = useMemo(() => monitors.filter(m => m.enabled), [monitors]);

  const hcp = filtered ? [] : fleet?.hcp ?? [];
  const known = fleet ? active.map(m => fleet.monitors[m.id]).filter(Boolean) : [];
  const up = availability(known);
  const current = active.filter(m => m.status !== 'down' && m.status !== 'maintenance' && m.response_time_ms > 0).map(m => m.response_time_ms).sort((a, b) => a - b);
  const shownPeriod = PERIODS.find(p => Number(p[0]) === fleet?.hours) ?? period;
  const shared = fleet ? { fleet, hover: hover !== null && hover < fleet.bucket_count ? hover : null, setHover, onSelect } : null;

  return (
    <div className="fleet anim-fade-in">
      <header className="fleet-head">
        <Now
          byState={byState} total={monitors.length} hcpProblems={hcp.reduce((sum, h) => sum + h.problems.length, 0)}
          facts={<>
            {up === null ? null : <span>Availability <strong>{percent(up)}</strong> in {shownPeriod[2]}</span>}
            {current.length ? <span>Median response <strong>{ms(quantile(current, 0.5))}</strong></span> : null}
          </>}
        />
        <div className="fleet-tools">
          <div className="fleet-chips" role="group" aria-label="Period">
            {PERIODS.map(([id, label]) => <button key={id} type="button" className={`filter-chip ${period[0] === id ? 'active' : ''}`} aria-pressed={period[0] === id} onClick={() => { setHover(null); setUrlParams({ period: id === '24' ? null : id }, true); }}>{label}</button>)}
          </div>
          <button type="button" className="secondary" disabled={downloading} onClick={() => onDownload(period[0])}><FileText size={16} aria-hidden="true" /> {downloading ? 'Building PDF…' : 'Download PDF'}</button>
        </div>
        <States byState={byState} />
      </header>
      <Attention findings={findings} byState={byState} since={since} hcp={hcp} onSelect={onSelect} onOpenHcp={onOpenHcp} />
      {error ? <p className="fleet-error" role="alert">{fleet ? 'This history is old. The update did not complete' : 'The history did not load'} ({error}). Snoomp tries again each minute.</p> : null}
      {shared ? (
        <>
          <Timeline {...shared} monitors={monitors} />
          <div className="fleet-columns">
            <ResponseTimes {...shared} monitors={active} />
            <div className="fleet-column">
              <Resources fleet={shared.fleet} monitors={active} onSelect={onSelect} />
              <Earlier problems={shared.fleet.problems} monitors={monitors} onSelect={onSelect} onOpenIncidents={onOpenIncidents} />
            </div>
          </div>
        </>
      ) : error ? null : <p className="fleet-empty" role="status">Loading the history…</p>}
    </div>
  );
};

export default FleetDashboard;
