import React from 'react';

const CELL = 10;
const FILL = 8;
const HEIGHT = 24;
/** One failed check in a day must stay visible. */
const MIN_MARK = 4;

const box = (index: number, top: number, height: number) => `M${index * CELL + 1} ${top}h${FILL}v${height}h-${FILL}z`;

export interface History {
  /** Share of checks that failed in each time slot, from 0 to 1. null: no checks. */
  down: (number | null)[];
  warn: (number | null)[];
  /** Slots with only planned maintenance. Their checks do not count. */
  planned?: boolean[];
}

/**
 * One cell per time slot. Red and amber fill the cell from below by the share of checks, so a short
 * outage looks different from a long one, also without colour.
 */
export const HistoryStrip: React.FC<{ history?: History; count: number; label: string }> = React.memo(({ history, count, label }) => {
  let quiet = '';
  let down = '';
  let warn = '';
  let none = '';
  let planned = '';
  for (let i = 0; i < count; i++) {
    const failed = history?.down[i];
    if (failed === null || failed === undefined) {
      if (history?.planned?.[i]) planned += box(i, HEIGHT / 4, HEIGHT / 2);
      else none += box(i, HEIGHT - 2, 2);
      continue;
    }
    quiet += box(i, 0, HEIGHT);
    const downHeight = failed > 0 ? Math.max(MIN_MARK, failed * HEIGHT) : 0;
    const limited = history?.warn[i] ?? 0;
    const warnHeight = limited > 0 ? Math.min(HEIGHT - downHeight, Math.max(MIN_MARK, limited * HEIGHT)) : 0;
    if (downHeight) down += box(i, HEIGHT - downHeight, downHeight);
    if (warnHeight) warn += box(i, HEIGHT - downHeight - warnHeight, warnHeight);
  }
  return (
    <svg className="strip" viewBox={`0 0 ${count * CELL} ${HEIGHT}`} preserveAspectRatio="none" role="img" aria-label={label}>
      <path className="strip-none" d={none} />
      {planned ? <path className="strip-planned" d={planned} /> : null}
      <path className="strip-quiet" d={quiet} />
      <path className="strip-warn" d={warn} />
      <path className="strip-down" d={down} />
    </svg>
  );
});

export const StripLegend: React.FC<{ warn: string }> = ({ warn }) => (
  <ul className="strip-legend" aria-label="Legend">
    <li><i className="key-quiet" />No failed checks</li>
    <li><i className="key-warn" />{warn}</li>
    <li><i className="key-down" />Down</li>
    <li><i className="key-planned" />Maintenance</li>
    <li><i className="key-none" />No data</li>
  </ul>
);
