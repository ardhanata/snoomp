import React, { useEffect, useMemo, useState } from 'react';
import { ArrowSquareOut, CaretRight, FileText } from '@phosphor-icons/react';
import '../styles/fleet.css';
import '../styles/executive.css';
import { HistoryStrip } from './HistoryStrip';
import { linePath } from './FleetDashboard';
import type { HcpEndpoint } from './FleetDashboard';
import { percent } from '../utils/percent';
import { plural } from '../utils/plural';
import { causeOf, Finding } from '../lib/findings';
import { systemOf } from '../utils/tags';
import { asUtc, formatDate, formatDuration, formatMoment } from '../utils/time';
import { setUrlParams, useUrlParam } from '../utils/urlState';

interface Figures {
  availability: number | null;
  previous: number | null;
  watched_minutes: number;
  down: (number | null)[];
  warn: (number | null)[];
  ms: (number | null)[];
}
interface Outage { target_id: string; name: string; system: string; started_at: string; open: boolean; minutes: number; cause: string | null; finding: Finding | null }
interface Summary {
  period: string;
  label: string;
  start: string;
  end: string;
  bucket_seconds: number;
  bucket_count: number;
  sla: number;
  all: Figures & { previous_down: (number | null)[] };
  systems: (Figures & { tag: string; monitors: string[] })[];
  outages: { count: number; per_slot: number[]; mean_minutes: number | null; longest: Outage[] };
  hcp: HcpEndpoint[];
  core_systems: { name: string; state: Tone }[];
}

interface ExecutiveDashboardProps {
  monitors: any[];
  token: string | null;
  apiUrl: string;
  onOpenSystem: (tag: string) => void;
  onOpenMonitor: (monitor: any) => void;
  onOpenHcp: (endpointId: string) => void;
  onOpenIncidents: () => void;
  onDownload: (period: string) => void;
  downloading: boolean;
}

/** Same words as the Core System page. */
type Tone = 'normal' | 'warning' | 'critical' | 'unknown';
const TONE_LABEL: Record<Tone, string> = { normal: 'Normal', warning: 'Warning', critical: 'Critical', unknown: 'No data' };
const LIMIT_STATES = ['warning', 'degraded', 'critical'];
const PERIODS: [string, string][] = [['7d', '7 days'], ['30d', '30 days'], ['90d', '90 days'], ['q1', 'I'], ['q2', 'II'], ['q3', 'III'], ['q4', 'IV'], ['year', 'Year']];

const Tag = ({ tone, children }: { tone: Tone; children?: React.ReactNode }) => <span className={`exec-tag is-${tone}`}>{children ?? TONE_LABEL[tone]}</span>;
const minutes = (value: number) => (value > 0 && value < 1 ? '< 1 min' : formatDuration(Math.round(value) * 60_000));
const toneOf = (members: any[]): Tone => (
  !members.length ? 'unknown' : members.some(m => m.status === 'down') ? 'critical' : members.some(m => LIMIT_STATES.includes(m.status)) ? 'warning' : 'normal'
);

/** One monitor that is down does not mean that its system is down, so the label gives the number. */
const labelOf = (members: any[]) => {
  const down = members.filter(m => m.status === 'down').length;
  return down ? `${down} down` : TONE_LABEL[toneOf(members)];
};

const Change = ({ now, before }: { now: number | null; before: number | null }) => {
  if (now === null || before === null) return <span className="exec-change">No earlier data</span>;
  const points = now - before;
  if (Math.abs(points) < 0.005) return <span className="exec-change">Same as before</span>;
  return <span className={`exec-change ${points > 0 ? 'is-better' : 'is-worse'}`}>{points > 0 ? '▲' : '▼'} {Math.abs(points).toFixed(2)} points<span className="sr-only"> {points > 0 ? 'better' : 'worse'} than before</span></span>;
};

/** The SLA as an allowance: how much of the permitted downtime is gone. */
const Budget = ({ figures, sla }: { figures: Figures; sla: number }) => {
  if (figures.availability === null) return <p className="exec-budget-text">No checks in this period</p>;
  const used = (1 - figures.availability / 100) * figures.watched_minutes;
  const allowed = (1 - sla / 100) * figures.watched_minutes;
  const share = allowed > 0 ? used / allowed : used > 0 ? 2 : 0;
  return (
    <div className="exec-budget">
      <div className="exec-budget-bar" aria-hidden="true">
        {/* Beyond the allowance the bar is full and the red part is what goes over it. */}
        <i className={share > 1 ? 'is-over' : share > 0.75 ? 'is-near' : ''} style={{ width: `${Math.max(share > 0 ? 1 : 0, Math.min(1, share) * 100)}%` }} />
        {share > 1 ? <b style={{ left: `${100 / share}%` }} /> : null}
      </div>
      <p className="exec-budget-text">
        {share > 1 ? <><strong>{minutes(used - allowed)} over</strong> the {minutes(allowed)} that the SLA permits</> : <><strong>{minutes(used)}</strong> of {minutes(allowed)} downtime used</>}
      </p>
    </div>
  );
};

const SystemCard = ({ name, live, figures, sla, count, foot, onOpen, main }: {
  name: string; live?: any[]; figures: Figures; sla: number; count: number; foot: string; onOpen?: () => void; main?: boolean;
}) => {
  const inner = (
    <>
      <span className="exec-card-top"><span className="exec-card-name">{name}</span>{live ? <Tag tone={toneOf(live)}>{labelOf(live)}</Tag> : null}</span>
      <span className="exec-card-figure">
        <span className={figures.availability !== null && figures.availability < sla ? 'is-below' : ''}>{figures.availability === null ? 'No data' : percent(figures.availability)}</span>
        <Change now={figures.availability} before={figures.previous} />
      </span>
      <Budget figures={figures} sla={sla} />
      <HistoryStrip history={figures} count={count} label={`${name}: failed checks over time`} />
      <span className="exec-card-foot">{foot}{onOpen ? <CaretRight size={12} aria-hidden="true" /> : null}</span>
    </>
  );
  return onOpen
    ? <button type="button" className="exec-card" onClick={onOpen}>{inner}</button>
    : <div className={`exec-card ${main ? 'is-main' : ''}`}>{inner}</div>;
};

/* ── Trend panels ─────────────────────────────────────────────────────── */
const HEIGHT = 120;

const Trend = ({ title, note, data, top, floor = 0, format, hover, setHover, legend, children, readout }: {
  title: string; note: React.ReactNode; data: Summary; top: number; floor?: number; format: (value: number) => string; hover: number | null;
  setHover: (index: number | null) => void; legend?: React.ReactNode; children: React.ReactNode; readout: (index: number) => string;
}) => {
  const slot = (i: number) => new Date(asUtc(data.start)).getTime() + i * data.bucket_seconds * 1000;
  return (
    <section className="fleet-panel exec-trend">
      <div className="fleet-panel-head"><h2>{title}</h2><p className="fleet-note">{hover === null ? note : `${data.bucket_seconds < 86400 ? formatMoment(slot(hover)) : formatDate(slot(hover))}: ${readout(hover)}`}</p></div>
      <div className="fleet-chart" onPointerLeave={() => setHover(null)} onPointerMove={e => {
        const area = e.currentTarget.getBoundingClientRect();
        setHover(Math.min(data.bucket_count - 1, Math.max(0, Math.floor(((e.clientX - area.left) / area.width) * data.bucket_count))));
      }}>
        {[1, 0].map(share => <span key={share} className="fleet-grid" style={{ top: `${(1 - share) * HEIGHT}px` }}>{format(floor + (top - floor) * share)}</span>)}
        <svg viewBox={`0 0 ${data.bucket_count * 10} ${HEIGHT}`} preserveAspectRatio="none" role="img" aria-label={title}>{children}</svg>
        {hover !== null ? <i className="fleet-cursor" style={{ left: `${((hover + 0.5) / data.bucket_count) * 100}%` }} /> : null}
      </div>
      <div className="exec-ends" aria-hidden="true"><span>{formatDate(slot(0))}</span><span>{formatDate(asUtc(data.end))}</span></div>
      {legend}
    </section>
  );
};

const Trends = ({ data }: { data: Summary }) => {
  const [hover, setHover] = useState<number | null>(null);
  const { all, outages } = data;
  const now = all.down.map(v => (v === null ? null : (1 - v) * 100));
  const before = all.previous_down.map(v => (v === null ? null : (1 - v) * 100));
  const lowest = Math.min(data.sla, ...[...now, ...before].filter((v): v is number => v !== null));
  // The floor leaves room below the lowest day, in steps that read well.
  const span = [0.2, 0.5, 1, 2, 5, 10, 25, 50, 100].find(step => 100 - lowest <= step * 0.95) ?? 100;
  const above = (v: number | null) => (v === null ? null : v - (100 - span));
  const most = Math.max(4, ...outages.per_slot);
  const slowest = Math.max(1, ...all.ms.map(v => v ?? 0));
  const step = 10 ** Math.floor(Math.log10(slowest));
  const topMs = [1, 2, 5, 10].map(n => n * step).find(v => v >= slowest) ?? slowest;
  const known = all.ms.filter((v): v is number => v !== null);
  const shared = { data, hover, setHover };
  return (
    <div className="exec-trends">
      <Trend {...shared} title="Availability" top={100} floor={100 - span} format={v => `${v.toFixed(v % 1 ? 1 : 0)}%`} note={all.availability === null ? 'No data' : `${percent(all.availability)} on average`}
        readout={i => (now[i] === null ? 'No data' : `${percent(now[i] as number)}${before[i] === null ? '' : `, before ${percent(before[i] as number)}`}`)}
        legend={<ul className="strip-legend" aria-label="Legend"><li><i className="key-line" />This period</li><li><i className="exec-key-before" />Period before</li><li><i className="exec-key-sla" />SLA {data.sla}%</li></ul>}>
        <path className="exec-line-before" d={linePath(before.map(above), span, HEIGHT)} vectorEffect="non-scaling-stroke" />
        <path className="exec-line-sla" d={`M0 ${((100 - data.sla) / span) * HEIGHT}H${data.bucket_count * 10}`} vectorEffect="non-scaling-stroke" />
        <path className="fleet-line" d={linePath(now.map(above), span, HEIGHT)} vectorEffect="non-scaling-stroke" />
      </Trend>
      <Trend {...shared} title="Outages" top={most} format={v => String(v)} note={outages.count ? `${plural(outages.count, 'outage')}${outages.mean_minutes === null ? '' : `, ${minutes(outages.mean_minutes)} on average`}` : 'No outages'}
        readout={i => (outages.per_slot[i] ? plural(outages.per_slot[i], 'outage') : 'No outages')}>
        {outages.per_slot.map((n, i) => (n ? <rect key={i} className="strip-down" x={i * 10 + 1} width={8} y={HEIGHT - (n / most) * HEIGHT} height={(n / most) * HEIGHT} /> : null))}
      </Trend>
      <Trend {...shared} title="Response time" top={topMs} format={v => `${Math.round(v)} ms`} note={known.length ? `${Math.round(known.reduce((a, b) => a + b, 0) / known.length)} ms on average` : 'No data'}
        readout={i => (all.ms[i] === null ? 'No data' : `${Math.round(all.ms[i] as number)} ms`)}>
        <path className="fleet-line" d={linePath(all.ms, topMs, HEIGHT)} vectorEffect="non-scaling-stroke" />
      </Trend>
    </div>
  );
};

/* ── The page ─────────────────────────────────────────────────────────── */
const ExecutiveDashboard: React.FC<ExecutiveDashboardProps> = ({ monitors, token, apiUrl, onOpenSystem, onOpenMonitor, onOpenHcp, onOpenIncidents, onDownload, downloading }) => {
  const asked = useUrlParam('execPeriod', '30d');
  const period = PERIODS.some(p => p[0] === asked) ? asked : '30d';
  const [data, setData] = useState<Summary | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const abort = new AbortController();
    const load = async () => {
      try {
        const res = await fetch(`${apiUrl}/api/dashboard/executive?period=${period}`, { headers: token ? { Authorization: `Bearer ${token}` } : {}, signal: abort.signal });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        setData(await res.json());
        setError(null);
      } catch (err: any) {
        if (!abort.signal.aborted) setError(err.message);
      }
    };
    load();
    const timer = setInterval(() => { if (!document.hidden) load(); }, 60_000);
    return () => { abort.abort(); clearInterval(timer); };
  }, [apiUrl, token, period]);

  const active = useMemo(() => monitors.filter(m => m.enabled), [monitors]);
  const systems = useMemo(() => {
    const members = new Map<string, any[]>();
    for (const m of active) {
      const tag = systemOf(m.tags) ?? '';
      members.set(tag, [...(members.get(tag) ?? []), m]);
    }
    return (data?.systems ?? []).map(s => ({ ...s, name: s.tag || 'No system', tone: toneOf(members.get(s.tag) ?? []), live: members.get(s.tag) ?? [] }))
      .sort((a, b) => (a.availability ?? 101) - (b.availability ?? 101) || a.name.localeCompare(b.name));
  }, [data, active]);

  const chip = ([id, label]: [string, string]) => (
    <button key={id} type="button" className={`filter-chip ${period === id ? 'active' : ''}`} aria-pressed={period === id} aria-label={id.startsWith('q') ? `Quarter ${label}` : undefined}
      onClick={() => setUrlParams({ execPeriod: id === '30d' ? null : id }, true)}>{label}</button>
  );
  const head = (
    <header className="exec-head">
      <div>
        <h1>Executive summary</h1>
        <p>{data ? `${formatDate(asUtc(data.start))} to ${formatDate(asUtc(data.end))}, compared with the period before` : 'Loading…'}</p>
      </div>
      <div className="fleet-tools">
        <div className="fleet-chips" role="group" aria-label="Period">
          {PERIODS.slice(0, 3).map(chip)}
          <span className="exec-quarter">Quarter</span>
          {PERIODS.slice(3).map(chip)}
        </div>
        <button type="button" className="secondary" disabled={downloading} onClick={() => onDownload(period)}><FileText size={16} aria-hidden="true" /> {downloading ? 'Building PDF…' : 'Download PDF'}</button>
      </div>
    </header>
  );
  const problem = error ? <p className="fleet-error" role="alert">{data ? 'These figures are old. The update did not complete' : 'The figures did not load'} ({error}). Snoomp tries again each minute.</p> : null;
  if (!data) return <div className="exec">{head}{problem}</div>;

  const hcpProblems = data.hcp.flatMap(endpoint => endpoint.problems.map(p => ({ ...p, endpoint: endpoint.id })));
  const hcpTone: Tone = hcpProblems.some(p => p.state === 'critical') ? 'critical' : hcpProblems.length ? 'warning' : 'normal';
  const hit = [
    ...systems.filter(s => s.tone === 'critical' || s.tone === 'warning').map(s => ({ name: s.name, tone: s.tone, label: labelOf(s.live) })),
    ...(hcpProblems.length ? [{ name: 'HCP storage', tone: hcpTone, label: TONE_LABEL[hcpTone] }] : []),
  ].sort((a, b) => (a.tone === b.tone ? 0 : a.tone === 'critical' ? -1 : 1));
  const inWork = active.filter(m => m.status === 'maintenance').length;
  const watched = active.length - inWork;
  const down = active.filter(m => m.status === 'down').length;
  const judged = systems.filter(s => s.availability !== null);
  const met = judged.filter(s => (s.availability as number) >= data.sla).length;

  return (
    <div className="exec anim-fade-in">
      {head}
      {problem}

      <section className="exec-verdict" aria-label="Status now">
        <span className="exec-lead">Status now</span>
        {hit.length ? <span className="exec-tags">{hit.slice(0, 6).map(h => <Tag key={h.name} tone={h.tone}>{h.name}: {h.label}</Tag>)}</span> : <strong className="exec-word">All systems normal</strong>}
        <span className="exec-count">{watched - down} of {plural(watched, 'monitor')} up{inWork ? `, ${inWork} in maintenance` : ''}</span>
        {judged.length ? <span className="exec-result"><strong>{met} of {plural(judged.length, 'system')}</strong> {met === 1 ? 'meets' : 'meet'} the SLA of {data.sla}%</span> : null}
      </section>

      <div className="exec-cards">
        <SystemCard main name="All systems" figures={data.all} sla={data.sla} count={data.bucket_count} foot={`${plural(active.length, 'monitor')}, each with the same weight`} />
        {systems.map(s => (
          <SystemCard key={s.tag} name={s.name} live={s.live} figures={s} sla={data.sla} count={data.bucket_count}
            foot={plural(s.live.length, 'monitor')}
            onOpen={s.tag ? () => onOpenSystem(s.tag) : undefined} />
        ))}
      </div>

      <Trends data={data} />

      <div className="fleet-columns">
        <section className="fleet-panel">
          <div className="fleet-panel-head"><h2>Longest outages</h2><button type="button" className="link-button" onClick={onOpenIncidents}>All incidents</button></div>
          {data.outages.longest.length ? (
            <ul className="fleet-list">
              {data.outages.longest.map(o => {
                const monitor = monitors.find(m => m.id === o.target_id);
                return (
                  <li key={`${o.target_id}${o.started_at}`}>
                    <button type="button" className="exec-row" disabled={!monitor} onClick={() => onOpenMonitor(monitor)}>
                      <span className="fleet-name">{o.name}<small>{o.system ? `${o.system}, ` : ''}{formatMoment(o.started_at)}</small><small className="exec-cause"><strong>{causeOf(o)}</strong>{!o.cause && o.finding ? `: ${o.finding.text}` : ''}</small></span>
                      <span className="fleet-number">{o.open ? <Tag tone="critical">Down now</Tag> : null}{minutes(o.minutes)}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          ) : <p className="fleet-empty">No outages in this period.</p>}
        </section>

        {data.hcp.length || data.core_systems.length ? (
          <div className="fleet-column">
            {data.core_systems.length ? (
              <section className="fleet-panel">
                <div className="fleet-panel-head"><h2>Core System servers</h2><a className="exec-link" href="/dashboard/coresystem/" target="_blank" rel="noreferrer">Open the Core System page <ArrowSquareOut size={16} aria-hidden="true" /></a></div>
                <ul className="exec-core">{data.core_systems.map(s => <li key={s.name}>{s.name}<Tag tone={s.state} /></li>)}</ul>
              </section>
            ) : null}
            {data.hcp.length ? (
              <section className="fleet-panel">
                <div className="fleet-panel-head"><h2>HCP storage</h2><Tag tone={hcpTone} /></div>
                {hcpProblems.length ? (
                  <ul className="fleet-list">
                    {hcpProblems.slice(0, 5).map(p => (
                      <li key={`${p.endpoint}/${p.name}`}>
                        <button type="button" className="exec-row" onClick={() => onOpenHcp(p.endpoint)}>
                          <span className="fleet-name">{p.name}<small>{p.text}</small></span><Tag tone={p.state} />
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : <p className="fleet-empty">All quotas and nodes are normal.</p>}
                {hcpProblems.length > 5 ? <button type="button" className="fleet-more" onClick={() => onOpenHcp(hcpProblems[5].endpoint)}>{hcpProblems.length - 5} more on the HCP page</button> : null}
              </section>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
};

/* App renders on every WebSocket message; this page changes only with its props. */
export default React.memo(ExecutiveDashboard);
