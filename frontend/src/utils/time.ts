/** The API sends UTC, in some places without a zone. */
export const asUtc = (iso: string) => (/(?:Z|[+-]\d\d:?\d\d)$/i.test(iso) ? iso : `${iso}Z`);

export const formatAge = (ms: number) => {
  if (!Number.isFinite(ms)) return 'n/a';
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.floor(hours / 24)} days ago`;
};

export const ageOf = (iso: string) => formatAge(Date.now() - new Date(asUtc(iso)).getTime());

// One format everywhere, whatever the browser is set to: 03/04 is March to some and April to others.
const formatter = (options: Intl.DateTimeFormatOptions) => {
  const format = new Intl.DateTimeFormat('en-GB', options);
  return (moment: string | number | Date) => {
    const d = moment instanceof Date ? moment : new Date(typeof moment === 'string' ? asUtc(moment) : moment);
    return Number.isFinite(d.getTime()) ? format.format(d) : 'n/a';
  };
};
const TIME: Intl.DateTimeFormatOptions = { hour: '2-digit', minute: '2-digit' };
const DAY: Intl.DateTimeFormatOptions = { day: '2-digit', month: 'short' };

/** 24 Dec 2026, 15:26 */
export const formatDateTime = formatter({ ...DAY, year: 'numeric', ...TIME });
/** 24 Dec, 15:26 */
export const formatMoment = formatter({ ...DAY, ...TIME });
/** 24 Dec 2026 */
export const formatDate = formatter({ ...DAY, year: 'numeric' });
/** 15:26 */
export const formatTime = formatter(TIME);
/** 15:26:08 */
export const formatTimeWithSeconds = formatter({ ...TIME, second: '2-digit' });

/** 45 s, 32 min, 5 h 12 min, 3 days */
export const formatDuration = (ms: number) => {
  if (!Number.isFinite(ms)) return 'n/a';
  const seconds = Math.max(0, Math.round(ms / 1000));
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return minutes % 60 ? `${hours} h ${minutes % 60} min` : `${hours} h`;
  return `${Math.floor(hours / 24)} days`;
};
