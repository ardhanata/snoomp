export interface SharedCredential {
  id: string;
  name: string;
  kind: 'ssh' | 'snmp' | 'winrm';
  username: string | null;
  allowed_hosts: string[];
  /** Names of the secrets that exist */
  secrets: string[];
  monitors: number;
  updated_by: string | null;
  updated_at: string;
}

const toNumber = (ip: string): number | null => {
  const parts = ip.split('.');
  if (parts.length !== 4 || !parts.every(p => /^\d{1,3}$/.test(p) && Number(p) < 256)) return null;
  return parts.reduce((sum, p) => sum * 256 + Number(p), 0);
};

/** Same rule as the server (models/credential.py), to show what fits. The server decides. */
export const permits = (rules: string[], host: string): boolean => {
  const name = (host || '').trim().toLowerCase().replace(/\.$/, '');
  const address = toNumber(name);
  return rules.some(raw => {
    const rule = raw.toLowerCase();
    if (rule === name) return true;
    if (address === null) return rule.startsWith('*.') && name.endsWith(rule.slice(1));
    const [base, bits] = rule.split('/');
    const start = toNumber(base);
    if (start === null || !bits) return false;
    const size = 2 ** (32 - Number(bits));
    return Math.floor(address / size) === Math.floor(start / size);
  });
};
