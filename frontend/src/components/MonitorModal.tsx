import '../styles/incidents.css';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { plural } from '../utils/plural';
import { ArrowLeft, Bell, Plus } from '@phosphor-icons/react';
import { confirmAction } from './ConfirmDialog';
import NotificationDialog, { NotificationItem } from './NotificationDialog';
import { permits, SharedCredential } from '../lib/credentials';
import { DEFAULT_SETTINGS, DefaultsSettings, FAILED_CHECKS_HINT, MAX_FAILED_CHECKS, REDACTED, isFailedChecks } from '../lib/settings';
import { formatDuration } from '../utils/time';
import { normalizeTags, normalizeTag, tagEquals, tagIncludes, SITE_TAGS, isSiteTag } from '../utils/tags';

interface MonitorModalProps {
  isOpen: boolean;
  /** Fleet-wide thresholds, shown as the placeholder for each blank field. */
  globalThresholds?: Partial<Record<string, number | null>>;
  /** Starting values for a new monitor, and the general number of failed checks. */
  defaults?: DefaultsSettings;
  onClose: () => void;
  onSave: (data: any) => void;
  editingMonitor?: any;
  token: string | null;
  existingTags: string[];
  canManageChannels: boolean;
  onToast?: (msg: string) => void;
}

/** The parts of config_json that this form shows and saves. */
const FORM_KEYS = new Set([
  'notifications', 'notification_ids', 'thresholds', 'retries', 'scheme', 'method', 'ignore_tls', 'timeout', 'community',
  'username', 'password', 'private_key', 'host_key', 'resolve_type', 'dns_server', 'connection_string', 'query',
  'auth_method', 'use_ssl', 'services',
]);

function parseCsvRows(input: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = '';
  let inQuotes = false;

  for (let i = 0; i < input.length; i++) {
    const ch = input[i];
    if (inQuotes) {
      if (ch === '"') {
        if (input[i + 1] === '"') {
          field += '"';
          i++;
        } else {
          inQuotes = false;
        }
      } else {
        field += ch;
      }
      continue;
    }

    if (ch === '"') {
      inQuotes = true;
    } else if (ch === ',') {
      row.push(field);
      field = '';
    } else if (ch === '\r') {
      if (input[i + 1] === '\n') i++;
      row.push(field);
      field = '';
      if (row.some(col => col.trim() !== '')) rows.push(row);
      row = [];
    } else if (ch === '\n') {
      row.push(field);
      field = '';
      if (row.some(col => col.trim() !== '')) rows.push(row);
      row = [];
    } else {
      field += ch;
    }
  }

  row.push(field);
  if (row.some(col => col.trim() !== '')) rows.push(row);
  return rows;
}

const CSV_COL_BOUNDS: Record<string, [number, number]> = {
  snmp: [2, 5],
  ssh: [2, 6],
  winrm: [2, 7],
  http: [2, 8],
  ping: [2, 3],
  tcp: [2, 4],
  dns: [2, 5],
  db: [2, 4],
  mongodb: [2, 3],
  redis: [2, 3],
  push: [1, 2],
};

const MonitorModal: React.FC<MonitorModalProps> = ({ 
  isOpen, 
  globalThresholds = {},
  defaults = DEFAULT_SETTINGS.defaults,
  onClose, 
  onSave, 
  editingMonitor,
  token,
  existingTags,
  canManageChannels,
  onToast
}) => {
  const [name, setName] = useState('');
  const [type, setType] = useState('http');
  const [host, setHost] = useState('');
  const [port, setPort] = useState<number | ''>('');
  const [path, setPath] = useState('');
  const [checkInterval, setCheckInterval] = useState(60);
  const [enabled, setEnabled] = useState(true);
  const [tagsStr, setTagsStr] = useState('');
  
  const [scheme, setScheme] = useState('http');
  const [method, setMethod] = useState('GET');
  const [ignoreTls, setIgnoreTls] = useState(false);
  const [timeoutSeconds, setTimeoutSeconds] = useState(10);
  const [sshUser, setSshUser] = useState('root');
  const [sshPassword, setSshPassword] = useState('');
  const [sshKey, setSshKey] = useState('');
  const [sshHostKey, setSshHostKey] = useState('');
  const [winrmAuth, setWinrmAuth] = useState('ntlm');
  const [winrmUseSsl, setWinrmUseSsl] = useState(true);
  const [winrmServices, setWinrmServices] = useState('');
  const [snmpCommunity, setSnmpCommunity] = useState('public');
  /** Shared credential in place of the own fields. '' is none. */
  const [credentialId, setCredentialId] = useState('');
  /** null until the server sent them. */
  const [credentials, setCredentials] = useState<SharedCredential[] | null>(null);
  const [dnsType, setDnsType] = useState('A');
  const [dnsServer, setDnsServer] = useState('');
  const [dbConnStr, setDbConnStr] = useState('');
  const [dbQuery, setDbQuery] = useState('SELECT 1');
  /* Per-monitor alarm overrides. Kept as strings so "" reads as "inherit the
     fleet value" rather than being coerced to 0. */
  const [thresholds, setThresholds] = useState<Record<string, string>>({});
  /** Failed checks in a row before an alert, as typed. '' uses the general number. */
  const [failedChecks, setFailedChecks] = useState('');
  
  const [appriseUri, setAppriseUri] = useState('');
  const [availableNotifications, setAvailableNotifications] = useState<NotificationItem[]>([]);
  const [selectedNotificationIds, setSelectedNotificationIds] = useState<string[]>([]);
  const [isNotifDialogOpen, setIsNotifDialogOpen] = useState(false);
  const [selectedNotification, setSelectedNotification] = useState<NotificationItem | null>(null);
  const [showAdvancedApprise, setShowAdvancedApprise] = useState(false);

  const [testStatus, setTestStatus] = useState<'idle' | 'testing' | 'success' | 'failed'>('idle');
  const [testMessage, setTestMessage] = useState('');
  
  const csvFileRef = React.useRef<HTMLInputElement>(null);
  const dirtyRef = useRef(false);
  const [csvImporting, setCsvImporting] = useState(false);
  const [csvMonitors, setCsvMonitors] = useState<any[]>([]);
  const [csvLoadedInfo, setCsvLoadedInfo] = useState<string | null>(null);

  useEffect(() => {
    dirtyRef.current = false;
  }, [editingMonitor, isOpen]);

  const requestClose = useCallback(async () => {
    if (dirtyRef.current && !(await confirmAction({
      title: 'Discard what you entered?',
      body: 'The changes are not saved.',
      action: 'Discard changes',
    }))) return;
    dirtyRef.current = false;
    onClose();
  }, [onClose]);

  useEffect(() => {
    if (!isOpen || isNotifDialogOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      requestClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [isOpen, isNotifDialogOpen, requestClose]);

  const parseHostFromUri = (uri: string, defaultHost: string) => {
    const trimmed = uri.trim();
    if (!trimmed || trimmed === REDACTED) return defaultHost;
    try {
      const schemeIdx = trimmed.indexOf('://');
      if (schemeIdx === -1) {
        const kwMatch = trimmed.match(/(?:^|\s)host\s*=\s*(?:'([^']*)'|"([^"]*)"|([^\s]+))/i);
        const kwHost = (kwMatch?.[1] ?? kwMatch?.[2] ?? kwMatch?.[3] ?? '').trim();
        return kwHost || defaultHost;
      }
      const afterScheme = trimmed.slice(schemeIdx + 3);
      const authorityEnd = afterScheme.search(/[/?#]/);
      const authority = authorityEnd === -1 ? afterScheme : afterScheme.slice(0, authorityEnd);
      // Take the slice after the last '@' so passwords containing '@' do not leak into host.
      const atIdx = authority.lastIndexOf('@');
      const hostPort = (atIdx === -1 ? authority : authority.slice(atIdx + 1)).trim();
      if (!hostPort) return defaultHost;
      if (hostPort.startsWith('[')) {
        const closeBracket = hostPort.indexOf(']');
        if (closeBracket === -1) return defaultHost;
        return hostPort.slice(0, closeBracket + 1);
      }
      const firstHost = hostPort.split(',')[0].trim();
      const colonIdx = firstHost.lastIndexOf(':');
      return (colonIdx === -1 ? firstHost : firstHost.slice(0, colonIdx)).trim() || defaultHost;
    } catch {
      return defaultHost;
    }
  };

  const getEffectiveHost = () => {
    if (type === 'db' || type === 'mongodb' || type === 'redis') {
      if (dbConnStr === REDACTED) {
        return editingMonitor?.host || host.trim() || 'database-server';
      }
      return parseHostFromUri(dbConnStr, editingMonitor?.host || 'database-server');
    }
    return host.trim();
  };

  const handleClearCsv = () => {
    setCsvMonitors([]);
    setCsvLoadedInfo(null);
    if (csvFileRef.current) csvFileRef.current.value = '';
  };

  const handleTypeChange = (newType: string) => {
    setType(newType);
    if (newType === 'winrm') {
      setWinrmAuth('ntlm');
      setWinrmUseSsl(true);
      setWinrmServices('');
      setIgnoreTls(false);
      setSshUser('');
      setSshPassword('');
    } else if (newType === 'ssh') {
      setSshUser('root');
      setSshPassword('');
    }
    handleClearCsv();
  };

  // Static CSV schema map per monitor type
  const CSV_CONFIG: Record<string, { formatText: string; headers: string; sample: string }> = {
    snmp: { formatText: 'name, ip/hostname, port, snmp_community_string, check_interval', headers: 'name,host,port,community,check_interval', sample: 'Router SNMP,192.168.1.1,161,public,60' },
    ssh: { formatText: 'name, ip/hostname, port, ssh_username, ssh_password, check_interval', headers: 'name,host,port,username,password,check_interval', sample: 'Linux VM,10.0.0.5,22,root,secretpassword,60' },
    winrm: { formatText: 'name, ip/hostname, port, username, password, auth_method, check_interval', headers: 'name,host,port,username,password,auth_method,check_interval', sample: 'Windows Server,10.0.0.10,5986,DOMAIN\\monitor,secretpassword,ntlm,60' },
    http: { formatText: 'name, ip/hostname, port, path, scheme(http/https), method(GET/POST/PUT), ignore_tls(true/false), check_interval', headers: 'name,host,port,path,scheme,method,ignore_tls,check_interval', sample: 'Google DNS API,google.com,,/,,GET,false,60' },
    ping: { formatText: 'name, ip/hostname, check_interval', headers: 'name,host,check_interval', sample: 'Google DNS Ping,8.8.8.8,60' },
    tcp: { formatText: 'name, ip/hostname, port, check_interval', headers: 'name,host,port,check_interval', sample: 'Web HTTP Port,127.0.0.1,80,60' },
    dns: { formatText: 'name, ip/hostname, resolve_type(A/AAAA/CNAME/MX/TXT), dns_server, check_interval', headers: 'name,host,resolve_type,dns_server,check_interval', sample: 'Cloudflare DNS Lookup,one.one.one.one,A,1.1.1.1,60' },
    db: { formatText: 'name, connection_string, verification_query, check_interval', headers: 'name,connection_string,query,check_interval', sample: 'App DB check,postgresql://postgres:postgres@localhost:5432/postgres,SELECT 1,60' },
    mongodb: { formatText: 'name, connection_string, check_interval', headers: 'name,connection_string,check_interval', sample: 'App MongoDB,mongodb://user:pass@localhost:27017/mydb,60' },
    redis: { formatText: 'name, connection_string, check_interval', headers: 'name,connection_string,check_interval', sample: 'App Redis,redis://:password@localhost:6379/0,60' },
    push: { formatText: 'name, check_interval', headers: 'name,check_interval', sample: 'Cron Backup Job,120' },
  };

  const getCsvFormatText = () => CSV_CONFIG[type]?.formatText || 'name, host, check_interval';

  const handleDownloadSampleCsv = () => {
    const cfg = CSV_CONFIG[type] || { headers: 'name,host,check_interval', sample: 'Default Monitor,localhost,60' };
    const csvContent = `${cfg.headers}\n${cfg.sample}`;
    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.setAttribute('href', url);
    link.setAttribute('download', `sample_${type}_monitor.csv`);
    link.style.visibility = 'hidden';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  const loadNotifications = async (): Promise<NotificationItem[]> => {
    try {
      const apiOrigin = (import.meta.env.VITE_API_URL || '').replace(/\/$/, '');
      const res = await fetch(`${apiOrigin}/api/notifications`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (res.ok) {
        const data = await res.json();
        setAvailableNotifications(data);
        return data;
      }
    } catch (e) {
      console.error('Failed to load notifications:', e);
    }
    return [];
  };

  const handleToggleNotification = (id: string) => {
    setSelectedNotificationIds(prev =>
      prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]
    );
  };

  // Load editing monitor properties
  useEffect(() => {
    if (editingMonitor) {
      setName(editingMonitor.name || '');
      setType(editingMonitor.type || 'http');
      setHost(editingMonitor.host || '');
      setPort(editingMonitor.port || '');
      setPath(editingMonitor.path || '');
      setCheckInterval(editingMonitor.check_interval || 60);
      setEnabled(editingMonitor.enabled !== false);
      setTagsStr(editingMonitor.tags ? editingMonitor.tags.join(', ') : '');
      
      const cfg = editingMonitor.config_json || {};
      setScheme(cfg.scheme || 'http');
      setMethod(cfg.method || 'GET');
      setIgnoreTls(!!cfg.ignore_tls);
      setTimeoutSeconds(cfg.timeout || 10);
      setSshUser(cfg.username || (editingMonitor.type === 'winrm' ? '' : 'root'));
      setSshPassword(cfg.password || '');
      setSshKey(cfg.private_key || '');
      setSshHostKey(cfg.host_key || '');
      setWinrmAuth(cfg.auth_method || 'ntlm');
      setWinrmUseSsl(cfg.use_ssl !== false);
      setWinrmServices(Array.isArray(cfg.services) ? cfg.services.join('\n') : '');
      setSnmpCommunity(cfg.community || 'public');
      setCredentialId(editingMonitor.credential_id || '');
      setDnsType(cfg.resolve_type || 'A');
      setDnsServer(cfg.dns_server || '');
      setDbConnStr(cfg.connection_string || '');
      setDbQuery(cfg.query || 'SELECT 1');
      setThresholds(
        Object.fromEntries(
          Object.entries(cfg.thresholds || {}).map(([k, v]) => [k, v === null || v === undefined ? '' : String(v)]),
        ),
      );
      
      setFailedChecks(cfg.retries === null || cfg.retries === undefined ? '' : String(Number(cfg.retries) + 1));

      const alerts = cfg.notifications || [];
      if (alerts.length > 0) {
        const primary = alerts[0];
        setAppriseUri(primary.apprise_uri || '');
      } else {
        setAppriseUri('');
      }
    } else {
      setName('');
      setType(defaults.monitor_type || 'http');
      setHost('');
      setPort('');
      setPath('');
      setCheckInterval(defaults.check_interval);
      setEnabled(true);
      setTagsStr(defaults.environment_tag);
      setScheme('http');
      setMethod('GET');
      setIgnoreTls(false);
      setTimeoutSeconds(defaults.request_timeout);
      setSshUser('root');
      setSshPassword('');
      setSshKey('');
      setSshHostKey('');
      setWinrmAuth('ntlm');
      setWinrmUseSsl(true);
      setWinrmServices('');
      setSnmpCommunity('public');
      setCredentialId('');
      setDnsType('A');
      setDnsServer('');
      setDbConnStr('');
      setDbQuery('SELECT 1');
      setThresholds({});
      setFailedChecks('');
      setAppriseUri('');
    }

    setTestStatus('idle');
    setTestMessage('');
    setCsvMonitors([]);
    setCsvLoadedInfo(null);

    if (isOpen) {
      fetch(`${(import.meta.env.VITE_API_URL || '').replace(/\/$/, '')}/api/credentials`, { headers: { Authorization: `Bearer ${token}` } })
        .then(res => (res.ok ? res.json() : null)).then(setCredentials).catch(() => setCredentials(null));
      loadNotifications().then((notifs) => {
        if (editingMonitor) {
          const cfg = editingMonitor.config_json || {};
          if (Array.isArray(cfg.notification_ids)) {
            setSelectedNotificationIds(cfg.notification_ids);
          } else {
            // Fall back to globally default channels
            setSelectedNotificationIds(notifs.filter(n => n.is_default && n.id).map(n => n.id!));
          }
        } else {
          setSelectedNotificationIds(notifs.filter(n => n.is_default && n.id).map(n => n.id!));
        }
      });
    }
  }, [editingMonitor, isOpen]);

  const handleCsvBulkImport = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setCsvImporting(true);
    const reader = new FileReader();
    reader.onload = async (event) => {
      const text = event.target?.result as string;
      if (!text) { setCsvImporting(false); return; }
      const rows = parseCsvRows(text.replace(/^\uFEFF/, ''));
      if (rows.length === 0) {
        setCsvMonitors([]);
        setCsvLoadedInfo('No rows found in the CSV file.');
        setCsvImporting(false);
        if (csvFileRef.current) csvFileRef.current.value = '';
        return;
      }
      const startIdx = rows[0][0]?.trim().toLowerCase() === 'name' ? 1 : 0;
      const [minCols, maxCols] = CSV_COL_BOUNDS[type] || [2, 8];
      const parseInterval = (raw?: string) => {
        const n = raw?.trim() ? parseInt(raw, 10) : NaN;
        return Number.isFinite(n) && n > 0 ? n : Number(checkInterval);
      };
      const parsed: any[] = [];
      let skipped = 0;

      for (let i = startIdx; i < rows.length; i++) {
        const cols = rows[i];
        if (cols.length < minCols || cols.length > maxCols) {
          skipped++;
          continue;
        }
        const nameVal = cols[0]?.trim();
        const hostVal = cols[1]?.trim();
        if (!nameVal || (type !== 'push' && !hostVal)) {
          skipped++;
          continue;
        }
        const item: any = { name: nameVal, type, config_json: {} };

        if (type === 'snmp') {
          item.host = hostVal;
          item.port = cols[2]?.trim() ? parseInt(cols[2], 10) : 161;
          item.config_json.community = cols[3]?.trim() || 'public';
          item.check_interval = parseInterval(cols[4]);
        } else if (type === 'ssh') {
          item.host = hostVal;
          item.port = cols[2]?.trim() ? parseInt(cols[2], 10) : 22;
          item.config_json.username = cols[3]?.trim() || 'root';
          item.config_json.password = cols[4]?.trim() || undefined;
          item.check_interval = parseInterval(cols[5]);
        } else if (type === 'winrm') {
          item.host = hostVal;
          item.port = cols[2]?.trim() ? parseInt(cols[2], 10) : 5986;
          item.config_json.username = cols[3]?.trim() || '';
          item.config_json.password = cols[4]?.trim() || undefined;
          item.config_json.auth_method = cols[5]?.trim().toLowerCase() || 'ntlm';
          item.config_json.use_ssl = item.port !== 5985;
          item.check_interval = parseInterval(cols[6]);
        } else if (type === 'http') {
          let cleanHost = hostVal;
          let parsedScheme = cols[4]?.trim() || 'http';
          if (cleanHost.toLowerCase().startsWith('http://')) {
            cleanHost = cleanHost.substring(7);
            parsedScheme = 'http';
          } else if (cleanHost.toLowerCase().startsWith('https://')) {
            cleanHost = cleanHost.substring(8);
            parsedScheme = 'https';
          }
          let parsedPath = cols[3]?.trim() || '/';
          if (cleanHost.includes('/')) {
            const parts = cleanHost.split('/');
            cleanHost = parts[0];
            if (!cols[3]?.trim()) {
              parsedPath = '/' + parts.slice(1).join('/');
            }
          }
          item.host = cleanHost;
          item.port = cols[2]?.trim() ? parseInt(cols[2], 10) : null;
          item.path = parsedPath;
          item.config_json.scheme = parsedScheme;
          item.config_json.method = cols[5]?.trim() || 'GET';
          item.config_json.ignore_tls = cols[6]?.trim().toLowerCase() === 'true';
          item.check_interval = parseInterval(cols[7]);
        } else if (type === 'ping') {
          item.host = hostVal;
          item.check_interval = parseInterval(cols[2]);
        } else if (type === 'tcp') {
          item.host = hostVal;
          item.port = cols[2]?.trim() ? parseInt(cols[2], 10) : 80;
          item.check_interval = parseInterval(cols[3]);
        } else if (type === 'dns') {
          item.host = hostVal;
          item.config_json.resolve_type = cols[2]?.trim() || 'A';
          item.config_json.dns_server = cols[3]?.trim() || undefined;
          item.check_interval = parseInterval(cols[4]);
        } else if (type === 'db') {
          const queryVal = cols[2]?.trim() || 'SELECT 1';
          if (!/^SELECT\b/i.test(queryVal)) {
            skipped++;
            continue;
          }
          item.host = parseHostFromUri(hostVal, 'postgresql-db');
          item.config_json.connection_string = hostVal;
          item.config_json.query = queryVal;
          item.check_interval = parseInterval(cols[3]);
        } else if (type === 'mongodb') {
          item.host = parseHostFromUri(hostVal, 'mongodb-db');
          item.config_json.connection_string = hostVal;
          item.check_interval = parseInterval(cols[2]);
        } else if (type === 'redis') {
          item.host = parseHostFromUri(hostVal, 'redis-cache');
          item.config_json.connection_string = hostVal;
          item.check_interval = parseInterval(cols[2]);
        } else if (type === 'push') {
          item.host = 'passive-push';
          item.check_interval = parseInterval(cols[1]);
        }
        parsed.push(item);
      }
      setCsvMonitors(parsed);
      setCsvLoadedInfo(
        skipped > 0
          ? `Loaded ${plural(parsed.length, 'monitor')} from the CSV file (skipped ${plural(skipped, 'invalid row')}).`
          : `Loaded ${plural(parsed.length, 'monitor')} from the CSV file.`,
      );
      setCsvImporting(false);
      if (csvFileRef.current) csvFileRef.current.value = '';
    };
    reader.readAsText(file);
  };

  const ENV_TAG_KEYWORDS = ['prod', 'production', 'staging', 'stag', 'dev', 'development', 'test', 'uat'];
  const isReservedTag = (t: string) => ENV_TAG_KEYWORDS.includes(t.toLowerCase()) || isSiteTag(t);

  const getCurrentTagsList = () => normalizeTags(tagsStr);

  const handleToggleEnvTag = (envName: string) => {
    const normEnv = normalizeTag(envName);
    let list = getCurrentTagsList();
    const existingIdx = list.findIndex(t => tagEquals(t, normEnv) || (normEnv === 'staging' && t === 'stag'));
    if (existingIdx >= 0) {
      list.splice(existingIdx, 1);
    } else {
      list.push(normEnv);
    }
    setTagsStr(list.join(', '));
  };

  const handleToggleSiteTag = (site: string) => {
    const list = getCurrentTagsList();
    const wasActive = tagIncludes(list, site);
    const next = list.filter(t => !isSiteTag(t));
    if (!wasActive) next.push(site);
    setTagsStr(next.join(', '));
  };

  const handleToggleGroupTag = (groupTag: string) => {
    const normGrp = normalizeTag(groupTag);
    let list = getCurrentTagsList();
    const existingIdx = list.findIndex(t => tagEquals(t, normGrp));
    if (existingIdx >= 0) {
      list.splice(existingIdx, 1);
    } else {
      list.push(normGrp);
    }
    setTagsStr(list.join(', '));
  };

  const handleTestConnection = async () => {
    setTestStatus('testing');
    setTestMessage('');
    const notifications: any[] = [];
    if (appriseUri.trim() !== '') {
      notifications.push({ apprise_uri: appriseUri.trim() });
    }
    const config_json: any = { notifications };
    if (type === 'http') {
      config_json.scheme = scheme;
      config_json.method = method;
      config_json.ignore_tls = ignoreTls;
      config_json.timeout = timeoutSeconds;
    } else if (type === 'snmp') {
      config_json.community = snmpCommunity;
    } else if (type === 'ssh') {
      config_json.username = sshUser;
      config_json.password = sshPassword || undefined;
      config_json.private_key = sshKey || undefined;
      config_json.host_key = sshHostKey.trim() || undefined;
    } else if (type === 'winrm') {
      config_json.username = sshUser;
      config_json.password = sshPassword || undefined;
      config_json.auth_method = winrmAuth;
      config_json.use_ssl = winrmUseSsl;
      config_json.ignore_tls = ignoreTls;
      config_json.services = winrmServices.split(/[\n,]+/).map(s => s.trim()).filter(Boolean);
    } else if (type === 'dns') {
      config_json.resolve_type = dnsType;
      config_json.dns_server = dnsServer || undefined;
    } else if (type === 'db' || type === 'mongodb' || type === 'redis') {
      config_json.connection_string = dbConnStr;
      config_json.query = dbQuery;
    }
    // Extract host string even for URI-based database monitors
    const effectiveHost = getEffectiveHost();
    const payload = {
      name,
      type,
      host: effectiveHost,
      port: port === '' ? null : Number(port),
      path: path.trim() || null,
      check_interval: Number(checkInterval),
      enabled,
      tags: normalizeTags(tagsStr),
      config_json,
      credential_id: sentCredentialId
    };
    const controller = new AbortController();
    const timeoutTimer = setTimeout(() => controller.abort(), 20000);
    try {
      const apiOrigin = (import.meta.env.VITE_API_URL || '').replace(/\/$/, '');
      const testUrl = `${apiOrigin}/api/targets/test${editingMonitor?.id ? `?target_id=${editingMonitor.id}` : ''}`;
      const response = await fetch(testUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
        body: JSON.stringify(payload),
        signal: controller.signal
      });
      clearTimeout(timeoutTimer);
      const data = await response.json();
      if (response.ok && data.status !== 'down') {
        setTestStatus('success');
        setTestMessage(`UP! Response: ${data.response_time_ms ? data.response_time_ms.toFixed(1) : 0} ms`);
      } else {
        setTestStatus('failed');
        setTestMessage(data.error || (typeof data.detail === 'string' && data.detail) || 'Connection failed');
      }
    } catch (err: any) {
      clearTimeout(timeoutTimer);
      setTestStatus('failed');
      if (err.name === 'AbortError') {
        setTestMessage('No answer in 20 seconds. Examine the address and the password.');
      } else {
        setTestMessage(err.message || 'Network error');
      }
    }
  };

  /** What the form does not show, such as headers set through the API: an edit must not delete it. */
  const usable = (credentials ?? []).filter(c => c.kind === type);
  const shared = csvMonitors.length ? undefined : usable.find(c => c.id === credentialId);
  // Without the list, the field is not sent and the server keeps the credential of the monitor.
  const sentCredentialId = credentials ? shared?.id ?? null : undefined;

  const keptConfig = () => {
    if (!editingMonitor || editingMonitor.type !== type) return {};
    return Object.fromEntries(Object.entries(editingMonitor.config_json || {}).filter(
      ([key]) => !FORM_KEYS.has(key) || (key === 'timeout' && type !== 'http')));
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const notifications: any[] = [];
    if (appriseUri.trim() !== '') {
      notifications.push({ apprise_uri: appriseUri.trim() });
    }
    const base_config_json: any = {
      ...keptConfig(),
      notifications,
      notification_ids: selectedNotificationIds
    };

    // Only send keys the user actually filled in. An empty string here would
    // be stored as a real override and silently disable the fleet default.
    const thresholdOverrides = Object.fromEntries(
      Object.entries(thresholds)
        .map(([k, v]) => [k, v.trim().replace(',', '.')])
        .filter(([, v]) => v !== '' && Number.isFinite(Number(v)))
        .map(([k, v]) => [k, Number(v)]),
    );
    if (Object.keys(thresholdOverrides).length > 0) {
      base_config_json.thresholds = thresholdOverrides;
    }
    if (isFailedChecks(failedChecks)) base_config_json.retries = Number(failedChecks) - 1;
    if (type === 'http') {
      base_config_json.scheme = scheme;
      base_config_json.method = method;
      base_config_json.ignore_tls = ignoreTls;
      base_config_json.timeout = timeoutSeconds;
    } else if (type === 'snmp') {
      base_config_json.community = snmpCommunity;
    } else if (type === 'ssh') {
      base_config_json.username = sshUser;
      base_config_json.password = sshPassword || undefined;
      base_config_json.private_key = sshKey || undefined;
      base_config_json.host_key = sshHostKey.trim() || undefined;
    } else if (type === 'winrm') {
      base_config_json.username = sshUser;
      base_config_json.password = sshPassword || undefined;
      base_config_json.auth_method = winrmAuth;
      base_config_json.use_ssl = winrmUseSsl;
      base_config_json.ignore_tls = ignoreTls;
      base_config_json.services = winrmServices.split(/[\n,]+/).map(s => s.trim()).filter(Boolean);
    } else if (type === 'dns') {
      base_config_json.resolve_type = dnsType;
      base_config_json.dns_server = dnsServer || undefined;
    } else if (type === 'db' || type === 'mongodb' || type === 'redis') {
      base_config_json.connection_string = dbConnStr;
      if (type === 'db') base_config_json.query = dbQuery;
    }
    const sharedTags = normalizeTags(tagsStr);
    if (csvMonitors.length > 0) {
      const apiOrigin = (import.meta.env.VITE_API_URL || '').replace(/\/$/, '');
      Promise.all(csvMonitors.map(m => {
        const payload = {
          name: m.name,
          type: m.type || type,
          host: m.host,
          port: m.port ?? null,
          path: m.path ?? null,
          check_interval: m.check_interval ?? Number(checkInterval),
          enabled,
          tags: sharedTags,
          config_json: { ...base_config_json, ...m.config_json, notifications }
        };
        return fetch(`${apiOrigin}/api/targets`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
          body: JSON.stringify(payload)
        });
      })).then((results) => {
        const successes = results.filter(r => r.ok).length;
        const failures = results.length - successes;
        const msg = `Import complete: ${plural(successes, 'monitor')} created, ${failures} not created.`;
        if (onToast) onToast(msg); else alert(msg);
        handleClearCsv();
        onClose();
        if (successes > 0) onSave(null);
      }).catch(() => {
        const msg = 'The import did not complete.';
        if (onToast) onToast(msg); else alert(msg);
      });
    } else {
      const resolvedHost = getEffectiveHost();
      const payload = {
        name,
        type,
        host: resolvedHost,
        port: port === '' ? null : Number(port),
        path: path.trim() || null,
        check_interval: Number(checkInterval),
        enabled,
        tags: sharedTags,
        config_json: base_config_json,
        credential_id: sentCredentialId
      };
      onSave(payload);
    }
  };

  const waitSeconds = (isFailedChecks(failedChecks) ? Number(failedChecks) - 1 : defaults.retries) * Number(checkInterval);
  const reportsResources = ['snmp', 'ssh', 'winrm', 'push'].includes(type);
  const thresholdFields: [string, string, string][] = [
    ...(reportsResources ? [
      ['cpu_warn', 'CPU warning', '%'],
      ['cpu_crit', 'CPU critical', '%'],
      ['mem_warn', 'Memory warning', '%'],
      ['mem_crit', 'Memory critical', '%'],
      ['disk_warn', 'Disk warning', '%'],
      ['disk_crit', 'Disk critical', '%'],
    ] as [string, string, string][] : []),
    ['latency_warn', 'Latency warning', 'ms'],
    ['latency_crit', 'Latency critical', 'ms'],
  ];
  const overrideCount = Object.values(thresholds).filter(v => (v ?? '').trim() !== '').length;
  const availableGroupTags = (existingTags && existingTags.length > 0)
    ? normalizeTags(existingTags.filter(t => !isReservedTag(t)))
    : ['soa', 'mis', 'db', 'http', 'server'];

  // Guard must remain after all hooks to prevent conditional render violations
  if (!isOpen) return null;

  return (
    <section className="monitor-form-page" aria-labelledby="monitor-modal-title">
      <header className="monitor-form-header">
        <button
          type="button"
          className="secondary monitor-form-back"
          onClick={requestClose}
        >
          <ArrowLeft size={16} aria-hidden="true" />
          Back
        </button>
        <div className="monitor-form-heading">
          <h1 id="monitor-modal-title">{editingMonitor ? 'Edit monitor' : 'Add monitor'}</h1>
          <p className="monitor-form-subtitle">
            {editingMonitor
              ? `${editingMonitor.name} (${String(editingMonitor.type || '').toUpperCase()})`
              : 'Configure endpoint, protocol, thresholds, and alerting.'}
          </p>
        </div>
      </header>

      <form
        className="monitor-form-shell"
        onSubmit={handleSubmit}
        onInput={() => { dirtyRef.current = true; }}
        onChange={() => { dirtyRef.current = true; }}
      >
        <div className="monitor-form-grid">
          <div className="monitor-form-col">
            <div className="monitor-form-card">
              <h2 className="monitor-form-card-title">Endpoint &amp; connection</h2>
              <div className="form-row">
                <div className="form-group">
                  <label htmlFor="monitor-name">Monitor name *</label>
                  <input
                    id="monitor-name"
                    type="text"
                    required={csvMonitors.length === 0}
                    disabled={csvMonitors.length > 0}
                    placeholder={csvMonitors.length > 0 ? 'Bulk CSV loaded' : 'e.g. My Website API'}
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                  />
                </div>

                <div className="form-group">
                  <label htmlFor="monitor-type">Monitor Type *</label>
                  <select id="monitor-type" value={type} onChange={(e) => handleTypeChange(e.target.value)}>
                    <optgroup label="Web and network">
                      <option value="http">HTTP / HTTPS</option>
                      <option value="ping">ICMP Ping</option>
                      <option value="tcp">TCP Port</option>
                      <option value="dns">DNS Query</option>
                    </optgroup>
                    <optgroup label="Server and device">
                      <option value="snmp">SNMP Metrics</option>
                      <option value="ssh">SSH System Metrics</option>
                      <option value="winrm">Windows Server (WinRM / WMI)</option>
                    </optgroup>
                    <optgroup label="Database">
                      <option value="db">PostgreSQL Database</option>
                      <option value="mongodb">MongoDB Database</option>
                      <option value="redis">Redis Cache Server</option>
                    </optgroup>
                    <optgroup label="Push">
                      <option value="push">Push Heartbeat (Passive)</option>
                    </optgroup>
                  </select>
                </div>
              </div>

              {!(type === 'db' || type === 'mongodb' || type === 'redis') && (
                <div className="form-group">
                  <label htmlFor="monitor-host">Hostname / IP / URL *</label>
                  <input
                    id="monitor-host"
                    type="text"
                    autoComplete="off"
                    spellCheck="false"
                    required={csvMonitors.length === 0}
                    disabled={csvMonitors.length > 0}
                    placeholder={csvMonitors.length > 0 ? 'Bulk CSV loaded' : (type === 'http' ? 'example.com' : '192.168.1.100')}
                    value={host}
                    onChange={(e) => setHost(e.target.value)}
                  />
                </div>
              )}

              <div className="form-row">
                {!(type === 'db' || type === 'mongodb' || type === 'redis') && (
                  <div className="form-group">
                    <label htmlFor="monitor-port">Port (Optional)</label>
                    <input
                      id="monitor-port"
                      type="number"
                      inputMode="numeric"
                      disabled={csvMonitors.length > 0}
                      placeholder={csvMonitors.length > 0 ? 'Specified in CSV' : (type === 'ssh' ? '22' : type === 'snmp' ? '161' : type === 'winrm' ? (winrmUseSsl ? '5986' : '5985') : 'Leave empty')}
                      value={csvMonitors.length > 0 ? '' : port}
                      onChange={(e) => setPort(e.target.value === '' ? '' : Number(e.target.value))}
                    />
                  </div>
                )}

                <div className="form-group">
                  <label htmlFor="monitor-interval">Check Interval (seconds)</label>
                  <input
                    id="monitor-interval"
                    type="number"
                    inputMode="numeric"
                    min="10"
                    max="86400"
                    value={checkInterval}
                    onChange={(e) => setCheckInterval(Number(e.target.value))}
                  />
                </div>
              </div>

              <div className="form-group">
                <label htmlFor="monitor-path">Path / Endpoint Path</label>
                <input
                  id="monitor-path"
                  type="text"
                  disabled={csvMonitors.length > 0}
                  placeholder={csvMonitors.length > 0 ? 'Specified in CSV' : 'e.g. /healthz or /api/ping'}
                  value={csvMonitors.length > 0 ? '' : path}
                  onChange={(e) => setPath(e.target.value)}
                />
              </div>

              {type === 'http' && (
                <div className="form-row" style={{ padding: '12px', background: 'var(--surface-raised)', borderRadius: '8px', marginTop: '8px', opacity: csvMonitors.length > 0 ? 0.6 : 1 }}>
                  <div className="form-group">
                    <label htmlFor="monitor-scheme">Scheme</label>
                    <select id="monitor-scheme" value={scheme} disabled={csvMonitors.length > 0} onChange={(e) => setScheme(e.target.value)}>
                      <option value="http">http://</option>
                      <option value="https">https://</option>
                    </select>
                  </div>
                  <div className="form-group">
                    <label htmlFor="monitor-method">HTTP Method</label>
                    <select id="monitor-method" value={method} disabled={csvMonitors.length > 0} onChange={(e) => setMethod(e.target.value)}>
                      <option value="GET">GET</option>
                      <option value="POST">POST</option>
                      <option value="PUT">PUT</option>
                    </select>
                  </div>
                  <div className="form-group">
                    <label htmlFor="monitor-timeout">Request timeout (seconds)</label>
                    <input
                      id="monitor-timeout"
                      type="number"
                      inputMode="numeric"
                      min="1"
                      max="60"
                      required
                      value={timeoutSeconds || ''}
                      onChange={(e) => setTimeoutSeconds(Number(e.target.value))}
                    />
                  </div>
                  <div className="form-group" style={{ gridColumn: 'span 2', display: 'flex', alignItems: 'center', gap: '8px', marginTop: '8px', marginBottom: 0 }}>
                    <input
                      type="checkbox"
                      disabled={csvMonitors.length > 0}
                      style={{ width: 'auto' }}
                      id="ignoreTls"
                      checked={ignoreTls}
                      onChange={(e) => setIgnoreTls(e.target.checked)}
                    />
                    <label htmlFor="ignoreTls" style={{ margin: 0, cursor: csvMonitors.length > 0 ? 'not-allowed' : 'pointer' }}>Ignore certificate errors</label>
                  </div>
                </div>
              )}

              {(type === 'ssh' || type === 'snmp' || type === 'winrm') && usable.length > 0 && !csvMonitors.length ? (
                <div className="form-group" style={{ marginTop: '8px' }}>
                  <label htmlFor="monitor-credential">Credential</label>
                  <select id="monitor-credential" value={shared?.id ?? ''} onChange={(e) => setCredentialId(e.target.value)}>
                    <option value="">Only for this monitor</option>
                    {usable.map(c => <option key={c.id} value={c.id}>{c.name}{c.username ? ` (${c.username})` : ''}</option>)}
                  </select>
                  {shared && getEffectiveHost() && !permits(shared.allowed_hosts, getEffectiveHost()) ? <p className="inc-error" role="alert">This credential does not permit the address {getEffectiveHost()}. An administrator can add it.</p> : null}
                </div>
              ) : null}

              {type === 'snmp' && !shared && (
                <div className="form-group" style={{ padding: '12px', background: 'var(--surface-raised)', borderRadius: '8px', marginTop: '8px', marginBottom: 0, opacity: csvMonitors.length > 0 ? 0.6 : 1 }}>
                  <label htmlFor="monitor-snmp">SNMP Community String</label>
                  <input
                    id="monitor-snmp"
                    type="text"
                    spellCheck="false"
                    disabled={csvMonitors.length > 0}
                    placeholder={csvMonitors.length > 0 ? 'Specified in CSV' : 'public'}
                    value={csvMonitors.length > 0 ? '' : snmpCommunity}
                    onChange={(e) => setSnmpCommunity(e.target.value)}
                  />
                </div>
              )}

              {type === 'ssh' && (
                <div style={{ padding: '12px', background: 'var(--surface-raised)', borderRadius: '8px', marginTop: '8px', opacity: csvMonitors.length > 0 ? 0.6 : 1 }}>
                  {!shared && (
                    <>
                      <div className="form-row">
                        <div className="form-group">
                          <label htmlFor="monitor-ssh-user">SSH Username</label>
                          <input
                            id="monitor-ssh-user"
                            type="text"
                            spellCheck="false"
                            disabled={csvMonitors.length > 0}
                            placeholder={csvMonitors.length > 0 ? 'Specified in CSV' : 'root'}
                            value={csvMonitors.length > 0 ? '' : sshUser}
                            onChange={(e) => setSshUser(e.target.value)}
                          />
                        </div>
                        <div className="form-group">
                          <label htmlFor="monitor-ssh-pass">SSH Password</label>
                          <input
                            id="monitor-ssh-pass"
                            type="password"
                            autoComplete="new-password"
                            disabled={csvMonitors.length > 0}
                            placeholder={csvMonitors.length > 0 ? 'Specified in CSV' : 'Not necessary with an SSH key'}
                            value={csvMonitors.length > 0 ? '' : sshPassword}
                            onChange={(e) => setSshPassword(e.target.value)}
                          />
                        </div>
                      </div>
                      <div className="form-group">
                        <label htmlFor="monitor-ssh-key">SSH Private Key (PEM format)</label>
                        <textarea
                          id="monitor-ssh-key"
                          rows={3}
                          spellCheck="false"
                          disabled={csvMonitors.length > 0}
                          placeholder={csvMonitors.length > 0 ? 'Specified in CSV' : '-----BEGIN OPENSSH PRIVATE KEY-----'}
                          value={csvMonitors.length > 0 ? '' : sshKey}
                          onChange={(e) => setSshKey(e.target.value)}
                          style={{ fontFamily: 'var(--font-mono)', fontSize: '12px' }}
                        />
                      </div>
                    </>
                  )}
                  <div className="form-group" style={{ marginBottom: 0 }}>
                    <label htmlFor="monitor-ssh-host-key">SSH Host Key (Optional)</label>
                    <textarea
                      id="monitor-ssh-host-key"
                      rows={2}
                      spellCheck="false"
                      disabled={csvMonitors.length > 0}
                      placeholder={csvMonitors.length > 0 ? 'Specified in CSV' : 'ssh-ed25519 AAAA... or known_hosts line'}
                      value={csvMonitors.length > 0 ? '' : sshHostKey}
                      onChange={(e) => setSshHostKey(e.target.value)}
                      style={{ fontFamily: 'var(--font-mono)', fontSize: '12px' }}
                    />
                  </div>
                </div>
              )}

              {type === 'winrm' && (
                <div style={{ padding: '12px', background: 'var(--surface-raised)', borderRadius: '8px', marginTop: '8px', opacity: csvMonitors.length > 0 ? 0.6 : 1 }}>
                  {!shared && (
                    <div className="form-row">
                      <div className="form-group">
                        <label htmlFor="monitor-winrm-user">WinRM Username</label>
                        <input
                          id="monitor-winrm-user"
                          type="text"
                          spellCheck="false"
                          autoComplete="off"
                          disabled={csvMonitors.length > 0}
                          placeholder={csvMonitors.length > 0 ? 'Specified in CSV' : 'DOMAIN\\monitor or monitor'}
                          value={csvMonitors.length > 0 ? '' : sshUser}
                          onChange={(e) => setSshUser(e.target.value)}
                        />
                      </div>
                      <div className="form-group">
                        <label htmlFor="monitor-winrm-pass">WinRM Password</label>
                        <input
                          id="monitor-winrm-pass"
                          type="password"
                          autoComplete="new-password"
                          disabled={csvMonitors.length > 0}
                          placeholder={csvMonitors.length > 0 ? 'Specified in CSV' : 'Account password'}
                          value={csvMonitors.length > 0 ? '' : sshPassword}
                          onChange={(e) => setSshPassword(e.target.value)}
                        />
                      </div>
                    </div>
                  )}

                  <div className="form-row">
                    <div className="form-group">
                      <label htmlFor="monitor-winrm-auth">Authentication method</label>
                      <select
                        id="monitor-winrm-auth"
                        value={winrmAuth}
                        disabled={csvMonitors.length > 0}
                        onChange={(e) => setWinrmAuth(e.target.value)}
                      >
                        <option value="ntlm">NTLM</option>
                        <option value="negotiate">Negotiate (Kerberos / NTLM)</option>
                        <option value="basic">Basic</option>
                      </select>
                    </div>
                    <div className="form-group" style={{ display: 'flex', flexDirection: 'column', justifyContent: 'center', gap: '8px' }}>
                      <label style={{ display: 'flex', alignItems: 'center', gap: '8px', margin: 0, cursor: csvMonitors.length > 0 ? 'not-allowed' : 'pointer' }}>
                        <input
                          type="checkbox"
                          disabled={csvMonitors.length > 0}
                          style={{ width: 'auto' }}
                          checked={winrmUseSsl}
                          onChange={(e) => setWinrmUseSsl(e.target.checked)}
                        />
                        <span>Use HTTPS (port 5986)</span>
                      </label>
                      <label style={{ display: 'flex', alignItems: 'center', gap: '8px', margin: 0, cursor: csvMonitors.length > 0 ? 'not-allowed' : 'pointer' }}>
                        <input
                          type="checkbox"
                          disabled={csvMonitors.length > 0}
                          style={{ width: 'auto' }}
                          checked={ignoreTls}
                          onChange={(e) => setIgnoreTls(e.target.checked)}
                        />
                        <span>Ignore TLS certificate errors</span>
                      </label>
                    </div>
                  </div>

                  <div className="form-group" style={{ marginBottom: 0 }}>
                    <label htmlFor="monitor-winrm-services">Windows Services to monitor</label>
                    <textarea
                      id="monitor-winrm-services"
                      rows={3}
                      spellCheck="false"
                      disabled={csvMonitors.length > 0}
                      placeholder={csvMonitors.length > 0 ? 'Specified in CSV' : 'Spooler, W3SVC, MSSQLSERVER'}
                      value={csvMonitors.length > 0 ? '' : winrmServices}
                      onChange={(e) => setWinrmServices(e.target.value)}
                      aria-describedby="monitor-winrm-services-hint"
                      style={{ fontFamily: 'var(--font-mono)', fontSize: '12px' }}
                    />
                    <span id="monitor-winrm-services-hint" style={{ display: 'block', fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                      Comma or newline separated service names, e.g. Spooler, W3SVC, MSSQLSERVER
                    </span>
                  </div>
                </div>
              )}

              {type === 'dns' && (
                <div className="form-row" style={{ padding: '12px', background: 'var(--surface-raised)', borderRadius: '8px', marginTop: '8px', opacity: csvMonitors.length > 0 ? 0.6 : 1 }}>
                  <div className="form-group" style={{ marginBottom: 0 }}>
                    <label htmlFor="monitor-dns-type">Resolve Type</label>
                    <select id="monitor-dns-type" value={dnsType} disabled={csvMonitors.length > 0} onChange={(e) => setDnsType(e.target.value)}>
                      <option value="A">A (IPv4)</option>
                      <option value="AAAA">AAAA (IPv6)</option>
                      <option value="CNAME">CNAME</option>
                      <option value="MX">MX</option>
                      <option value="TXT">TXT</option>
                    </select>
                  </div>
                  <div className="form-group" style={{ marginBottom: 0 }}>
                    <label htmlFor="monitor-dns-server">DNS Server IP (Optional)</label>
                    <input
                      id="monitor-dns-server"
                      type="text"
                      spellCheck="false"
                      disabled={csvMonitors.length > 0}
                      placeholder={csvMonitors.length > 0 ? 'Specified in CSV' : 'e.g. 8.8.8.8'}
                      value={csvMonitors.length > 0 ? '' : dnsServer}
                      onChange={(e) => setDnsServer(e.target.value)}
                    />
                  </div>
                </div>
              )}

              {(type === 'db' || type === 'mongodb' || type === 'redis') && (
                <div style={{ padding: '12px', background: 'var(--surface-raised)', borderRadius: '8px', marginTop: '8px', opacity: csvMonitors.length > 0 ? 0.6 : 1 }}>
                  <div className="form-group" style={{ marginBottom: type === 'db' ? '16px' : 0 }}>
                    <label htmlFor="monitor-db-uri">
                      {type === 'db' ? 'PostgreSQL Connection URI *' : type === 'mongodb' ? 'MongoDB Connection URI *' : 'Redis Connection URI *'}
                    </label>
                    <input
                      id="monitor-db-uri"
                      type="text"
                      spellCheck="false"
                      required={csvMonitors.length === 0}
                      disabled={csvMonitors.length > 0}
                      placeholder={
                        csvMonitors.length > 0 ? 'Specified in CSV' :
                        (type === 'db' ? 'postgresql://user:pass@host:5432/dbname' :
                         type === 'mongodb' ? 'mongodb://user:pass@host:27017/dbname' :
                         'redis://:password@host:6379/0')
                      }
                      value={csvMonitors.length > 0 ? '' : dbConnStr}
                      onChange={(e) => setDbConnStr(e.target.value)}
                    />
                  </div>
                  {type === 'db' && (
                    <div className="form-group" style={{ marginBottom: 0 }}>
                      <label htmlFor="monitor-db-query">Verification Query</label>
                      <input
                        id="monitor-db-query"
                        type="text"
                        spellCheck="false"
                        disabled={csvMonitors.length > 0}
                        placeholder={csvMonitors.length > 0 ? 'Specified in CSV' : 'SELECT 1'}
                        value={csvMonitors.length > 0 ? '' : dbQuery}
                        onChange={(e) => setDbQuery(e.target.value)}
                      />
                    </div>
                  )}
                </div>
              )}
            </div>

            {!editingMonitor && (
              <details className="monitor-form-card" open={csvMonitors.length > 0}>
                <summary className="monitor-form-summary">
                  <span>Bulk import {type.toUpperCase()} monitors via CSV</span>
                  <span className="monitor-form-summary-note">
                    {csvMonitors.length > 0 ? `${plural(csvMonitors.length, 'monitor')} loaded` : 'Optional'}
                  </span>
                </summary>
                <div style={{ marginTop: '12px', display: 'flex', flexDirection: 'column', gap: '8px' }}>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
                    <button
                      type="button"
                      className="secondary"
                      style={{ fontSize: '12px', padding: '6px 12px', borderRadius: '8px', whiteSpace: 'nowrap', border: '1px solid var(--border)' }}
                      onClick={handleDownloadSampleCsv}
                    >
                      Download Template
                    </button>
                    {csvMonitors.length > 0 ? (
                      <button
                        type="button"
                        className="secondary"
                        style={{ fontSize: '12px', padding: '6px 12px', borderRadius: '8px', whiteSpace: 'nowrap', background: 'rgba(var(--down-rgb), 0.15)', color: 'var(--down)', border: '1px solid rgba(var(--down-rgb), 0.3)' }}
                        onClick={handleClearCsv}
                      >
                        Clear CSV
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="secondary"
                        style={{ fontSize: '12px', padding: '6px 12px', borderRadius: '8px', whiteSpace: 'nowrap', border: '1px solid var(--border)' }}
                        onClick={() => csvFileRef.current?.click()}
                        disabled={csvImporting}
                      >
                        {csvImporting ? 'Importing…' : 'Select CSV File'}
                      </button>
                    )}
                    <input
                      ref={csvFileRef}
                      type="file"
                      accept=".csv"
                      style={{ display: 'none' }}
                      onChange={handleCsvBulkImport}
                    />
                  </div>
                  {csvLoadedInfo ? (
                    <div style={{
                      padding: '8px 12px',
                      borderRadius: '4px',
                      fontSize: '12px',
                      fontWeight: '600',
                      background: 'rgba(var(--up-rgb), 0.15)',
                      border: '1px solid rgba(var(--up-rgb), 0.3)',
                      color: 'var(--up)',
                      display: 'flex',
                      flexWrap: 'wrap',
                      justifyContent: 'space-between',
                      gap: '8px',
                      alignItems: 'center',
                    }}>
                      <span>{csvLoadedInfo}</span>
                      <span style={{ fontSize: '12px', color: 'var(--text-muted)', fontWeight: 'normal' }}>
                        Single-monitor fields are disabled while a CSV is loaded.
                      </span>
                    </div>
                  ) : (
                    <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
                      <span style={{ fontWeight: '600' }}>Format (header line optional):</span>
                      <code style={{ display: 'block', background: 'var(--surface-sunken)', padding: '6px 8px', borderRadius: '4px', marginTop: '4px', fontFamily: 'var(--font-mono)', color: 'var(--accent-text)', overflowWrap: 'anywhere' }}>
                        {getCsvFormatText()}
                      </code>
                      <span style={{ display: 'block', marginTop: '4px', color: 'var(--text-muted)' }}>
                        Imported monitors inherit the tags set on the right.
                      </span>
                    </div>
                  )}
                </div>
              </details>
            )}
          </div>

          <div className="monitor-form-col">
            <div className="monitor-form-card">
              <h2 className="monitor-form-card-title">Status &amp; alerting rules</h2>
              <div className="form-group" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <input
                  type="checkbox"
                  style={{ width: 'auto' }}
                  id="monitorEnabled"
                  checked={enabled}
                  onChange={(e) => setEnabled(e.target.checked)}
                />
                <label htmlFor="monitorEnabled" style={{ margin: 0, cursor: 'pointer' }}>Monitor is active</label>
              </div>
              <div className="form-group" style={{ marginBottom: 0 }}>
                <label htmlFor="monitor-retries">Failed checks in a row before an alert</label>
                <input
                  id="monitor-retries"
                  type="number"
                  inputMode="numeric"
                  min={1}
                  max={MAX_FAILED_CHECKS}
                  step={1}
                  title={FAILED_CHECKS_HINT}
                  placeholder={`${defaults.retries + 1} (from Preferences)`}
                  value={failedChecks}
                  onChange={e => setFailedChecks(e.target.value)}
                />
                {waitSeconds > 0 ? (
                  <p style={{ fontSize: '12px', color: 'var(--text-muted)', margin: '4px 0 0' }}>
                    The alert comes about {formatDuration(waitSeconds * 1000)} after the first failed check.
                  </p>
                ) : null}
              </div>
            </div>

            <div className="monitor-form-card">
              <details open={reportsResources || overrideCount > 0}>
                <summary className="monitor-form-summary">
                  <span>Alarm thresholds</span>
                  <span className="monitor-form-summary-note" style={{ color: overrideCount > 0 ? 'var(--accent-text)' : 'var(--text-muted)' }}>
                    {overrideCount > 0
                      ? `${overrideCount} override${overrideCount === 1 ? '' : 's'}`
                      : 'inheriting fleet defaults'}
                  </span>
                </summary>
                <div style={{ marginTop: '12px' }}>
                  <p style={{ fontSize: '12px', color: 'var(--text-muted)', margin: '0 0 12px' }}>
                    An empty field uses the value from Preferences.
                  </p>
                  <div className="monitor-thresholds-grid">
                    {thresholdFields.map(([key, label, unit]) => {
                      const inherited = globalThresholds?.[key];
                      return (
                        <div key={key}>
                          <label
                            htmlFor={`monitor-th-${key}`}
                            style={{ fontSize: '12px', color: 'var(--text-secondary)', display: 'block', marginBottom: '4px' }}
                          >
                            {label} ({unit})
                          </label>
                          <input
                            id={`monitor-th-${key}`}
                            type="text"
                            inputMode="decimal"
                            autoComplete="off"
                            spellCheck={false}
                            disabled={csvMonitors.length > 0}
                            value={thresholds[key] ?? ''}
                            placeholder={inherited === null || inherited === undefined ? 'off' : String(inherited)}
                            onChange={e => setThresholds(t => ({ ...t, [key]: e.target.value }))}
                            style={{ fontFamily: 'var(--font-mono)', fontSize: '12px' }}
                          />
                        </div>
                      );
                    })}
                  </div>
                  {!reportsResources && (
                    <p style={{ fontSize: '12px', color: 'var(--text-muted)', margin: '8px 0 0' }}>
                      Only the response time limits apply to this type of monitor.
                    </p>
                  )}
                </div>
              </details>
            </div>

            <div className="monitor-form-card">
              <h2 className="monitor-form-card-title">Tags &amp; grouping</h2>
              <div className="form-group" style={{ marginBottom: 0 }}>
                <label htmlFor="monitor-tags">Tags (comma separated)</label>
                <input
                  id="monitor-tags"
                  type="text"
                  autoComplete="off"
                  placeholder="Example: SOA, prod, Server"
                  value={tagsStr}
                  onChange={(e) => setTagsStr(e.target.value)}
                />

                <div style={{ marginTop: '12px', display: 'flex', flexDirection: 'column', gap: '6px' }}>
                  <span style={{ fontSize: '12px', fontWeight: '600', color: 'var(--text-secondary)' }}>
                    Environment Tag:
                  </span>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
                    {['prod', 'staging', 'dev'].map(env => {
                      const currentList = getCurrentTagsList();
                      const isActive = tagIncludes(currentList, env) || (env === 'staging' && tagIncludes(currentList, 'stag'));
                      return (
                        <button
                          type="button"
                          key={env}
                          className={`tag-badge-btn ${isActive ? 'active' : ''}`}
                          onClick={() => handleToggleEnvTag(env)}
                          style={{
                            fontSize: '12px',
                            padding: '4px 12px',
                            background: isActive ? 'rgba(var(--accent-rgb), 0.2)' : 'rgba(var(--overlay-rgb), 0.05)',
                            border: isActive ? '1px solid var(--accent)' : '1px solid var(--border)',
                            borderRadius: '12px',
                            color: isActive ? 'var(--accent-text)' : 'var(--text-primary)',
                            cursor: 'pointer',
                            fontWeight: isActive ? '600' : 'normal',
                            transition: 'all 0.15s ease',
                          }}
                        >
                          {isActive ? `✓ ${env}` : `+ ${env}`}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div style={{ marginTop: '12px', display: 'flex', flexDirection: 'column', gap: '6px' }}>
                  <span style={{ fontSize: '12px', fontWeight: '600', color: 'var(--text-secondary)' }}>
                    Site:
                  </span>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }} role="group" aria-label="Site location">
                    {SITE_TAGS.map(site => {
                      const isActive = tagIncludes(getCurrentTagsList(), site);
                      return (
                        <button
                          type="button"
                          key={site}
                          id={`monitor-site-${site}`}
                          aria-pressed={isActive}
                          className={`tag-badge-btn ${isActive ? 'active' : ''}`}
                          onClick={() => handleToggleSiteTag(site)}
                          style={{
                            fontSize: '12px',
                            padding: '4px 12px',
                            background: isActive ? 'rgba(var(--accent-rgb), 0.2)' : 'rgba(var(--overlay-rgb), 0.05)',
                            border: isActive ? '1px solid var(--accent)' : '1px solid var(--border)',
                            borderRadius: '12px',
                            color: isActive ? 'var(--accent-text)' : 'var(--text-primary)',
                            cursor: 'pointer',
                            fontWeight: isActive ? '600' : 'normal',
                            transition: 'all 0.15s ease',
                          }}
                        >
                          {isActive ? `✓ ${site.toUpperCase()}` : `+ ${site.toUpperCase()}`}
                        </button>
                      );
                    })}
                  </div>
                </div>

                {availableGroupTags.length > 0 && (
                  <div style={{ marginTop: '12px', display: 'flex', flexDirection: 'column', gap: '6px' }}>
                    <span style={{ fontSize: '12px', fontWeight: '600', color: 'var(--text-secondary)' }}>
                      System or application tags:
                    </span>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
                      {availableGroupTags.map(tag => {
                        const currentList = getCurrentTagsList();
                        const isActive = tagIncludes(currentList, tag);
                        return (
                          <button
                            type="button"
                            key={tag}
                            className={`tag-badge-btn ${isActive ? 'active' : ''}`}
                            onClick={() => handleToggleGroupTag(tag)}
                            style={{
                              fontSize: '12px',
                              padding: '4px 12px',
                              background: isActive ? 'rgba(var(--accent-rgb), 0.15)' : 'rgba(var(--overlay-rgb), 0.04)',
                              border: isActive ? '1px solid var(--accent)' : '1px solid var(--border)',
                              borderRadius: '12px',
                              color: isActive ? 'var(--accent-text)' : 'var(--text-primary)',
                              cursor: 'pointer',
                              transition: 'all 0.15s ease',
                            }}
                          >
                            {isActive ? `✓ ${tag}` : `+ ${tag}`}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            </div>

            <div className="monitor-form-card">
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '12px' }}>
                <h2 className="monitor-form-card-title" style={{ margin: 0, display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                  <Bell size={16} style={{ color: 'var(--accent-text)' }} aria-hidden="true" />
                  Notifications
                </h2>
                {canManageChannels ? (
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => {
                      setSelectedNotification(null);
                      setIsNotifDialogOpen(true);
                    }}
                    style={{ fontSize: '12px', padding: '4px 8px', display: 'flex', alignItems: 'center', gap: '4px', cursor: 'pointer' }}
                  >
                    <Plus size={16} aria-hidden="true" /> Add channel
                  </button>
                ) : null}
              </div>

              {availableNotifications.length === 0 ? (
                <div style={{ padding: '10px 12px', fontSize: '12px', color: 'var(--text-muted)', background: 'var(--bg-secondary)', borderRadius: '8px', border: '1px dashed var(--border)' }}>
                  {canManageChannels ? 'No channels.' : 'No channels. An administrator can add one.'}
                </div>
              ) : (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                  {availableNotifications.map(n => {
                    const isChecked = selectedNotificationIds.includes(n.id!);
                    return (
                      <div
                        key={n.id}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          padding: '8px 12px',
                          borderRadius: '8px',
                          background: isChecked ? 'rgba(var(--accent-rgb), 0.08)' : 'var(--bg-secondary)',
                          border: isChecked ? '1px solid rgba(var(--accent-rgb), 0.3)' : '1px solid var(--border)',
                        }}
                      >
                        <label style={{ display: 'flex', alignItems: 'center', gap: '8px', margin: 0, cursor: 'pointer', flex: 1, minWidth: 0 }}>
                          <input
                            type="checkbox"
                            style={{ width: 'auto', margin: 0 }}
                            checked={isChecked}
                            onChange={() => handleToggleNotification(n.id!)}
                          />
                          <span style={{ fontSize: '14px', fontWeight: 500, color: 'var(--text-primary)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                            {n.name}
                          </span>
                          <span style={{ fontSize: '12px', padding: '0 8px', borderRadius: '4px', background: 'rgba(var(--overlay-rgb), 0.06)', color: 'var(--text-secondary)', textTransform: 'uppercase', fontWeight: 600 }}>
                            {n.type}
                          </span>
                          {n.is_default && (
                            <span style={{ fontSize: '12px', padding: '0 4px', borderRadius: '4px', background: 'rgba(var(--up-rgb), 0.15)', color: 'var(--up)', fontWeight: 600 }}>
                              Default
                            </span>
                          )}
                        </label>
                        {canManageChannels ? (
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedNotification(n);
                              setIsNotifDialogOpen(true);
                            }}
                            style={{ background: 'transparent', border: 'none', color: 'var(--accent-text)', fontSize: '12px', cursor: 'pointer', padding: '4px 8px' }}
                          >
                            Edit
                          </button>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              )}

              <div style={{ marginTop: '12px' }}>
                <button
                  type="button"
                  onClick={() => setShowAdvancedApprise(!showAdvancedApprise)}
                  style={{ background: 'transparent', border: 'none', color: 'var(--text-muted)', fontSize: '12px', cursor: 'pointer', padding: 0, textDecoration: 'underline' }}
                >
                  {showAdvancedApprise ? 'Hide Apprise address' : '+ Add Apprise address'}
                </button>
                {showAdvancedApprise && (
                  <div style={{ marginTop: '8px' }}>
                    <input
                      id="monitor-apprise"
                      type="text"
                      inputMode="url"
                      spellCheck={false}
                      autoComplete="off"
                      placeholder="Example: mailto://user:pass@host or slack://token/channel"
                      value={appriseUri}
                      onChange={(e) => setAppriseUri(e.target.value)}
                      style={{ fontSize: '12px', border: '1px solid rgba(var(--accent-rgb), 0.3)' }}
                    />
                    <span style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px', display: 'block' }}>
                      Snoomp also sends the alerts of this monitor to this address.
                    </span>
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>

        <div className="monitor-form-bar">
          {testStatus !== 'idle' && (
            <div
              className={`monitor-form-test-banner is-${testStatus}`}
              role="status"
            >
              {testStatus === 'testing' && 'Testing connection…'}
              {testStatus === 'success' && `Connection Test Successful! ${testMessage}`}
              {testStatus === 'failed' && `Connection Test Failed: ${testMessage}`}
            </div>
          )}

          <div className="monitor-form-bar-actions">
            <button
              type="button"
              className="secondary"
              onClick={handleTestConnection}
              disabled={testStatus === 'testing' || !getEffectiveHost() || csvMonitors.length > 0}
              title={csvMonitors.length > 0 ? 'Not available during a CSV import' : ''}
            >
              {testStatus === 'testing' ? 'Testing…' : 'Test Connection'}
            </button>

            <div className="monitor-form-bar-right">
              <button type="button" className="secondary" onClick={requestClose}>Cancel</button>
              <button type="submit" disabled={testStatus === 'testing'}>Save Monitor</button>
            </div>
          </div>
        </div>
      </form>

      <NotificationDialog
        isOpen={isNotifDialogOpen}
        onClose={() => setIsNotifDialogOpen(false)}
        apiUrl={(import.meta.env.VITE_API_URL || '').replace(/\/$/, '')}
        token={token}
        notification={selectedNotification}
        onSaved={async () => {
          const previousIds = new Set(availableNotifications.map(n => n.id).filter(Boolean));
          const fresh = await loadNotifications();
          if (!selectedNotification && fresh.length > 0) {
            const newest = fresh.find(n => n.id && !previousIds.has(n.id)) ?? fresh[fresh.length - 1];
            if (newest?.id) {
              setSelectedNotificationIds(prev => (prev.includes(newest.id!) ? prev : [...prev, newest.id!]));
            }
          }
        }}
        onDeleted={async () => {
          await loadNotifications();
          if (selectedNotification?.id) {
            setSelectedNotificationIds(prev => prev.filter(x => x !== selectedNotification.id));
          }
        }}
      />
    </section>
  );
};

export default MonitorModal;
