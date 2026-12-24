/** The API sends UTC, in some places without a zone. */
export const asUtc = (iso: string) => (/Z|[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`);

export const formatAge = (ms: number) => {
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.floor(hours / 24)} days ago`;
};

export const ageOf = (iso: string) => formatAge(Date.now() - new Date(asUtc(iso)).getTime());

/** Local date and time, such as "24 Dec, 13:10". */
export const formatMoment = (iso: string) =>
  new Date(asUtc(iso)).toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
