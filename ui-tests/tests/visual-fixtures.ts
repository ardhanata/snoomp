import os from 'node:os';
import path from 'node:path';

export const DEFAULT_SCREENSHOT_DIR = path.join(os.tmpdir(), 'snoomp-ui-verify');

export const WINRM_ID = 'winrm-gisdb-001';
export const DATABASE_ID = 'db-mis-003';
export const WEBSITE_ID = 'http-fdb-004';

export function buildFixtures() {
  const now = Date.now();
  const iso = (offsetMs: number) => new Date(now + offsetMs).toISOString();

  const heartbeatsUp = Array.from({ length: 30 }, (_, i) => ({
    id: `hb-${i}`,
    status: 'up',
    response_time_ms: 3.1 + (i % 5) * 0.3,
    error: null,
    checked_at: iso(-(30 - i) * 60_000),
  }));

  const winrmMetrics = Array.from({ length: 24 }, (_, i) => ({
    id: `m-${i}`,
    target_id: WINRM_ID,
    checked_at: iso(-(23 - i) * 3600_000),
    cpu_percent: 3 + ((i * 7) % 18),
    mem_percent: 39 + ((i * 3) % 12),
    disk_percent: 16 + (i >= 12 ? 1 : 0),
  }));

  const targets = [
    {
      id: WINRM_ID,
      name: 'BPDLH-GISDB',
      type: 'winrm',
      host: '192.0.2.10',
      port: 5986,
      path: null,
      check_interval: 60,
      enabled: true,
      status: 'up',
      response_time_ms: 3.8,
      error: null,
      tags: ['gis-bpdlh', 'prod', 'dc'],
      config_json: { auth_method: 'ntlm', use_ssl: true, ignore_tls: true, services: ['Spooler', 'MSSQLSERVER', 'W3SVC'] },
      recent_heartbeats: heartbeatsUp.slice(-30).reverse().map(h => ({ status: h.status })),
      metrics: {
        cpu_percent: 3,
        cpu_cores: 4,
        mem_percent: 41,
        ram_total_gb: 16,
        disk_percent: 17,
        disk_total_gb: 527.88,
        uptime: '207d 23h 2m',
        disks: [
          { mount: 'C:', filesystem: 'C:', used_percent: 17, size_gb: 127.9 },
          { mount: 'E:', filesystem: 'Data', used_percent: 0, size_gb: 399.98 },
        ],
        services: [
          { name: 'Spooler', display_name: 'Print Spooler', start_mode: 'Auto', status: 'Running' },
          { name: 'MSSQLSERVER', display_name: 'SQL Server (MSSQLSERVER)', start_mode: 'Auto', status: 'Running' },
          { name: 'W3SVC', display_name: 'World Wide Web Publishing Service', start_mode: 'Manual', status: 'Stopped' },
        ],
      },
    },
    {
      id: 'ssh-dev-002',
      name: 'DEV Node2',
      type: 'ssh',
      host: '192.0.2.20',
      port: 22,
      path: null,
      check_interval: 60,
      enabled: true,
      status: 'warning',
      response_time_ms: 14.2,
      error: 'Memory at 90.5%.',
      tags: ['mis-bpdlh', 'dev', 'dc'],
      config_json: {},
      recent_heartbeats: heartbeatsUp.slice(-30).map((h, i) => ({ status: i < 3 ? 'warning' : h.status })),
      metrics: {
        cpu_percent: 48,
        cpu_cores: 8,
        mem_percent: 90.5,
        ram_total_gb: 32,
        disk_percent: 82,
        disk_total_gb: 500,
        uptime: '42d 6h 11m',
      },
    },
    {
      id: DATABASE_ID,
      name: 'MIS PROD DB',
      type: 'db',
      host: '192.0.2.30',
      port: 5432,
      path: null,
      check_interval: 60,
      enabled: true,
      status: 'up',
      response_time_ms: 5.1,
      error: null,
      tags: ['mis-bpdlh', 'prod', 'dc'],
      config_json: {},
      recent_heartbeats: heartbeatsUp.slice(-30).map(h => ({ status: h.status })),
      metrics: {},
    },
    {
      id: WEBSITE_ID,
      name: 'Dev_FDB Daprog',
      type: 'http',
      host: 'fdb.example.internal',
      port: 443,
      path: '/healthz',
      check_interval: 60,
      enabled: true,
      status: 'up',
      response_time_ms: 23.4,
      error: null,
      tags: ['sakti', 'dev', 'drc'],
      config_json: { scheme: 'https', method: 'GET' },
      recent_heartbeats: heartbeatsUp.slice(-30).map(h => ({ status: h.status })),
      metrics: {
        timing: { dns_ms: 1.2, tcp_ms: 2.4, tls_ms: 5.1, ttfb_ms: 13.6, transfer_ms: 1.1, total_ms: 23.4, bottleneck: 'ttfb' },
        status_code: 200,
        ssl_expiry_days: 64,
        valid_ssl: true,
        certificate: { subject: 'fdb.example.internal', issuer: 'Example CA', expires_at: iso(64 * 24 * 3600_000) },
      },
    },
  ];

  const bucketCount = 48;
  const makeHistory = (warnAt = -1) => ({
    down: Array(bucketCount).fill(0),
    warn: Array.from({ length: bucketCount }, (_, i) => (i >= warnAt && warnAt >= 0 ? 1 : 0)),
    planned: Array(bucketCount).fill(false),
    ms: Array.from({ length: bucketCount }, (_, i) => 4 + (i % 6)),
    checks: 120,
    failed: 0,
  });

  const fleet = {
    hours: 24,
    start: iso(-24 * 3600_000),
    bucket_seconds: 1800,
    bucket_count: bucketCount,
    monitors: {
      [WINRM_ID]: makeHistory(-1),
      'ssh-dev-002': makeHistory(42),
      'db-mis-003': makeHistory(-1),
      'http-fdb-004': makeHistory(-1),
    },
    problems: [
      {
        target_id: 'ssh-dev-002',
        status: 'warning',
        cause: 'Above the limit: Memory at 90.5%.',
        finding: null,
        started_at: iso(-3 * 3600_000),
        ended_at: null,
      },
    ],
    resources: {
      [WINRM_ID]: {
        cpu: { value: 3, warn: 80, crit: 95 },
        mem: { value: 41, warn: 85, crit: 95 },
        disk: { value: 17, warn: 85, crit: 95 },
      },
      'ssh-dev-002': {
        cpu: { value: 48, warn: 80, crit: 95 },
        mem: { value: 90.5, warn: 85, crit: 95 },
        disk: { value: 82, warn: 85, crit: 95 },
      },
    },
    hcp: [],
  };

  const settings = {
    sla: { normal: 99.9, warning: 99.0, critical: 95.0 },
    thresholds: {
      cpu_warn: 80,
      cpu_crit: 95,
      mem_warn: 85,
      mem_crit: 95,
      disk_warn: 85,
      disk_crit: 95,
      latency_warn: 3500,
      latency_crit: 5000,
    },
    discord: { enabled: false, webhook_critical: '', webhook_warning: '', oncall_role_id: '' },
    defaults: {
      check_interval: 60,
      retries: 2,
      request_timeout: 10,
      monitor_type: 'http',
      environment_tag: 'prod',
      retention_days: 90,
      public_url: '',
    },
    appearance: {
      theme_preset: 'default',
      brand_name: 'Snoomp',
      brand_logo: '',
      accent_color: '',
      up_color: '',
      down_color: '',
      warn_color: '',
      chart_1: '#8b5cf6',
      chart_2: '#06b6d4',
      chart_3: '#ec4899',
      tag_colors: {},
    },
  };

  const reportSchedules = [
    {
      id: 'sched-001',
      name: 'Weekly Executive PDF',
      report_type: 'executive',
      target_id: null,
      hcp_id: null,
      tenant_name: null,
      period: '7d',
      frequency: 'weekly',
      day_of_week: 0,
      day_of_month: null,
      hour_wib: 8,
      recipients: ['ops@example.internal'],
      enabled: true,
      last_run_at: iso(-24 * 3600_000),
      last_status: 'sent',
      last_error: null,
    },
    {
      id: 'sched-002',
      name: 'Daily Fleet Summary',
      report_type: 'fleet',
      target_id: null,
      hcp_id: null,
      tenant_name: null,
      period: '24h',
      frequency: 'daily',
      day_of_week: null,
      day_of_month: null,
      hour_wib: 7,
      recipients: ['noc@example.internal', 'lead@example.internal'],
      enabled: true,
      last_run_at: iso(-6 * 3600_000),
      last_status: 'sent',
      last_error: null,
    },
  ];

  const stats = {
    total_targets: targets.length,
    status_summary: { up: 3, down: 0, warning: 1, critical: 0 },
  };

  const databaseMetrics = Array.from({ length: 24 }, (_, i) => ({
    checked_at: iso(-(23 - i) * 3600_000),
    details_json: { connections_current: 30 + (i % 9), cache_hit_ratio: 99.2, storage_size_mb: 86_000 + i },
  }));

  const databaseStatus = {
    type: 'postgresql',
    info: {
      storage_size_mb: 86_425, database_count: 5, active_connections: 42, max_connections: 200, shared_buffers: '8GB',
      effective_cache_size: '24GB', uptime_seconds: 41 * 86_400 + 22_320, version: 'PostgreSQL 16.4',
    },
    slow_queries: [
      { pid: 20418, usename: 'mis_app', client_addr: '192.0.2.31', application_name: 'mis-api', datname: 'mis', state: 'active', duration_sec: 412, query: 'SELECT * FROM invoices WHERE paid_at IS NULL ORDER BY due_at' },
      { pid: 20871, usename: 'report', client_addr: null, application_name: null, datname: 'reporting', state: 'idle in transaction', duration_sec: 12.6, query: 'SELECT day, sum(amount) FROM ledger GROUP BY day' },
    ],
    tables: [{ table_name: 'mis', total_size: '61 GB' }, { table_name: 'reporting', total_size: '18 GB' }],
    tablespaces: [{ tablespace_name: 'pg_default', location: '/var/lib/postgresql/16/main', size: '84 GB' }],
  };

  const tenant = (name: string, status: string, used: number, open: boolean) => ({
    name, status, used_percent: used, soft_quota_pct: 85, storage_used_bytes: used * 1024 ** 3, storage_used_formatted: `${used} GB`,
    hard_quota_formatted: '100 GB', storage_free_formatted: `${100 - used} GB`, ingested_volume_formatted: `${used} GB`,
    object_count: used * 1000, namespaces_accessible: open, warning_namespaces_count: 0,
  });
  const hcp = [{
    id: 'hcp-1', name: 'Object storage', site: 'dc', host: 'admin.storage.example.internal', port: 9090, is_cluster: true, tenant_name: '*',
    last_status: 'warning', last_sync_at: iso(-6 * 60_000), last_response_time_ms: 2400, last_error: null, username: 'monitor',
    metrics: {
      is_cluster: true,
      cluster: { storage_used_formatted: '20.10 TB', hard_quota_formatted: '31.00 TB', used_percent: 64.8, soft_quota_pct: 85, object_count: 32_811_037, ingested_volume_formatted: '19.50 TB', total_tenants: 3 },
      tenants: [tenant('scans', 'warning', 91, true), tenant('archive', 'ok', 44, true), tenant('research', 'critical', 97, false)],
      namespaces: [
        { name: 'photo-scans', tenant_name: 'scans', status: 'warning', storage_used_bytes: 1862 * 1024 ** 3, storage_used_formatted: '1.82 TB', hard_quota_bytes: 2048 * 1024 ** 3, hard_quota_formatted: '2.00 TB', used_percent: 91, tenant_used_percent: 21, tenant_quota_formatted: '10.00 TB', object_count: 910_022 },
        { name: 'receipts', tenant_name: 'archive', status: 'ok', storage_used_bytes: 900 * 1024 ** 3, storage_used_formatted: '900.00 GB', hard_quota_bytes: 0, hard_quota_formatted: null, used_percent: 0, tenant_used_percent: 11, tenant_quota_formatted: '8.00 TB', object_count: 220_022 },
      ],
      tenants_summary: { healthy_count: 1, warning_count: 1, critical_count: 1 },
      namespaces_summary: { warning_count: 1, critical_count: 0 },
    },
  }];

  return { targets, heartbeatsUp, winrmMetrics, databaseMetrics, databaseStatus, hcp, fleet, settings, reportSchedules, stats };
}

export function resolveMockApi(pathname: string, method: string, role: 'admin' | 'viewer' = 'admin'): { status: number; body: unknown } | null {
  const fx = buildFixtures();
  const cleanPath = pathname.split('?')[0];

  if (cleanPath === '/api/auth/ws-ticket') return { status: 403, body: { detail: 'mock-disabled' } };
  if (cleanPath === '/api/auth/me' && method === 'GET') {
    return { status: 200, body: { id: 'u1', username: role === 'admin' ? 'admin' : 'viewer', email: `${role}@example.internal`, role } };
  }
  if (cleanPath === '/api/version') return { status: 200, body: { version: '1.8.0' } };
  if (cleanPath === '/api/system/check-updates') return { status: 200, body: { current_version: '1.8.0', latest_version: '1.8.0', has_update: false } };
  if (cleanPath === '/api/targets' && method === 'GET') return { status: 200, body: fx.targets };
  if (cleanPath === '/api/dashboard/stats') return { status: 200, body: fx.stats };
  if (cleanPath === '/api/dashboard/fleet') return { status: 200, body: fx.fleet };
  if (cleanPath === `/api/dashboard/targets/${WINRM_ID}/heartbeats`) return { status: 200, body: fx.heartbeatsUp };
  if (cleanPath === `/api/dashboard/targets/${WINRM_ID}/metrics`) return { status: 200, body: fx.winrmMetrics };
  if (cleanPath === `/api/dashboard/targets/${DATABASE_ID}/metrics`) return { status: 200, body: fx.databaseMetrics };
  if (cleanPath === `/api/dashboard/targets/${DATABASE_ID}/db-engine-status`) return { status: 200, body: fx.databaseStatus };
  if (/^\/api\/dashboard\/targets\/[^/]+\/heartbeats$/.test(cleanPath)) return { status: 200, body: fx.heartbeatsUp };
  if (/^\/api\/dashboard\/targets\/[^/]+\/metrics$/.test(cleanPath)) return { status: 200, body: [] };
  if (/^\/api\/dashboard\/targets\/[^/]+\/incidents$/.test(cleanPath)) return { status: 200, body: [] };
  if (cleanPath === '/api/settings/' || cleanPath === '/api/settings') return { status: 200, body: fx.settings };
  if (cleanPath === '/api/status-pages/' || cleanPath === '/api/status-pages') return { status: 200, body: [] };
  if (cleanPath === '/api/notifications/' || cleanPath === '/api/notifications') return { status: 200, body: [] };
  if (cleanPath === '/api/report-schedules/' || cleanPath === '/api/report-schedules') return { status: 200, body: fx.reportSchedules };
  if (cleanPath === '/api/hcp/tenants' || cleanPath === '/api/hcp/endpoints') return { status: 200, body: fx.hcp };
  if (cleanPath === '/api/credentials/' || cleanPath === '/api/credentials') return { status: 200, body: [] };
  if (cleanPath === '/api/users/' || cleanPath === '/api/users') return { status: 200, body: [] };
  if (cleanPath === '/api/audit/' || cleanPath === '/api/audit') return { status: 200, body: [] };
  if (cleanPath === '/api/incidents/' || cleanPath === '/api/incidents') return { status: 200, body: { items: [], total: 0 } };
  if (cleanPath === '/api/auth/logout') return { status: 200, body: { ok: true } };

  return { status: 200, body: [] };
}
