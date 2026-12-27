/** A link to share. */
export function monitorShareUrl(monitorId: string): string {
  return `${window.location.origin}${window.location.pathname}?monitor=${encodeURIComponent(monitorId)}`;
}

/** Always empty, so they say nothing about a server. */
const PSEUDO_FS_PREFIXES = ['/dev', '/sys', '/run'];

/** Volumes to show. Some SNMP agents send one without a mount point. */
export function visibleVolumes(disks: any[] | undefined | null): any[] {
  if (!Array.isArray(disks)) return [];
  return disks.filter(dk => {
    const mount = dk?.mount;
    if (typeof mount !== 'string' || mount === '') return false;
    return !PSEUDO_FS_PREFIXES.some(prefix => mount === prefix || mount.startsWith(`${prefix}/`));
  });
}

/** Only the time, without the users and the load that `uptime` adds. */
export function formatUptime(raw: unknown): string {
  if (typeof raw !== 'string') return 'n/a';
  const trimmed = raw.slice(0, 200).trim();
  if (!trimmed || trimmed.toLowerCase() === 'unknown') return 'n/a';
  const match = trimmed.match(/\bup\s+([^,\n\r]{1,120})(?:,\s+\d+\s+user|,\s+load average|$)/i);
  const clean = (match ? match[1] : trimmed).trim();
  return clean.replace(/\b(\d{1,2}):(\d{2})\b/, (_, h, m) => {
    const hours = parseInt(h, 10);
    const mins = parseInt(m, 10);
    if (hours === 0 && mins > 0) return `${mins} min`;
    if (mins > 0) return `${hours} h ${mins} min`;
    return `${hours} hours`;
  }) || 'n/a';
}
