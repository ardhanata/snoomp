import React, { useId } from 'react';

/* Drawn around the centre of the infinity (0,0), which is 450 x 226 units. */
const MARK = {
  band: 'M-225 0A110.9 112.5 0 0 0 -114.1 112.5C-50.4 112.5 -10.8 55.3 17.6 22.3C42.8 -7.2 75.4 -57.4 112.9 -57.4A57.4 57.4 0 0 1 170.3 0L225 0A110.9 112.5 0 0 0 114.1 -112.5C50.4 -112.5 10.8 -55.3 -17.6 -22.3C-42.8 7.2 -75.4 57.4 -112.9 57.4A57.4 57.4 0 0 1 -170.3 0Z',
  capLeft: 'M-11.4 -57C-29.8 -73.9 -60.5 -112.5 -114.1 -112.5A110.9 112.5 0 0 0 -225 0L-170.3 0A57.4 57.4 0 0 1 -112.9 -57.4C-81.7 -57.4 -58.6 -25.7 -46.7 -14.8Z',
  capRight: 'M11.4 57C29.8 73.9 60.5 112.5 114.1 112.5A110.9 112.5 0 0 0 225 0L170.3 0A57.4 57.4 0 0 1 112.9 57.4C81.7 57.4 58.6 25.7 46.7 14.8Z',
  foldLeft: 'M-70 -38C-93 -63 -114 -75 -145 -75A79 75 0 0 0 -145 75C-114 75 -93 62 -72 39.2C-84.8 50 -98.5 57.4 -112.9 57.4A57.4 57.4 0 0 1 -112.9 -57.4C-96.1 -57.4 -81.6 -48.2 -70 -38Z',
  foldRight: 'M70 38C93 63 114 75 145 75A79 75 0 0 0 145 -75C114 -75 93 -62 72 -39.2C84.8 -50 98.5 -57.4 112.9 -57.4A57.4 57.4 0 0 1 112.9 57.4C96.1 57.4 81.6 48.2 70 38Z',
};
const LETTERS = 'M-484.5-43.5L-536.5-41C-541-57-552-65.3-571-65.3C-590-65.3-603.3-58-603.3-47C-603.3-37-594-30-579-26.3C-563-22.5-546-19.5-530.7-15.3C-497-6-480 13-480 42C-480 83-517 110-572 110C-626 110-660 84-664 41.7L-610.7 40.3C-607 57-591 66.3-567.3 66.3C-547 66.3-534.7 58-534.7 45.3C-534.7 34-546 28.5-564 24.7L-604 16C-640 8-658.3-12-658.3-43C-658.3-83-624-109.6-572-109.6C-521-109.6-488-84-484.5-43.5ZM-451-104.5H-397.5V-79C-383-98-360-109.6-334-109.6C-285-109.6-256.3-76-256.3-24V105.2H-312V-15C-312-43-325-58.7-347.5-58.7C-377-58.7-395.7-42-395.7-12V105.2H-451ZM257-104.5H310.5V-79C325-98 346-109.6 369-109.6C396-109.6 419-96 431-74.5C445-97 469-109.6 497-109.6C543-109.6 572.2-80 572.2-30V105.2H516.5V-17C516.5-45 502-58.5 479-58.5C456-58.5 442.5-42 442.5-13V105.2H386.7V-17C386.7-44 373-58.6 351.5-58.6C328-58.6 312.5-42 312.5-12V105.2H257ZM607.5-104.5H661V-80C675-98 698-109.6 726-109.6C782-109.6 824.3-64 824.3.4C824.3 65 782 110 726 110C699 110 677 99 663.2 83V181.4H607.5ZM715 -59.800000000000004C745.072 -59.800000000000004 768.7 -33.13600000000001 768.7 0.8S745.072 61.4 715 61.4S661.3 34.736000000000004 661.3 0.8S684.928 -59.800000000000004 715 -59.800000000000004Z';
const TRACK = 'M0 0C40-46 68-85 113-85A85 85 0 0 1 113 85C68 85 40 46 0 0C-40-46-68-85-113-85A85 85 0 0 0-113 85C-68 85-40 46 0 0Z';

type Stop = [offset: number, token: string];

const Gradient = ({ id, from, to, stops }: { id: string; from: [number, number]; to: [number, number]; stops: Stop[] }) => (
  <linearGradient id={id} gradientUnits="userSpaceOnUse" x1={from[0]} y1={from[1]} x2={to[0]} y2={to[1]}>
    {stops.map(([offset, token]) => <stop key={offset} offset={offset} style={{ stopColor: `var(${token})` }} />)}
  </linearGradient>
);

interface SnoompLogoProps {
  /**
   * mark: the infinity alone, 24 to 88 px wide.
   * ui:   neutral letters with the coloured infinity, 88 to 240 px.
   * full: gradient letters, from 200 px.
   */
  variant?: 'mark' | 'ui' | 'full';
  width?: number;
  className?: string;
}

/** Colours come from the --logo-* tokens, so the logo follows the theme. Decorative: label the parent. */
export const SnoompLogo: React.FC<SnoompLogoProps> = ({ variant = 'mark', width = 44, className }) => {
  // One set of gradient ids per instance; ids may not contain the colons useId adds.
  const id = useId().replace(/:/g, '');
  const cap: Stop[] = [[0, '--logo-cyan'], [0.45, '--logo-sky'], [1, '--logo-blue']];
  const fold: Stop[] = [[0, '--logo-blue'], [1, '--logo-deep']];
  const [w, h, viewBox] = variant === 'mark' ? [450, 226, '-225 -113 450 226'] : [1489, 295, '-664 -113 1489 295'];

  return (
    <svg className={className} width={width} height={Math.round((width * h) / w)} viewBox={viewBox} aria-hidden="true" focusable="false" style={{ flexShrink: 0 }}>
      <defs>
        <Gradient id={`${id}a`} from={[-195, -60]} to={[-28, -30]} stops={cap} />
        <Gradient id={`${id}b`} from={[195, 60]} to={[28, 30]} stops={cap} />
        <Gradient id={`${id}c`} from={[-225, 60]} to={[225, -60]} stops={[[0, '--logo-cyan'], [0.3, '--logo-sky'], [0.55, '--logo-mid'], [1, '--logo-sky']]} />
        <Gradient id={`${id}d`} from={[-190, -60]} to={[-90, 75]} stops={fold} />
        <Gradient id={`${id}e`} from={[190, 60]} to={[90, -75]} stops={fold} />
        {variant === 'full' && (
          <Gradient id={`${id}w`} from={[-664, 0]} to={[824, 60]} stops={[[0, '--logo-cyan'], [0.55, '--logo-sky'], [1, '--logo-blue']]} />
        )}
      </defs>
      {variant !== 'mark' && <path fillRule="evenodd" fill={variant === 'full' ? `url(#${id}w)` : 'var(--text)'} d={LETTERS} />}
      <path fill={`url(#${id}c)`} d={MARK.band} />
      <path fill={`url(#${id}a)`} d={MARK.capLeft} />
      <path fill={`url(#${id}b)`} d={MARK.capRight} />
      <path fill={`url(#${id}d)`} d={MARK.foldLeft} />
      <path fill={`url(#${id}e)`} d={MARK.foldRight} />
    </svg>
  );
};

/** Light running along the infinity, for places where a whole view or panel is loading. */
export const SnoompLoader: React.FC<{ label: string; width?: number }> = ({ label, width = 64 }) => (
  <div className="snoomp-loader" role="status">
    <svg width={width} height={width / 2} viewBox="-228 -114 456 228" fill="none" strokeWidth="55" aria-hidden="true">
      <path d={TRACK} stroke="var(--track)" />
      <path className="snoomp-loader-light" d={TRACK} pathLength={100} stroke="var(--logo-sky)" strokeDasharray="28 72" strokeLinecap="round" />
    </svg>
    <span>{label}</span>
  </div>
);

export default SnoompLogo;
