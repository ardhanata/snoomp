import React from 'react';
import { CheckCircle, Warning, XCircle } from '@phosphor-icons/react';
import { plural } from '../utils/plural';

const LIMIT_STATES = ['warning', 'degraded', 'critical'];

/** What visitors of a status page see now, with a way to the monitors that cause it. */
export const StatusPageState: React.FC<{ page: { monitor_ids: string[] }; monitors: any[]; onSelect: (monitor: any) => void }> = ({ page, monitors, onSelect }) => {
  const shown = monitors.filter(m => page.monitor_ids.includes(m.id) && m.enabled);
  const down = shown.filter(m => m.status === 'down');
  const limited = shown.filter(m => LIMIT_STATES.includes(m.status));
  const problems = [...down, ...limited];
  const inWork = shown.filter(m => m.status === 'maintenance').length;
  const text = !shown.length ? 'No active monitors'
    : down.length ? `${plural(down.length, 'service')} down${limited.length ? `, ${limited.length} degraded` : ''}`
      : limited.length ? `${plural(limited.length, 'service')} degraded` : 'All services operate correctly';
  const Icon = down.length ? XCircle : problems.length || !shown.length ? Warning : CheckCircle;
  return (
    <div className="sp-state">
      <p><Icon size={16} weight="fill" className={down.length ? 'tone-down' : problems.length ? 'tone-warn' : shown.length ? 'tone-up' : 'tone-muted'} aria-hidden="true" />{text}</p>
      {problems.slice(0, 3).map(m => <button key={m.id} type="button" className="link-button" onClick={() => onSelect(m)}>{m.name}</button>)}
      {problems.length > 3 ? <span>and {problems.length - 3} more</span> : null}
      {inWork ? <span>{inWork} in maintenance</span> : null}
    </div>
  );
};
