import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { execFile, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const UI_TESTS_DIR = path.resolve(__dirname, '..');
const FRONTEND_DIST = path.resolve(UI_TESTS_DIR, '..', 'frontend', 'dist');
const SHOT_DIR = process.env.SCREENSHOT_DIR || path.join(os.tmpdir(), 'snoomp-ui-verify');
const BLOOD_BIN = process.platform === 'win32'
  ? path.join(UI_TESTS_DIR, 'node_modules', '@context-dot-dev', 'blood-browser-win32-x64', 'bin', 'blood-browser.exe')
  : path.join(UI_TESTS_DIR, 'node_modules', '.bin', 'blood-browser');
const CDP_URL = process.env.BLOOD_CDP_URL || 'http://127.0.0.1:9222';
const PORT = 4174;
const WINRM_ID = 'winrm-gisdb-001';

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.woff2': 'font/woff2',
  '.json': 'application/json',
};

function startMockDistServer() {
  const now = Date.now();
  const iso = offsetMs => new Date(now + offsetMs).toISOString();
  const GB = 1024 ** 3;
  const TB = 1024 ** 4;
  const heartbeats = Array.from({ length: 30 }, (_, i) => ({
    id: `hb-${i}`,
    status: 'up',
    response_time_ms: 3.1 + (i % 5) * 0.3,
    error: null,
    checked_at: iso(-(30 - i) * 60_000),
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
      recent_heartbeats: heartbeats.slice(-30).reverse().map(h => ({ status: h.status })),
      metrics: {
        cpu_percent: 3, cpu_cores: 4, mem_percent: 41, ram_total_gb: 16,
        disk_percent: 17, disk_total_gb: 527.88, uptime: '207d 23h 2m',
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
      recent_heartbeats: heartbeats.slice(-30).map((h, i) => ({ status: i < 3 ? 'warning' : h.status })),
      metrics: {
        cpu_percent: 48, cpu_cores: 8, mem_percent: 90.5, ram_total_gb: 32,
        disk_percent: 82, disk_total_gb: 500, uptime: '42d 6h 11m',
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
      [WINRM_ID]: { cpu: { value: 3, warn: 80, crit: 95 }, mem: { value: 41, warn: 85, crit: 95 }, disk: { value: 17, warn: 85, crit: 95 } },
      'ssh-dev-002': { cpu: { value: 48, warn: 80, crit: 95 }, mem: { value: 90.5, warn: 85, crit: 95 }, disk: { value: 82, warn: 85, crit: 95 } },
    },
    hcp: [],
  };
  const winrmMetrics = Array.from({ length: 24 }, (_, i) => ({
    id: `m-${i}`, target_id: WINRM_ID, checked_at: iso(-(23 - i) * 3600_000),
    cpu_percent: 3 + ((i * 7) % 18), mem_percent: 39 + ((i * 3) % 12), disk_percent: 16 + (i >= 12 ? 1 : 0),
  }));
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
  const hcpTenants = [
    {
      id: 'hcp-lab-001',
      name: 'HCP Cluster Lab',
      host: 'admin.hcp-lab.example.internal',
      port: 9090,
      is_cluster: true,
      site: 'dc',
      enabled: true,
      last_status: 'warning',
      last_response_time_ms: 4200,
      last_sync_at: iso(-60_000),
      last_error: null,
      metrics: {
        is_cluster: true,
        cluster: {
          total_tenants: 3,
          total_namespaces: 4,
          storage_used_bytes: 60 * TB,
          storage_used_formatted: '60.00 TB',
          hard_quota_bytes: 120 * TB,
          hard_quota_formatted: '120.00 TB',
          used_percent: 50.0,
          object_count: 124000,
          ingested_volume_bytes: 58 * TB,
          ingested_volume_formatted: '58.00 TB',
          status: 'warning',
        },
        tenants: [
          {
            name: 'tenant-alpha',
            quota_status: 'ok',
            status: 'ok',
            used_percent: 40,
            soft_quota_pct: 85,
            storage_used_bytes: 16 * TB,
            storage_used_formatted: '16.00 TB',
            hard_quota_bytes: 40 * TB,
            hard_quota_formatted: '40.00 TB',
            storage_free_bytes: 24 * TB,
            storage_free_formatted: '24.00 TB',
            object_count: 42000,
            namespaces_accessible: true,
            warning_namespaces_count: 0,
            critical_namespaces_count: 0,
            error_namespaces_count: 1,
          },
          {
            name: 'tenant-beta',
            quota_status: 'ok',
            status: 'warning',
            used_percent: 55,
            soft_quota_pct: 85,
            storage_used_bytes: 22 * TB,
            storage_used_formatted: '22.00 TB',
            hard_quota_bytes: 40 * TB,
            hard_quota_formatted: '40.00 TB',
            storage_free_bytes: 18 * TB,
            storage_free_formatted: '18.00 TB',
            object_count: 35000,
            namespaces_accessible: true,
            warning_namespaces_count: 1,
            critical_namespaces_count: 0,
            error_namespaces_count: 0,
          },
          {
            name: 'tenant-gamma',
            quota_status: 'ok',
            status: 'warning',
            used_percent: 65,
            soft_quota_pct: 85,
            storage_used_bytes: 26 * TB,
            storage_used_formatted: '26.00 TB',
            hard_quota_bytes: 40 * TB,
            hard_quota_formatted: '40.00 TB',
            storage_free_bytes: 14 * TB,
            storage_free_formatted: '14.00 TB',
            object_count: 47000,
            namespaces_accessible: true,
            warning_namespaces_count: 1,
            critical_namespaces_count: 0,
            error_namespaces_count: 0,
          },
        ],
        namespaces: [
          {
            name: 'archive-2026',
            tenant_name: 'tenant-alpha',
            status: 'ok',
            storage_used_bytes: 2 * TB,
            storage_used_formatted: '2.00 TB',
            hard_quota_bytes: 10 * TB,
            hard_quota_formatted: '10.00 TB',
            used_percent: 20,
            soft_quota_pct: 85,
            tenant_quota_bytes: 40 * TB,
            tenant_quota_formatted: '40.00 TB',
            tenant_used_percent: 5,
            object_count: 42000,
            service_plan: 'Default',
          },
          {
            name: 'logs-2026',
            tenant_name: 'tenant-alpha',
            status: 'error',
            error: 'ConnectTimeout',
            storage_used_bytes: 0,
            storage_used_formatted: '0 B',
            hard_quota_bytes: null,
            hard_quota_formatted: 'Unknown',
            used_percent: 0,
            soft_quota_pct: 85,
            tenant_quota_bytes: 40 * TB,
            tenant_quota_formatted: '40.00 TB',
            tenant_used_percent: null,
            object_count: 0,
            service_plan: 'Default',
          },
          {
            name: 'exports-2026',
            tenant_name: 'tenant-beta',
            status: 'warning',
            error: 'ConnectTimeout',
            storage_used_bytes: 0,
            storage_used_formatted: '0 B',
            hard_quota_bytes: null,
            hard_quota_formatted: 'Unknown',
            used_percent: 0,
            soft_quota_pct: 85,
            tenant_quota_bytes: 40 * TB,
            tenant_quota_formatted: '40.00 TB',
            tenant_used_percent: null,
            object_count: 0,
            service_plan: 'Default',
          },
          {
            name: 'backups-2026',
            tenant_name: 'tenant-gamma',
            status: 'warning',
            storage_used_bytes: 9 * GB,
            storage_used_formatted: '9.00 GB',
            hard_quota_bytes: 10 * GB,
            hard_quota_formatted: '10.00 GB',
            used_percent: 90,
            soft_quota_pct: 85,
            tenant_quota_bytes: 40 * TB,
            tenant_quota_formatted: '40.00 TB',
            tenant_used_percent: 0.02,
            object_count: 47000,
            service_plan: 'Default',
          },
        ],
        tenants_summary: {
          total_count: 3,
          warning_count: 2,
          critical_count: 0,
          healthy_count: 1,
        },
        namespaces_summary: {
          total_count: 4,
          warning_count: 2,
          critical_count: 0,
          error_count: 1,
          healthy_count: 1,
        },
      },
    },
  ];
  const settings = {
    sla: { normal: 99.9, warning: 99.0, critical: 95.0 },
    thresholds: { cpu_warn: 80, cpu_crit: 95, mem_warn: 85, mem_crit: 95, disk_warn: 85, disk_crit: 95, latency_warn: 3500, latency_crit: 5000 },
    discord: { enabled: false, webhook_critical: '', webhook_warning: '', oncall_role_id: '' },
    defaults: { check_interval: 60, retries: 2, request_timeout: 10, monitor_type: 'winrm', environment_tag: 'prod', retention_days: 90, public_url: '' },
    appearance: { theme_preset: 'default', brand_name: 'Snoomp', brand_logo: '', accent_color: '', up_color: '', down_color: '', warn_color: '', chart_1: '#8b5cf6', chart_2: '#06b6d4', chart_3: '#ec4899', tag_colors: {} },
  };

  let winrmMetricsFetched = false;
  const server = http.createServer((req, res) => {
    const reqUrl = new URL(req.url || '/', `http://127.0.0.1:${PORT}`);
    if (reqUrl.pathname.startsWith('/api/')) {
      let body = [];
      let status = 200;
      const p = reqUrl.pathname;
      if (p === '/api/auth/ws-ticket') { status = 403; body = { detail: 'mock-disabled' }; }
      else if (p === '/api/auth/me') body = { id: 'u1', username: 'admin', email: 'admin@example.internal', role: 'admin' };
      else if (p === '/api/targets') body = targets;
      else if (p === '/api/dashboard/stats') body = { total_targets: targets.length, status_summary: { up: 1, down: 0, warning: 1, critical: 0 } };
      else if (p === '/api/dashboard/fleet') body = fleet;
      else if (p === `/api/dashboard/targets/${WINRM_ID}/metrics`) { winrmMetricsFetched = true; body = winrmMetrics; }
      else if (/^\/api\/dashboard\/targets\/[^/]+\/heartbeats$/.test(p)) body = heartbeats;
      else if (/^\/api\/dashboard\/targets\/[^/]+\/metrics$/.test(p)) body = [];
      else if (p === '/api/incidents/' || p === '/api/incidents') body = { items: [], total: 0 };
      else if (p === '/api/settings/' || p === '/api/settings') body = settings;
      else if (p === '/api/status-pages/' || p === '/api/status-pages') body = [];
      else if (p === '/api/notifications/' || p === '/api/notifications') body = [];
      else if (p === '/api/report-schedules/' || p === '/api/report-schedules') body = reportSchedules;
      else if (p === '/api/hcp/tenants') body = hcpTenants;
      else if (p === '/api/version') body = { version: '1.8.0' };
      else if (p === '/api/system/check-updates') body = { current_version: '1.8.0', latest_version: '1.8.0', has_update: false };
      res.writeHead(status, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(body));
      return;
    }

    const relPath = reqUrl.pathname === '/' ? 'index.html' : reqUrl.pathname.replace(/^\/+/, '');
    let filePath = path.join(FRONTEND_DIST, relPath);
    if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      filePath = path.join(FRONTEND_DIST, 'index.html');
    }
    const ext = path.extname(filePath);
    const data = fs.readFileSync(filePath);
    if (ext === '.html' && reqUrl.searchParams.get('seed') === '1') {
      const seedScript = `<script>localStorage.setItem('snoomp_token','mock-blood');localStorage.setItem('snoomp_role','admin');localStorage.setItem('snoomp_theme','dark');localStorage.removeItem('snoomp_user_theme_v1');</script>`;
      res.writeHead(200, { 'Content-Type': MIME['.html'] });
      res.end(data.toString('utf8').replace('</head>', `${seedScript}</head>`));
      return;
    }
    res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream' });
    res.end(data);
  });

  return new Promise(resolve => server.listen(PORT, '127.0.0.1', () => resolve({
    server,
    wasWinrmMetricsFetched: () => winrmMetricsFetched,
    resetMetricsFlag: () => { winrmMetricsFetched = false; },
  })));
}

const ROUTES = [
  {
    name: 'cockpit',
    url: `http://127.0.0.1:${PORT}/?seed=1`,
    shot: 'blood-01-cockpit.png',
    delayMs: 1200,
    eval: `(() => {
      const aside = document.querySelector('aside#sidebar-nav');
      const sel = document.querySelector('#sidebar-group-by-select');
      const asideR = aside ? aside.getBoundingClientRect() : null;
      const selR = sel ? sel.getBoundingClientRect() : null;
      const text = document.body.innerText || '';
      return {
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        hasSidebar: Boolean(aside),
        hasGroupBy: Boolean(sel),
        groupByInside: Boolean(asideR && selR && selR.right <= asideR.right + 1),
        asideRight: asideR ? Math.round(asideR.right) : null,
        selectRight: selR ? Math.round(selR.right) : null,
        monitorVisible: text.includes('BPDLH-GISDB'),
        crashed: text.includes('This view stopped rendering'),
      };
    })()`,
    assert(r, _ctx) {
      const errs = [];
      if (r.crashed) errs.push('ErrorBoundary rendered');
      if (!r.hasSidebar || !r.hasGroupBy) errs.push('missing sidebar or #sidebar-group-by-select');
      if (!r.groupByInside) errs.push(`groupBy overflows sidebar (${r.selectRight} > ${r.asideRight})`);
      if (r.scrollWidth > r.clientWidth) errs.push(`horizontal overflow (${r.scrollWidth} > ${r.clientWidth})`);
      if (!r.monitorVisible) errs.push('BPDLH-GISDB not visible in cockpit');
      return errs;
    },
  },
  {
    name: 'winrm-detail',
    url: `http://127.0.0.1:${PORT}/?monitor=${WINRM_ID}&seed=1`,
    shot: 'blood-02-winrm-detail.png',
    delayMs: 1400,
    eval: `(() => {
      const cRow = document.querySelector('.volumes-table tbody tr');
      const cText = cRow ? cRow.innerText.replace(/\\s+/g, ' ').trim() : '';
      const curves = document.querySelectorAll('.resource-history-panel svg .recharts-area-curve');
      const text = document.body.innerText || '';
      return {
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        headerOk: text.includes('BPDLH-GISDB'),
        cMatches: (cText.match(/C:/g) || []).length,
        hasDataVol: text.includes('Data'),
        hasServices: Boolean(document.querySelector('.services-table')) && text.includes('Spooler') && text.includes('Running'),
        curveCount: curves.length,
        crashed: text.includes('This view stopped rendering'),
      };
    })()`,
    assert(r, ctx) {
      const errs = [];
      if (r.crashed) errs.push('ErrorBoundary rendered');
      if (!ctx.wasWinrmMetricsFetched()) errs.push('WinRM /metrics endpoint was not fetched');
      if (!r.headerOk) errs.push('BPDLH-GISDB header missing');
      if (r.cMatches !== 1) errs.push(`expected C: once in first volume row, got ${r.cMatches}`);
      if (!r.hasDataVol) errs.push('E: Data volume label missing');
      if (!r.hasServices) errs.push('Windows Services table missing expected entries');
      if (r.curveCount < 3) errs.push(`expected 3 resource history curves, got ${r.curveCount}`);
      if (r.scrollWidth > r.clientWidth) errs.push(`horizontal overflow (${r.scrollWidth} > ${r.clientWidth})`);
      return errs;
    },
  },
  {
    name: 'add-monitor',
    url: `http://127.0.0.1:${PORT}/monitors/new?seed=1`,
    shot: 'blood-03-add-monitor.png',
    delayMs: 1200,
    eval: `(() => {
      const grid = document.querySelector('.monitor-thresholds-grid');
      const kids = grid ? Array.from(grid.children).slice(0, 8) : [];
      const rowsAligned = kids.length === 8 && [0, 1, 2, 3].every(row => {
        const a = kids[row * 2].getBoundingClientRect();
        const b = kids[row * 2 + 1].getBoundingClientRect();
        return Math.abs(a.y - b.y) <= 2 && b.x > a.x + a.width * 0.5;
      });
      const saveBtn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === 'Save monitor');
      const saveR = saveBtn ? saveBtn.getBoundingClientRect() : null;
      const text = document.body.innerText || '';
      return {
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        hasForm: Boolean(document.querySelector('#monitor-type')),
        thresholdCount: kids.length,
        rowsAligned,
        saveVisible: Boolean(saveR && saveR.bottom <= window.innerHeight + 2),
        crashed: text.includes('This view stopped rendering'),
      };
    })()`,
    assert(r) {
      const errs = [];
      if (r.crashed) errs.push('ErrorBoundary rendered');
      if (!r.hasForm) errs.push('#monitor-type missing');
      if (!r.rowsAligned) errs.push(`threshold rows not aligned in 2 columns (count=${r.thresholdCount})`);
      if (!r.saveVisible) errs.push('sticky Save Monitor button not visible in viewport');
      if (r.scrollWidth > r.clientWidth) errs.push(`horizontal overflow (${r.scrollWidth} > ${r.clientWidth})`);
      return errs;
    },
  },
  {
    name: 'preferences-appearance',
    url: `http://127.0.0.1:${PORT}/?view=preferences&section=appearance&seed=1`,
    shot: 'blood-04-preferences-appearance.png',
    delayMs: 1200,
    eval: `(() => {
      const text = document.body.innerText || '';
      const hexInputs = Array.from(document.querySelectorAll('input[placeholder="Preset default"]'));
      const minWidth = hexInputs.length ? Math.min(...hexInputs.map(el => Math.round(el.getBoundingClientRect().width))) : 0;
      return {
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        hasPersonal: text.includes('Your theme (this browser)'),
        hasInstance: text.includes('Instance default theme'),
        hexInputCount: hexInputs.length,
        minHexInputWidth: minWidth,
        crashed: text.includes('This view stopped rendering'),
      };
    })()`,
    assert(r) {
      const errs = [];
      if (r.crashed) errs.push('ErrorBoundary rendered');
      if (!r.hasPersonal) errs.push('missing "Your theme (this browser)"');
      if (!r.hasInstance) errs.push('missing "Instance default theme"');
      if (r.minHexInputWidth < 150) errs.push(`hex input too narrow (${r.minHexInputWidth}px < 150px)`);
      if (r.scrollWidth > r.clientWidth) errs.push(`horizontal overflow (${r.scrollWidth} > ${r.clientWidth})`);
      return errs;
    },
  },
  {
    name: 'preferences-schedules',
    url: `http://127.0.0.1:${PORT}/?view=preferences&section=reports&seed=1`,
    shot: 'blood-05-preferences-schedules.png',
    delayMs: 1200,
    eval: `(() => {
      const text = document.body.innerText || '';
      return {
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        hasSchedule: text.includes('Weekly Executive PDF') && text.includes('Daily Fleet Summary'),
        crashed: text.includes('This view stopped rendering'),
      };
    })()`,
    assert(r) {
      const errs = [];
      if (r.crashed) errs.push('ErrorBoundary rendered');
      if (!r.hasSchedule) errs.push('scheduled report rows missing');
      if (r.scrollWidth > r.clientWidth) errs.push(`horizontal overflow (${r.scrollWidth} > ${r.clientWidth})`);
      return errs;
    },
  },
  {
    name: 'signin',
    url: `http://127.0.0.1:${PORT}/`,
    shot: 'blood-06-signin.png',
    delayMs: 800,
    eval: `(() => {
      const text = document.body.innerText || '';
      return {
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        hasHeading: text.includes('Sign in to Snoomp'),
        crashed: text.includes('This view stopped rendering'),
      };
    })()`,
    assert(r) {
      const errs = [];
      if (r.crashed) errs.push('ErrorBoundary rendered');
      if (!r.hasHeading) errs.push('Sign in heading missing');
      if (r.scrollWidth > r.clientWidth) errs.push(`horizontal overflow (${r.scrollWidth} > ${r.clientWidth})`);
      return errs;
    },
  },
  {
    name: 'hcp-tenants',
    url: `http://127.0.0.1:${PORT}/?view=hcp&hcpList=tenants&seed=1`,
    shot: 'blood-07-hcp-tenants.png',
    delayMs: 1200,
    eval: `(() => {
      const text = document.body.innerText || '';
      const rows = Array.from(document.querySelectorAll('table tbody tr')).map(tr => tr.innerText.replace(/\\s+/g, ' ').trim());
      const findRow = name => rows.find(r => r.includes(name)) || '';
      const chips = Array.from(document.querySelectorAll('[aria-label="Filter tenants by status"] button')).map(b => b.innerText.trim());
      return {
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        hasSummary: text.includes('1 bucket above the soft quota, no data for 2 buckets'),
        hasOldSummary: text.includes('3 buckets above the soft quota'),
        alphaRow: findRow('tenant-alpha'),
        betaRow: findRow('tenant-beta'),
        gammaRow: findRow('tenant-gamma'),
        chips,
        crashed: text.includes('This view stopped rendering'),
      };
    })()`,
    assert(r) {
      const errs = [];
      if (r.crashed) errs.push('ErrorBoundary rendered');
      if (r.scrollWidth > r.clientWidth) errs.push(`horizontal overflow (${r.scrollWidth} > ${r.clientWidth})`);
      if (!r.hasSummary) errs.push('missing summary "1 bucket above the soft quota, no data for 2 buckets"');
      if (r.hasOldSummary) errs.push('stale summary "3 buckets above the soft quota" still rendered');
      if (!r.alphaRow.includes('No data for 1 bucket')) errs.push(`tenant-alpha row missing "No data for 1 bucket": ${r.alphaRow}`);
      if (!r.betaRow.includes('No data for 1 bucket')) errs.push(`tenant-beta row missing "No data for 1 bucket": ${r.betaRow}`);
      if (!r.gammaRow.includes('1 bucket above the soft quota')) errs.push(`tenant-gamma row missing "1 bucket above the soft quota": ${r.gammaRow}`);
      if (!r.chips.includes('Warnings (3)')) errs.push(`missing chip "Warnings (3)" (got ${JSON.stringify(r.chips)})`);
      if (!r.chips.includes('Healthy (0)')) errs.push(`missing chip "Healthy (0)" (got ${JSON.stringify(r.chips)})`);
      return errs;
    },
  },
  {
    name: 'hcp-buckets',
    url: `http://127.0.0.1:${PORT}/?view=hcp&hcpList=namespaces&seed=1`,
    shot: 'blood-08-hcp-buckets.png',
    delayMs: 1200,
    eval: `(() => {
      const text = document.body.innerText || '';
      const rows = Array.from(document.querySelectorAll('table tbody tr')).map(tr => tr.innerText.replace(/\\s+/g, ' ').trim());
      const findRow = name => rows.find(r => r.includes(name)) || '';
      const chips = Array.from(document.querySelectorAll('[aria-label="Filter by status"] button')).map(b => b.innerText.trim());
      return {
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        hasSummary: text.includes('1 bucket above the soft quota, no data for 2 buckets'),
        chips,
        logsRow: findRow('logs-2026'),
        exportsRow: findRow('exports-2026'),
        backupsRow: findRow('backups-2026'),
        crashed: text.includes('This view stopped rendering'),
      };
    })()`,
    assert(r) {
      const errs = [];
      if (r.crashed) errs.push('ErrorBoundary rendered');
      if (r.scrollWidth > r.clientWidth) errs.push(`horizontal overflow (${r.scrollWidth} > ${r.clientWidth})`);
      if (!r.hasSummary) errs.push('missing summary "1 bucket above the soft quota, no data for 2 buckets"');
      if (!r.chips.includes('All (4)')) errs.push(`missing chip "All (4)" (got ${JSON.stringify(r.chips)})`);
      if (!r.chips.includes('Warnings (3)')) errs.push(`missing chip "Warnings (3)" (got ${JSON.stringify(r.chips)})`);
      if (!r.chips.includes('Healthy (1)')) errs.push(`missing chip "Healthy (1)" (got ${JSON.stringify(r.chips)})`);
      if (!r.logsRow.includes('No data') || r.logsRow.includes('No bucket quota')) errs.push(`logs-2026 row mismatch: ${r.logsRow}`);
      if (!r.exportsRow.includes('No data') || r.exportsRow.includes('No bucket quota')) errs.push(`exports-2026 row mismatch: ${r.exportsRow}`);
      if (!r.backupsRow.includes('90%')) errs.push(`backups-2026 row missing "90%": ${r.backupsRow}`);
      return errs;
    },
  },
];

async function isCdpUp(cdpUrl) {
  try {
    const res = await fetch(`${cdpUrl.replace(/\/$/, '')}/json/version`, { signal: AbortSignal.timeout(1000) });
    return res.ok;
  } catch {
    return false;
  }
}

async function waitForCdp(cdpUrl, timeoutMs = 5000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await isCdpUp(cdpUrl)) return true;
    await new Promise(r => setTimeout(r, 200));
  }
  return false;
}

function runBloodCli(args) {
  return new Promise((resolve, reject) => {
    execFile(BLOOD_BIN, args, { encoding: 'utf8', timeout: 30_000 }, (err, stdout, stderr) => {
      if (err) {
        err.stderr = stderr;
        reject(err);
        return;
      }
      resolve(stdout);
    });
  });
}

async function runViaCdp(ctx) {
  const { chromium } = await import('playwright-core');
  console.log(`[blood-browser] primary CDP mode: connecting via playwright-core to ${CDP_URL}`);
  const browser = await chromium.connectOverCDP(CDP_URL);
  const failures = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 950 } });
    for (const route of ROUTES) {
      if (route.name === 'winrm-detail') ctx.resetMetricsFlag();
      await page.goto(route.url, { waitUntil: 'load' });
      await page.waitForTimeout(route.delayMs);
      const result = await page.evaluate(`(${route.eval})`);
      const errs = route.assert(result, ctx);
      const shotPath = path.join(SHOT_DIR, route.shot);
      await page.screenshot({ path: shotPath, fullPage: route.name !== 'cockpit' && route.name !== 'signin' });
      if (errs.length) {
        failures.push(`${route.name}: ${errs.join('; ')}`);
        console.error(`[blood-browser] FAIL ${route.name}:`, errs.join('; '), result);
      } else {
        console.log(`[blood-browser] PASS ${route.name}:`, JSON.stringify(result), `-> ${shotPath}`);
      }
    }
    await page.close();
  } finally {
    await browser.close();
  }
  return failures;
}

async function runViaCli(ctx) {
  const version = (await runBloodCli(['version'])).trim();
  console.log(`[blood-browser] ${version}`);
  console.log(`[blood-browser] CDP ${CDP_URL} not running (serve --cdp is Linux/macOS/WSL-only in Windows build v0.1.12); running native CLI mode.`);
  const failures = [];
  for (const route of ROUTES) {
    if (route.name === 'winrm-detail') ctx.resetMetricsFlag();
    const evalOut = await runBloodCli([
      'eval',
      '--viewport', '1440x950',
      '--dark',
      '--wait-until', 'load',
      '--delay-ms', String(route.delayMs),
      '--script', route.eval,
      route.url,
    ]);
    const result = JSON.parse(evalOut.trim());
    const errs = route.assert(result, ctx);
    const shotPath = path.join(SHOT_DIR, route.shot);
    const shotArgs = [
      'screenshot',
      '--viewport', '1440x950',
      '--dark',
      '--wait-until', 'load',
      '--delay-ms', String(route.delayMs),
    ];
    if (route.name !== 'cockpit' && route.name !== 'signin') shotArgs.push('--full-page');
    shotArgs.push('-o', shotPath, route.url);
    await runBloodCli(shotArgs);

    if (errs.length) {
      failures.push(`${route.name}: ${errs.join('; ')}`);
      console.error(`[blood-browser] FAIL ${route.name}:`, errs.join('; '), result);
    } else {
      console.log(`[blood-browser] PASS ${route.name}:`, JSON.stringify(result), `-> ${shotPath}`);
    }
  }
  return failures;
}

async function main() {
  fs.mkdirSync(SHOT_DIR, { recursive: true });
  const ctx = await startMockDistServer();
  let cdpProc = null;
  try {
    let cdpReady = await isCdpUp(CDP_URL);
    if (!cdpReady && process.platform !== 'win32') {
      cdpProc = spawn(BLOOD_BIN, ['serve', '--cdp'], { stdio: 'ignore' });
      cdpReady = await waitForCdp(CDP_URL, 5000);
    }
    const failures = cdpReady ? await runViaCdp(ctx) : await runViaCli(ctx);
    if (failures.length > 0) {
      console.error(`[blood-browser] ${failures.length} check(s) failed:\n  - ${failures.join('\n  - ')}`);
      process.exitCode = 1;
    } else {
      console.log(`[blood-browser] All ${ROUTES.length}/${ROUTES.length} visual checks passed. Screenshots in ${SHOT_DIR}`);
    }
  } finally {
    if (cdpProc) cdpProc.kill();
    ctx.server.close();
  }
}

main().catch(err => {
  console.error('[blood-browser] failed:', err?.stderr || err?.message || err);
  process.exit(1);
});
