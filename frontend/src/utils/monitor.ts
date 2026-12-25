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
    return !PSEUDO_FS_PREFIXES.some(prefix => mount.startsWith(prefix));
  });
}

/** Only the time, without the users and the load that `uptime` adds. */
export function formatUptime(raw?: string | null): string {
  if (!raw || raw.toLowerCase() === 'unknown') return 'n/a';
  const match = raw.match(/\bup\s+(.*?)(?:,\s+\d+\s+user|,\s+load average|$)/);
  const clean = (match ? match[1] : raw).trim();
  return clean.replace(/\b(\d{1,2}):(\d{2})\b/, (_, h) => `${parseInt(h, 10)} hours`) || 'n/a';
}
