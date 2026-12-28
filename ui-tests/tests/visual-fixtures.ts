import os from 'node:os';
import path from 'node:path';

export const DEFAULT_SCREENSHOT_DIR = path.join(os.tmpdir(), 'snoomp-ui-verify');

export const WINRM_ID = 'winrm-gisdb-001';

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
          { name: 'Spooler', display_name: 'Print Spooler', start_type: 'Automatic', status: 'Running' },
          { name: 'MSSQLSERVER', display_name: 'SQL Server (MSSQLSERVER)', start_type: 'Automatic', status: 'Running' },
          { name: 'W3SVC', display_name: 'World Wide Web Publishing Service', start_type: 'Manual', status: 'Stopped' },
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
      id: 'db-mis-003',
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
      id: 'http-fdb-004',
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
      metrics: {},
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

  return { targets, heartbeatsUp, winrmMetrics, fleet, settings, reportSchedules, stats };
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
  if (/^\/api\/dashboard\/targets\/[^/]+\/heartbeats$/.test(cleanPath)) return { status: 200, body: fx.heartbeatsUp };
  if (/^\/api\/dashboard\/targets\/[^/]+\/metrics$/.test(cleanPath)) return { status: 200, body: [] };
  if (/^\/api\/dashboard\/targets\/[^/]+\/incidents$/.test(cleanPath)) return { status: 200, body: [] };
  if (cleanPath === '/api/settings/' || cleanPath === '/api/settings') return { status: 200, body: fx.settings };
  if (cleanPath === '/api/status-pages/' || cleanPath === '/api/status-pages') return { status: 200, body: [] };
  if (cleanPath === '/api/notifications/' || cleanPath === '/api/notifications') return { status: 200, body: [] };
  if (cleanPath === '/api/report-schedules/' || cleanPath === '/api/report-schedules') return { status: 200, body: fx.reportSchedules };
  if (cleanPath === '/api/hcp/tenants' || cleanPath === '/api/hcp/endpoints') return { status: 200, body: [] };
  if (cleanPath === '/api/credentials/' || cleanPath === '/api/credentials') return { status: 200, body: [] };
  if (cleanPath === '/api/users/' || cleanPath === '/api/users') return { status: 200, body: [] };
  if (cleanPath === '/api/audit/' || cleanPath === '/api/audit') return { status: 200, body: [] };
  if (cleanPath === '/api/incidents/' || cleanPath === '/api/incidents') return { status: 200, body: { items: [], total: 0 } };
  if (cleanPath === '/api/auth/logout') return { status: 200, body: { ok: true } };

  return { status: 200, body: [] };
}
