import React, { useState, useEffect, useRef, useCallback, startTransition, useMemo } from 'react';

import './styles/dashboard.css';
import './styles/toast.css';
import PublicStatusPage from './components/PublicStatusPage';
import Dialog from './components/Dialog';
import { SnoompLogo, SnoompLoader } from './components/SnoompLogo';
import type { SlaTrend } from './components/ExecutiveDashboard';
import MonitorRow from './components/MonitorRow';
import IconButton from './components/IconButton';
import { HttpLatencyProfiler } from './components/HttpLatencyProfiler';
import { TagChip } from './components/TagChip';
import { Icon } from './components/Icon';
import {
  ArrowsClockwise,
  Pause,
  Play,
  DotsThreeVertical,
  CheckSquare,
  Check,
  Copy,
  FileText,
  Pulse,
  PencilSimple,
  Trash,
  Eye,
  EyeSlash,
  Sun,
  Moon,
  List,
  Sliders,
  ArrowCircleUp,
  Plus,
  MagnifyingGlass,
  CaretDown,
  Power,
  Printer,
  Globe,
  ArrowSquareOut,
  Database,
  HardDrives,
  HardDrive,
  DownloadSimple,
  Cpu,
  Warning,
  X
} from '@phosphor-icons/react';
import { InstanceSettings, readCache, fetchSettings, applyAppearance } from './lib/settings';
import { downloadPdf } from './lib/downloadPdf';
import { copyToClipboard } from './utils/clipboard';
import { normalizeTags, normalizeTag, tagEquals, tagIncludes, mergeTags, removeTags, SITE_TAGS, isSiteTag } from './utils/tags';

const MonitorModal = React.lazy(() => import('./components/MonitorModal'));
const BatchEditModal = React.lazy(() => import('./components/BatchEditModal'));
const UserPreferencesModal = React.lazy(() => import('./components/UserPreferencesModal'));
const UpdateModal = React.lazy(() => import('./components/UpdateModal'));
const HcpStorageDashboard = React.lazy(() => import('./components/HcpStorageDashboard'));

/* Every recharts consumer is lazy so the library (~110KB gzipped) stays out of
   the entry chunk. Adding a top-level recharts import to this file would undo
   the split for all four of them. */
const ExecutiveDashboard = React.lazy(() => import('./components/ExecutiveDashboard'));
const DatabaseMetricsChart = React.lazy(() => import('./components/DatabaseMetricsChart'));
const ResourceHistoryChart = React.lazy(() =>
  import('./components/MetricsCharts').then(m => ({ default: m.ResourceHistoryChart })));
const LatencyChart = React.lazy(() =>
  import('./components/MetricsCharts').then(m => ({ default: m.LatencyChart })));

/* Reserves the chart's height so the detail pane doesn't jump while the chunk loads. */
const ChartSkeleton = ({ height = 190 }: { height?: number }) => (
  <div style={{ height, display: 'grid', placeItems: 'center' }}>
    <SnoompLoader label="Loading chart…" />
  </div>
);

const API_URL = import.meta.env.VITE_API_URL || (typeof window !== 'undefined' ? window.location.origin : '');
const WS_PROTOCOL = typeof window !== 'undefined' && window.location.protocol === 'https:' ? 'wss:' : 'ws:';
const WS_URL = import.meta.env.VITE_WS_URL || (typeof window !== 'undefined' ? `${WS_PROTOCOL}//${window.location.host}` : '');

/** Absolute URL that deep-links back to a specific monitor. */
function monitorShareUrl(monitorId: string): string {
  return `${window.location.origin}${window.location.pathname}?monitor=${encodeURIComponent(monitorId)}`;
}

/**
 * Kernel/pseudo filesystems that carry no operational signal — tmpfs, cgroup,
 * per-user runtime dirs. They sit at 0% forever and only add noise to the
 * volume grid.
 */
const PSEUDO_FS_PREFIXES = ['/dev', '/sys', '/run'];

/**
 * Real, user-meaningful volumes only.
 *
 * `mount` is optional in practice — some SNMP agents report a filesystem row
 * with no mount point — so this must not assume the field is a string.
 */
function visibleVolumes(disks: any[] | undefined | null): any[] {
  if (!Array.isArray(disks)) return [];
  return disks.filter(dk => {
    const mount = dk?.mount;
    if (typeof mount !== 'string' || mount === '') return false;
    return !PSEUDO_FS_PREFIXES.some(prefix => mount.startsWith(prefix));
  });
}

// Clean uptime extractor; strips legacy load averages/users and normalizes HH:MM
function formatUptime(raw?: string | null): string {
  if (!raw || raw.toLowerCase() === 'unknown') return 'n/a';
  const match = raw.match(/\bup\s+(.*?)(?:,\s+\d+\s+user|,\s+load average|$)/);
  const clean = (match ? match[1] : raw).trim();
  return clean.replace(/\b(\d{1,2}):(\d{2})\b/, (_, h) => `${parseInt(h, 10)} hours`) || 'n/a';
}

// Clear inline styles on default accent so CSS data-theme tokens resolve naturally
function applyAccent(color: string, currentTheme?: string) {
  const isLight = (currentTheme || document.documentElement.getAttribute('data-theme')) === 'light';
  if (!color || color.toLowerCase() === '#2563eb' || color.toLowerCase() === '#3b82f6') {
    document.documentElement.style.removeProperty('--accent');
    document.documentElement.style.removeProperty('--accent-text');
    document.documentElement.style.removeProperty('--accent-rgb');
    document.documentElement.style.removeProperty('--accent-glow');
    document.documentElement.style.removeProperty('--accent-dim');
    return;
  }
  const hex = color;
  const r = parseInt(hex.slice(1, 3), 16) || 37;
  const g = parseInt(hex.slice(3, 5), 16) || 99;
  const b = parseInt(hex.slice(5, 7), 16) || 235;

  let textHex = hex;
  if (isLight) {
    const textR = Math.round(r * 0.72);
    const textG = Math.round(g * 0.72);
    const textB = Math.round(b * 0.72);
    textHex = `#${textR.toString(16).padStart(2, '0')}${textG.toString(16).padStart(2, '0')}${textB.toString(16).padStart(2, '0')}`;
  } else {
    const textR = Math.min(255, Math.round(r * 1.35 + 40));
    const textG = Math.min(255, Math.round(g * 1.35 + 40));
    const textB = Math.min(255, Math.round(b * 1.35 + 40));
    textHex = `#${textR.toString(16).padStart(2, '0')}${textG.toString(16).padStart(2, '0')}${textB.toString(16).padStart(2, '0')}`;
  }

  document.documentElement.style.setProperty('--accent', hex);
  document.documentElement.style.setProperty('--accent-text', textHex);
  document.documentElement.style.setProperty('--accent-rgb', `${r}, ${g}, ${b}`);
  document.documentElement.style.setProperty('--accent-glow', `rgba(${r},${g},${b},0.2)`);
  document.documentElement.style.setProperty('--accent-dim', `rgba(${r},${g},${b},0.12)`);
}

/**
 * Strip the inline theme colours off <html> for the duration of printing.
 *
 * index.html sets `documentElement.style.backgroundColor` before React boots to
 * avoid a flash of the wrong theme. That inline value paints the page *canvas*,
 * which in print covers the entire sheet rather than just the content box — so
 * in dark theme the PDF came out with a black frame around the report.
 *
 * The print stylesheet already overrides it, but an inline style is exactly the
 * kind of thing that wins by accident (a future `!important` on the inline set,
 * a UA quirk, a browser that resolves the canvas before author styles). Removing
 * it outright for the print job removes the dependency on cascade order, and it
 * is restored immediately afterwards so the on-screen anti-flash still works.
 */
function usePrintSurface() {
  useEffect(() => {
    const root = document.documentElement;
    let saved: { bg: string; color: string } | null = null;

    const before = () => {
      saved = { bg: root.style.backgroundColor, color: root.style.color };
      root.style.removeProperty('background-color');
      root.style.removeProperty('color');
    };
    const after = () => {
      if (!saved) return;
      if (saved.bg) root.style.backgroundColor = saved.bg;
      if (saved.color) root.style.color = saved.color;
      saved = null;
    };

    window.addEventListener('beforeprint', before);
    window.addEventListener('afterprint', after);
    return () => {
      window.removeEventListener('beforeprint', before);
      window.removeEventListener('afterprint', after);
      after();
    };
  }, []);
}

/** Hoisted: constructing an Intl formatter per render is not free. */
const numberFmt = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });

/** Selectable buckets in the sidebar stats strip. */
const STATUS_FILTERS = ['up', 'down', 'warn'] as const;
type StatusFilter = typeof STATUS_FILTERS[number] | null;

/** Narrow an untrusted query-string value to a valid status filter. */
function parseStatusFilter(raw: string | null): StatusFilter {
  return STATUS_FILTERS.some(s => s === raw) ? (raw as StatusFilter) : null;
}

/** Collapse a raw monitor status onto one of the strip's buckets. */
function statusBucket(status: string | undefined | null): StatusFilter {
  switch ((status || '').toLowerCase()) {
    case 'up': return 'up';
    case 'warning': return 'warn';
    case 'down':
    case 'critical': return 'down';
    default: return null;
  }
}

interface StatusPageData {
  id: string;
  name: string;
  slug: string;
  description?: string;
  monitor_ids: string[];
  is_public: boolean;
  logo_url?: string;
}

interface StatusPageForm {
  name: string;
  slug: string;
  description: string;
  monitor_ids: string[];
  is_public: boolean;
}

const DEFAULT_SP_FORM: StatusPageForm = {
  name: '', slug: '', description: '', monitor_ids: [], is_public: true
};

function App() {
  const [accentColor, setAccentColor] = useState(() => localStorage.getItem('snoomp_accent') || '#3b82f6');
  const changeAccent = (color: string) => {
    setAccentColor(color);
    localStorage.setItem('snoomp_accent', color);
    applyAccent(color, theme);
  };
  useEffect(() => { applyAccent(accentColor, theme); }, []); // eslint-disable-line

  const [token, setToken] = useState<string | null>(() => localStorage.getItem('snoomp_token'));
  const [role, setRole] = useState<string | null>(() => localStorage.getItem('snoomp_role'));
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [authError, setAuthError] = useState('');

  const [authMode, setAuthMode] = useState<'login' | 'forgot' | 'reset'>('login');
  const [loginStatus, setLoginStatus] = useState<'idle' | 'signing-in' | 'failed' | 'success'>('idle');
  const [stripFillIndex, setStripFillIndex] = useState(0);
  const [showPassword, setShowPassword] = useState(false);
  const [showNewPassword, setShowNewPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [capsLockOn, setCapsLockOn] = useState(false);

  const [forgotIdentifier, setForgotIdentifier] = useState('');
  const [forgotSubmitting, setForgotSubmitting] = useState(false);
  const [forgotNotice, setForgotNotice] = useState('');
  const [forgotError, setForgotError] = useState('');

  const [resetToken, setResetToken] = useState('');
  const [resetTokenValid, setResetTokenValid] = useState<boolean | null>(null);
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [resetSubmitting, setResetSubmitting] = useState(false);
  const [resetNotice, setResetNotice] = useState('');
  const [resetError, setResetError] = useState('');

  // 60-block reactive strip fill interval during signing in
  useEffect(() => {
    if (loginStatus !== 'signing-in') {
      setStripFillIndex(0);
      return;
    }
    const prefersReducedMotion = typeof window !== 'undefined' && window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (prefersReducedMotion) {
      setStripFillIndex(60);
      return;
    }
    const timer = setInterval(() => {
      setStripFillIndex(prev => (prev < 59 ? prev + 1 : prev));
    }, 20);
    return () => clearInterval(timer);
  }, [loginStatus]);

  // Detect password reset token from query string or /reset-password pathname on boot
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const tokenParam = params.get('token') || params.get('reset_token');
    const isResetPath = window.location.pathname === '/reset-password';
    if (tokenParam || isResetPath) {
      if (tokenParam) {
        setResetToken(tokenParam);
        setAuthMode('reset');
        fetch(`${API_URL}/api/auth/verify-reset-token?token=${encodeURIComponent(tokenParam)}`)
          .then(res => {
            if (!res.ok) {
              setResetError('The reset link is invalid or has already been used. Request a new one to continue.');
              setResetTokenValid(false);
            } else {
              setResetTokenValid(true);
            }
          })
          .catch(() => {
            setResetTokenValid(true);
          });
      } else {
        setAuthMode('reset');
        setResetError('The reset link is invalid or has already been used. Request a new one to continue.');
        setResetTokenValid(false);
      }
    }
  }, []);

  const [theme, setTheme] = useState(() => localStorage.getItem('snoomp_theme') || 'dark');
  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('snoomp_theme', theme);
    applyAccent(accentColor, theme);
  }, [theme, accentColor]);

  const [toastMsg, setToastMsg] = useState<string | null>(null);
  const toastTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const showToast = (msg: string) => {
    if (toastTimer.current) clearTimeout(toastTimer.current);
    setToastMsg(msg);
    toastTimer.current = setTimeout(() => setToastMsg(null), 3000);
  };

  const searchParams = new URLSearchParams(window.location.search);

  const [view, setView] = useState<'dashboard' | 'status-pages' | 'executive' | 'hcp'>(
    (searchParams.get('view') as any) || 'dashboard'
  );
  const [initialLoading, setInitialLoading] = useState(true);
  const [showProfileMenu, setShowProfileMenu] = useState(false);
  const [showPreferencesModal, setShowPreferencesModal] = useState(false);
  const [showUpdateModal, setShowUpdateModal] = useState(false);
  const [hasUpdate, setHasUpdate] = useState(false);
  const [latestVersion, setLatestVersion] = useState('');
  const [appVersion, setAppVersion] = useState('v1.0.0');
  const profileMenuRef = useRef<HTMLDivElement>(null);

  const fetchVersion = async () => {
    try {
      const res = await fetch(`${API_URL}/api/version`);
      if (res.ok) {
        const data = await res.json();
        if (data.version) setAppVersion(`v${data.version}`);
      }
    } catch { }
  };

  const checkForUpdatesSilently = async () => {
    try {
      if (!token) return;
      const res = await fetch(`${API_URL}/api/system/check-updates`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (res.ok) {
        const data = await res.json();
        if (data.has_update) {
          setHasUpdate(true);
          if (data.latest_version) setLatestVersion(data.latest_version);
        }
      }
    } catch { }
  };

  useEffect(() => {
    fetchVersion();
  }, []);

  // The update check needs a signed-in user, so it runs once a token is present.
  useEffect(() => {
    checkForUpdatesSilently();
  }, [token]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!showProfileMenu) return;
    const handleDocumentClick = (e: MouseEvent) => {
      if (profileMenuRef.current && !profileMenuRef.current.contains(e.target as Node)) {
        setShowProfileMenu(false);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setShowProfileMenu(false);
    };
    document.addEventListener('click', handleDocumentClick);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('click', handleDocumentClick);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [showProfileMenu]);

  /**
   * Instance settings, served by /api/settings.
   *
   * Seeded from a localStorage cache purely so SLA badge colours and chart
   * colours are correct on first paint; the server response replaces it as
   * soon as it lands. These are shared across operators — theme and accent
   * remain per-person and stay in localStorage.
   */
  const [instanceSettings, setInstanceSettings] = useState<InstanceSettings>(() => readCache());

  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    fetchSettings(API_URL, token)
      .then(s => {
        if (cancelled) return;
        setInstanceSettings(s);
        applyAppearance(s.appearance);
      })
      .catch(() => { /* cached values remain in effect */ });
    return () => { cancelled = true; };
  }, [token]);

  useEffect(() => { applyAppearance(instanceSettings.appearance); }, [instanceSettings.appearance]);



  // ── Dashboard ──
  const [monitors, setMonitors] = useState<any[]>([]);
  const [selectedMonitor, setSelectedMonitor] = useState<any>(null);
  const selectedMonitorRef = useRef<any>(null);
  useEffect(() => {
    selectedMonitorRef.current = selectedMonitor;
  }, [selectedMonitor]);
  const [stats, setStats] = useState<any>({
    total_targets: 0, status_summary: { up: 0, down: 0, warning: 0, critical: 0 }
  });
  const [heartbeats, setHeartbeats] = useState<any[]>([]);
  const [metricsHistory, setMetricsHistory] = useState<any[]>([]);
  const [resourceHours, setResourceHours] = useState<number>(24);
  const [dbEngineStatus, setDbEngineStatus] = useState<any>(null);
  const [dbEngineLoading, setDbEngineLoading] = useState(false);
  const [dbActiveTab, setDbActiveTab] = useState<'slow_queries' | 'tables' | 'tablespaces'>(
    (searchParams.get('dbTab') as any) || 'slow_queries'
  );
  const [incidents, setIncidents] = useState<any[]>([]);
  const [slaTrend, setSlaTrend] = useState<SlaTrend | null>(null);
  const [slaTrendLoading, setSlaTrendLoading] = useState(false);
  const [searchTerm, setSearchTerm] = useState(searchParams.get('q') || '');
  const [selectedGroupTag, setSelectedGroupTag] = useState<string | null>(searchParams.get('group'));
  const [selectedEnvTag, setSelectedEnvTag] = useState<string | null>(searchParams.get('env'));
  const [selectedSiteTag, setSelectedSiteTag] = useState<string | null>(searchParams.get('site'));

  /** Status filter driven by the stats strip. `null` = show everything. */
  const [statusFilter, setStatusFilter] = useState<StatusFilter>(
    () => parseStatusFilter(searchParams.get('status'))
  );

  /* Below the drawer breakpoint the sidebar is off-canvas. Closed by default —
     on a narrow screen the monitor detail is what you came for. */
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const drawerToggleRef = useRef<HTMLButtonElement>(null);
  const mainContentRef = useRef<HTMLElement>(null);

  /* Filters live behind a disclosure to keep the monitor list above the fold.
     Opens by default on a clean session, stays closed once the user closes it. */
  const [filtersOpen, setFiltersOpen] = useState(
    () => localStorage.getItem('snoomp_filters_open') !== 'false'
  );
  const toggleFilters = () => {
    setFiltersOpen(prev => {
      localStorage.setItem('snoomp_filters_open', String(!prev));
      return !prev;
    });
  };

  const [isBatchMode, setIsBatchMode] = useState(false);
  const [selectedMonitorIds, setSelectedMonitorIds] = useState<string[]>([]);
  const [isBatchEditModalOpen, setIsBatchEditModalOpen] = useState(false);

  const [isModalOpen, setIsModalOpen] = useState(false);
  const [editingMonitor, setEditingMonitor] = useState<any>(null);

  const [statusPages, setStatusPages] = useState<StatusPageData[]>([]);
  const [showSpModal, setShowSpModal] = useState(false);
  const [editingPage, setEditingPage] = useState<StatusPageData | null>(null);
  const [spForm, setSpForm] = useState<StatusPageForm>(DEFAULT_SP_FORM);
  const [spSaving, setSpSaving] = useState(false);
  const [copiedSlug, setCopiedSlug] = useState<string | null>(null);
  const [shareState, setShareState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const [detailMenuOpen, setDetailMenuOpen] = useState(false);
  const detailMenuRef = useRef<HTMLDivElement>(null);
  const detailMenuBtnRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!detailMenuOpen) return;
    const handleDocumentClick = (e: MouseEvent) => {
      if (detailMenuRef.current && !detailMenuRef.current.contains(e.target as Node)) {
        setDetailMenuOpen(false);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setDetailMenuOpen(false);
        detailMenuBtnRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', handleDocumentClick);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleDocumentClick);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [detailMenuOpen]);

  const deepLinkResolved = useRef(false);
  const [spSearch, setSpSearch] = useState('');

  const [groupBy, setGroupBy] = useState<'none' | 'tags' | 'type'>(
    (searchParams.get('groupBy') as any) || (localStorage.getItem('snoomp_group_by') as 'none' | 'tags' | 'type') || (localStorage.getItem('snoomp_group_by_tags') === 'true' ? 'tags' : 'none')
  );
  const [collapsedGroups, setCollapsedGroups] = useState<string[]>([]);

  /* Load the trend lazily on first visit to the Executive view. */
  useEffect(() => {
    if (view === 'executive' && !slaTrend && !slaTrendLoading) fetchSlaTrend();
  }, [view, token]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (view === 'executive') document.title = 'Executive Dashboard - Snoomp';
    else if (view === 'status-pages') document.title = 'Status Pages - Snoomp';
    else if (view === 'hcp') document.title = 'HCP Storage - Snoomp';
    else if (view === 'dashboard' && selectedMonitor) document.title = `${selectedMonitor.name} - Snoomp`;
    else document.title = 'Snoomp';
  }, [view, selectedMonitor]);

  /**
   * Drawer side effects, all keyed off `sidebarOpen`.
   *
   * `inert` rather than `aria-hidden` on the background: aria-hidden leaves the
   * content keyboard-focusable, so Tab would walk into an invisible region.
   * It's set imperatively because React 18 doesn't type the attribute.
   */
  useEffect(() => {
    if (!sidebarOpen) return;

    const main = mainContentRef.current;
    main?.setAttribute('inert', '');
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setSidebarOpen(false);
    };
    // Above the breakpoint the sidebar is a normal column again — leaving the
    // drawer "open" would strand `inert` on the main content after a resize.
    const mq = window.matchMedia('(min-width: 901px)');
    const onBreakpoint = (e: MediaQueryListEvent) => {
      if (e.matches) setSidebarOpen(false);
    };

    document.addEventListener('keydown', onKeyDown);
    mq.addEventListener('change', onBreakpoint);

    return () => {
      main?.removeAttribute('inert');
      document.body.style.overflow = previousOverflow;
      document.removeEventListener('keydown', onKeyDown);
      mq.removeEventListener('change', onBreakpoint);
      // Send focus back where it came from, not to the top of the document.
      drawerToggleRef.current?.focus();
    };
  }, [sidebarOpen]);

  //
  // Gated on `initialLoading` for a reason: this effect writes `selectedMonitor`
  // (null on mount) into the query string. If it ran before the monitor list
  // resolved it would strip the incoming `?monitor=<id>` from a shared link,
  // and the deep-link resolver in fetchMonitorsDirectly — which reads the param
  // back off window.location — would find nothing. Wait for the list first.
  //
  // Debounced because `searchTerm` changes on every keystroke and Safari
  // throttles history.replaceState to ~100 calls per 30s before throwing.
  useEffect(() => {
    if (initialLoading) return;
    if (window.location.pathname.startsWith('/status/')) return;

    const timer = setTimeout(() => {
      const url = new URL(window.location.href);
      const setOrDelete = (key: string, value: string | null | undefined) => {
        if (value) url.searchParams.set(key, value); else url.searchParams.delete(key);
      };

      setOrDelete('q', searchTerm);
      setOrDelete('group', selectedGroupTag);
      setOrDelete('env', selectedEnvTag);
      setOrDelete('site', selectedSiteTag);
      setOrDelete('status', statusFilter);
      setOrDelete('groupBy', groupBy !== 'none' ? groupBy : null);
      setOrDelete('dbTab', dbActiveTab !== 'slow_queries' ? dbActiveTab : null);
      setOrDelete('view', view !== 'dashboard' ? view : null);
      setOrDelete('monitor', selectedMonitor?.id);

      if (url.toString() !== window.location.href) {
        window.history.replaceState({}, '', url.toString());
      }
    }, 300);

    return () => clearTimeout(timer);
  }, [initialLoading, searchTerm, selectedGroupTag, selectedEnvTag, selectedSiteTag, statusFilter, groupBy, dbActiveTab, view, selectedMonitor?.id]);

  const [showReportModal, setShowReportModal] = useState(false);
  const [reportTab, setReportTab] = useState<'availability' | 'utilization'>('availability');
  const [reportTarget, setReportTarget] = useState<any>(null);
  const [reportRange, setReportRange] = useState<number>(168); // Hours: 24, 168 (7d), 720 (30d), 2160 (90d)
  const [reportData, setReportData] = useState<any>(null);
  const [reportLoading, setReportLoading] = useState(false);
  const [utilizationData, setUtilizationData] = useState<any>(null);
  const [utilizationLoading, setUtilizationLoading] = useState(false);
  const [downloadingPdf, setDownloadingPdf] = useState<string | null>(null);

  /**
   * Fetch a server-generated PDF and hand it to the browser as a download.
   * Replaces window.print(): the document is composed server-side, so the
   * output no longer depends on the viewer's browser, theme or print dialog.
   */
  const getPdf = React.useCallback(async (path: string, key: string) => {
    setDownloadingPdf(key);
    const res = await downloadPdf(`${API_URL}${path}`, token);
    setDownloadingPdf(null);
    if (!res.ok) showToast(res.error || 'Could not build the report.');
    else showToast(`Downloaded ${res.filename}`);
  }, [token]);

  usePrintSurface();


  const handleGenerateReport = async (target: any, hours: number) => {
    setReportTarget(target);
    setReportRange(hours);
    setReportTab('availability');
    // The other tab may hold another monitor or period; it reloads when opened.
    setUtilizationData(null);
    setReportLoading(true);
    setShowReportModal(true);

    try {
      // The server aggregates this server-side.
      const res = await fetch(
        `${API_URL}/api/dashboard/targets/${encodeURIComponent(target.id)}/report?hours=${hours}`,
        { headers: authHeaders() }
      );

      if (res.status === 401) { handleLogout(); return; }
      if (!res.ok) {
        setReportData(null);
        showToast('Could not generate the report. Try again.');
        return;
      }

      const d = await res.json();

      setReportData({
        uptimePct: d.uptime_pct,
        downtimePct: d.downtime_pct,
        totalDowntimeSec: d.total_downtime_sec,
        failures: d.failures,
        mttrMin: d.mttr_min,
        mtbfHours: d.mtbf_hours,
        totalChecks: d.total_checks,
        avgLatency: d.avg_response_ms,
        p95Latency: d.p95_response_ms,
        bucketMs: d.bucket_ms,
        timeline: (d.timeline ?? []).map((b: any) => ({
          start: new Date(b.start),
          checks: b.checks,
          uptimePct: b.uptime_pct,
          avgLatency: b.avg_latency,
        })),
        downtimeLogs: (d.outages ?? []).map((o: any) => ({
          started: new Date(o.started),
          ended: o.ended ? new Date(o.ended) : null,
          error: o.error,
        })),
      });
    } catch {
      setReportData(null);
      showToast('Could not reach the server to generate the report.');
    } finally {
      setReportLoading(false);
    }
  };

  const handleGenerateUtilizationReport = async (target: any, hours: number) => {
    setReportTarget(target);
    setReportRange(hours);
    setReportTab('utilization');
    setReportData(null);
    setUtilizationLoading(true);
    setShowReportModal(true);

    try {
      const res = await fetch(
        `${API_URL}/api/dashboard/targets/${encodeURIComponent(target.id)}/utilization-report?hours=${hours}`,
        { headers: authHeaders() }
      );

      if (res.status === 401) { handleLogout(); return; }
      if (!res.ok) {
        setUtilizationData(null);
        showToast('Could not generate the utilization report. Try again.');
        return;
      }

      const d = await res.json();
      setUtilizationData(d);
    } catch {
      setUtilizationData(null);
      showToast('Could not reach the server to generate the utilization report.');
    } finally {
      setUtilizationLoading(false);
    }
  };

  const wsRef = useRef<WebSocket | null>(null);

  const handleRefreshMonitor = async (id: string) => {
    try {
      const res = await fetch(`${API_URL}/api/targets/${encodeURIComponent(id)}/refresh`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` }
      });
      if (res.ok) {
        showToast('Check request sent to background queue.');
      } else {
        showToast('Failed to trigger check.');
      }
    } catch {
      showToast('Failed to connect to server.');
    }
  };

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError('');
    setLoginStatus('signing-in');
    try {
      const fd = new URLSearchParams();
      fd.append('username', username);
      fd.append('password', password);
      const res = await fetch(`${API_URL}/api/auth/login`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: fd,
      });
      if (res.ok) {
        const d = await res.json();
        setLoginStatus('success');
        setTimeout(() => {
          localStorage.setItem('snoomp_token', d.access_token);
          localStorage.setItem('snoomp_role', d.role);
          setToken(d.access_token);
          setRole(d.role);
          setLoginStatus('idle');
        }, 250);
      } else {
        setLoginStatus('failed');
        if (res.status === 429) {
          setAuthError('Too many attempts. Wait a few minutes and try again.');
        } else if (res.status === 401) {
          setAuthError('Username or password is incorrect. Check both and try again.');
        } else if (res.status === 400) {
          setAuthError('This account is disabled. Ask an administrator to enable it.');
        } else {
          setAuthError("Snoomp can't reach the server. Try again shortly.");
        }
      }
    } catch {
      setLoginStatus('failed');
      setAuthError("Snoomp can't reach the server. Try again shortly.");
    }
  };

  const handleForgotPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!forgotIdentifier.trim()) return;
    setForgotSubmitting(true);
    setForgotError('');
    setForgotNotice('');
    try {
      const res = await fetch(`${API_URL}/api/auth/forgot-password`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ identifier: forgotIdentifier.trim() }),
      });
      if (res.ok) {
        setForgotNotice('If an account matches what you entered, a reset link is on its way. Open it on this device to choose a new password.');
      } else {
        const err = await res.json().catch(() => ({}));
        setForgotError(err.detail || 'Failed to send reset link.');
      }
    } catch {
      setForgotError('Failed to connect to server.');
    } finally {
      setForgotSubmitting(false);
    }
  };

  const handleResetPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setResetError('');
    setResetNotice('');
    if (!resetToken.trim()) {
      setResetError('The reset link is invalid or has already been used. Request a new one to continue.');
      return;
    }
    if (newPassword.length < 8 || !/[A-Za-z]/.test(newPassword) || !/[0-9]/.test(newPassword)) {
      setResetError('Use at least 8 characters, with a letter and a number.');
      return;
    }
    if (newPassword !== confirmPassword) {
      setResetError('The two passwords do not match.');
      return;
    }
    setResetSubmitting(true);
    try {
      const res = await fetch(`${API_URL}/api/auth/reset-password`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: resetToken.trim(), new_password: newPassword }),
      });
      if (res.ok) {
        setResetNotice('Password updated');
        window.history.replaceState({}, document.title, window.location.pathname.startsWith('/reset-password') ? '/' : window.location.pathname);
      } else {
        const err = await res.json().catch(() => ({}));
        setResetError(err.detail || 'Failed to update password.');
      }
    } catch {
      setResetError('Failed to connect to server.');
    } finally {
      setResetSubmitting(false);
    }
  };

  const handleLogout = () => {
    localStorage.removeItem('snoomp_token'); localStorage.removeItem('snoomp_role');
    setToken(null); setRole(null); wsRef.current?.close();
  };

  const authHeaders = () => ({ Authorization: `Bearer ${token}` });

  const handleApiResponseError = async (res: Response, defaultMsg: string = 'Operation failed') => {
    if (res.status === 401) {
      showToast('Session expired or invalid credentials. Please log in again.');
      setToken(null);
      return true;
    }
    const e = await res.json().catch(() => ({}));
    showToast(`Error: ${e.detail || defaultMsg}`);
    return false;
  };

  const fetchStatsAndIncidents = async () => {
    if (!token) return;
    try {
      const [sRes, iRes] = await Promise.all([
        fetch(`${API_URL}/api/dashboard/stats`, { headers: authHeaders() }),
        fetch(`${API_URL}/api/dashboard/incidents?limit=15`, { headers: authHeaders() }),
      ]);
      if (sRes.status === 401 || iRes.status === 401) { handleLogout(); return; }
      if (sRes.ok) setStats(await sRes.json());
      if (iRes.ok) setIncidents(await iRes.json());
    } catch { }
  };

  /* Fetched only when the Executive view is opened — it's an aggregate over the
     whole heartbeat table and nothing else on the dashboard needs it. */
  const fetchSlaTrend = async () => {
    if (!token) return;
    setSlaTrendLoading(true);
    try {
      const res = await fetch(`${API_URL}/api/dashboard/sla-trend?months=6`, { headers: authHeaders() });
      if (res.status === 401) { handleLogout(); return; }
      if (res.ok) setSlaTrend(await res.json());
    } catch { /* leave the previous trend on screen rather than blanking it */ }
    setSlaTrendLoading(false);
  };

  const fetchDbEngineStatus = async (id: string) => {
    setDbEngineLoading(true);
    try {
      const res = await fetch(`${API_URL}/api/dashboard/targets/${id}/db-engine-status`, { headers: authHeaders() });
      if (res.status === 401) { handleLogout(); return; }
      if (res.ok) {
        setDbEngineStatus(await res.json());
      } else {
        setDbEngineStatus(null);
      }
    } catch {
      setDbEngineStatus(null);
    }
    setDbEngineLoading(false);
  };

  const fetchMonitorDetails = async (id: string, type: string, hours: number = resourceHours) => {
    if (!token) return;
    try {
      const hbRes = await fetch(`${API_URL}/api/dashboard/targets/${id}/heartbeats?limit=60`, { headers: authHeaders() });
      if (hbRes.status === 401) { handleLogout(); return; }
      if (hbRes.ok) setHeartbeats(await hbRes.json());

      const isDb = ['db', 'mongodb', 'redis'].includes(type.toLowerCase());
      if (['snmp', 'ssh', 'push', 'db', 'mongodb', 'redis'].includes(type.toLowerCase())) {
        const mRes = await fetch(`${API_URL}/api/dashboard/targets/${id}/metrics?hours=${hours}`, { headers: authHeaders() });
        if (mRes.ok) {
          const list = await mRes.json();
          const pruned = Array.isArray(list) ? (list.length > 500 ? list.slice(-500) : list) : [];
          setMetricsHistory(pruned);
        }
      } else {
        setMetricsHistory([]);
      }

      if (isDb) {
        fetchDbEngineStatus(id);
      } else {
        setDbEngineStatus(null);
      }
    } catch { }
  };

  const handleResourceHoursChange = (hours: number) => {
    setResourceHours(hours);
  };

  const fetchStatusPages = async () => {
    if (!token) return;
    try {
      const res = await fetch(`${API_URL}/api/status-pages/`, { headers: authHeaders() });
      if (res.status === 401) { handleLogout(); return; }
      if (res.ok) setStatusPages(await res.json());
    } catch { }
  };

  const [, setWsStatus] = useState<'connected' | 'reconnecting' | 'disconnected'>('disconnected');
  const statsDebounceRef = useRef<any>(null);
  const lastStatsFetchRef = useRef<number>(0);

  // Coalesce stats/incident refreshes. The previous version reset a 1.5s timer on
  // every packet, so every lull in checks fired another pair of HTTP requests.
  // This keeps at most one refresh pending and no more than one per 15s.
  const debouncedFetchStatsAndIncidents = () => {
    if (statsDebounceRef.current) return;
    const sinceLast = Date.now() - lastStatsFetchRef.current;
    const wait = Math.max(1500, 15000 - sinceLast);
    statsDebounceRef.current = setTimeout(() => {
      statsDebounceRef.current = null;
      lastStatsFetchRef.current = Date.now();
      fetchStatsAndIncidents();
    }, wait);
  };

  // Statistics are otherwise refreshed by live updates, which end exactly when checks do.
  useEffect(() => {
    if (!token) return;
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') fetchStatsAndIncidents();
    }, 60000);
    return () => clearInterval(timer);
  }, [token]); // eslint-disable-line

  useEffect(() => {
    fetchVersion();
    if (!token) return;
    fetchMonitorsDirectly();
    fetchStatsAndIncidents();
    fetchStatusPages();

    let isMounted = true;
    let retryDelay = 1000;
    let reconnectTimeout: any = null;
    let pingInterval: any = null;

    // Buffered target updates: targetId -> its updates in arrival order. A 50-target
    // fleet delivers several packets a second and each one used to re-render the
    // whole app; flushing on a fixed tick caps that regardless of fleet size.
    const UPDATE_FLUSH_MS = 2000;
    // recent_heartbeats keeps 30 entries, so nothing older than the newest 30
    // queued statuses can survive a flush. The cap matters because a backgrounded
    // tab throttles timers to roughly once a minute and the queue keeps filling.
    const MAX_QUEUED_PER_TARGET = 30;
    const pendingUpdates = new Map<string, any[]>();
    let flushTimer: any = null;

    const flushUpdates = () => {
      flushTimer = null;
      if (!isMounted || pendingUpdates.size === 0) return;
      const batch = new Map(pendingUpdates);
      pendingUpdates.clear();

      // Non-urgent: a batched status refresh must never block typing in the
      // monitor filter or a click on a row.
      startTransition(() => {
        setMonitors(prev => {
          let changed = false;
          const next = prev.map(m => {
            const ups = batch.get(m.id);
            if (!ups || ups.length === 0) return m;
            changed = true;
            // Replay every buffered status so coalescing never drops a heartbeat.
            let heartbeats = m.recent_heartbeats || [];
            for (const u of ups) {
              if (u.status) heartbeats = [{ status: u.status }, ...heartbeats].slice(0, 30);
            }
            const last = ups[ups.length - 1];
            return {
              ...m,
              status: last.status ?? m.status,
              response_time_ms: last.response_time_ms ?? m.response_time_ms,
              error: last.error ?? m.error,
              metrics: last.metrics ?? m.metrics,
              recent_heartbeats: heartbeats,
            };
          });
          return changed ? next : prev;
        });

        setSelectedMonitor((prev: any) => {
          if (!prev) return prev;
          const ups = batch.get(prev.id);
          if (!ups || ups.length === 0) return prev;
          const last = ups[ups.length - 1];
          if (
            prev.status === last.status &&
            prev.response_time_ms === last.response_time_ms &&
            prev.error === last.error &&
            prev.metrics === last.metrics
          ) {
            return prev;
          }
          return {
            ...prev,
            status: last.status ?? prev.status,
            response_time_ms: last.response_time_ms ?? prev.response_time_ms,
            error: last.error ?? prev.error,
            metrics: last.metrics ?? prev.metrics,
          };
        });

        // Live-update heartbeats and metricsHistory for active monitor without manual page refresh
        const currentSel = selectedMonitorRef.current;
        if (currentSel?.id) {
          const selUps = batch.get(currentSel.id);
          if (selUps && selUps.length > 0) {
            setHeartbeats(prev => {
              const next = [...prev];
              for (const u of selUps) {
                if (u.status) {
                  next.push({
                    id: u.id || `live-${Date.now()}-${Math.random()}`,
                    status: u.status,
                    response_time_ms: u.response_time_ms,
                    error: u.error,
                    checked_at: u.checked_at || new Date().toISOString(),
                  });
                }
              }
              return next.slice(-60);
            });

            setMetricsHistory(prev => {
              const next = [...prev];
              let changed = false;
              for (const u of selUps) {
                const m = u.metrics || u.details;
                if (m && (m.cpu_percent != null || m.mem_percent != null || m.disk_percent != null)) {
                  changed = true;
                  const compactDetails = m.connections_current != null || m.cache_hit_ratio != null || m.mem_resident_mb != null || m.ops_total != null || m.ops_per_sec != null || m.total_keys != null
                    ? {
                        connections_current: m.connections_current,
                        cache_hit_ratio: m.cache_hit_ratio,
                        mem_resident_mb: m.mem_resident_mb,
                        mem_virtual_mb: m.mem_virtual_mb,
                        ops_total: m.ops_total,
                        ops_per_sec: m.ops_per_sec,
                        total_keys: m.total_keys
                      }
                    : undefined;

                  next.push({
                    id: `live-${Date.now()}-${Math.random()}`,
                    target_id: currentSel.id,
                    checked_at: u.checked_at || new Date().toISOString(),
                    cpu_percent: m.cpu_percent,
                    mem_percent: m.mem_percent,
                    disk_percent: m.disk_percent,
                    details_json: compactDetails
                  });
                }
              }
              return changed ? (next.length > 500 ? next.slice(-500) : next) : prev;
            });
          }
        }
      });

      debouncedFetchStatsAndIncidents();
    };

    const connectWebSocket = () => {
      if (!isMounted) return;
      setWsStatus('reconnecting');

      const wsToken = localStorage.getItem('snoomp_token');
      const ws = new WebSocket(`${WS_URL}/api/ws${wsToken ? `?token=${wsToken}` : ''}`);
      wsRef.current = ws;

      ws.onopen = () => {
        if (!isMounted) return;
        setWsStatus('connected');
        retryDelay = 1000;
        // Reverse proxies drop a WebSocket that sees no client-to-server traffic
        // for 60-120s. Without this the tab churns through reconnects all day,
        // each one replaying the full initial_state payload.
        if (pingInterval) clearInterval(pingInterval);
        pingInterval = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) ws.send('ping');
        }, 30000);
      };

      ws.onmessage = (event) => {
        if (event.data === 'pong') return;
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === 'initial_state') {
            const monitorData = msg.data || msg.targets || [];
            // Guarantee array shape
            setMonitors(Array.isArray(monitorData) ? monitorData : []);
          } else if (msg.type === 'target_update' || msg.type === 'target_updated') {
            const u = msg.data || msg.target;
            if (!u) return;
            const targetId = u.target_id || u.id;
            if (!targetId) return;
            const queue = pendingUpdates.get(targetId);
            if (queue) {
              queue.push(u);
              if (queue.length > MAX_QUEUED_PER_TARGET) {
                queue.splice(0, queue.length - MAX_QUEUED_PER_TARGET);
              }
            } else {
              pendingUpdates.set(targetId, [u]);
            }
            if (!flushTimer) {
              const isHidden = typeof document !== 'undefined' && document.visibilityState === 'hidden';
              flushTimer = setTimeout(flushUpdates, isHidden ? 30000 : UPDATE_FLUSH_MS);
            }
          }
        } catch { }
      };

      ws.onclose = (event: CloseEvent) => {
        if (pingInterval) { clearInterval(pingInterval); pingInterval = null; }
        if (!isMounted) return;
        if (event.code === 1008) {
          setWsStatus('disconnected');
          handleLogout();
          showToast('Session expired. Please log in again.');
          return;
        }
        setWsStatus('reconnecting');
        reconnectTimeout = setTimeout(() => {
          retryDelay = Math.min(retryDelay * 2, 30000);
          connectWebSocket();
        }, retryDelay);
      };

      ws.onerror = () => {
        ws.close();
      };
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible' && pendingUpdates.size > 0) {
        if (flushTimer) clearTimeout(flushTimer);
        flushUpdates();
      }
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);

    connectWebSocket();

    return () => {
      isMounted = false;
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      if (reconnectTimeout) clearTimeout(reconnectTimeout);
      if (flushTimer) { clearTimeout(flushTimer); flushTimer = null; }
      if (pingInterval) { clearInterval(pingInterval); pingInterval = null; }
      if (statsDebounceRef.current) { clearTimeout(statsDebounceRef.current); statsDebounceRef.current = null; }
      pendingUpdates.clear();
      if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.close();
      }
    };
  }, [token]);

  // Sync selected monitor details on selection, timeframe change, and periodic background refresh
  useEffect(() => {
    if (!selectedMonitor?.id) return;
    const mid = selectedMonitor.id;
    const mtype = selectedMonitor.type;

    fetchMonitorDetails(mid, mtype, resourceHours);

    // Periodic refresh for active monitor details (matches check_interval or default 60s)
    const intervalSec = Math.max(15, selectedMonitor.check_interval || 60);
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') {
        fetchMonitorDetails(mid, mtype, resourceHours);
      }
    }, intervalSec * 1000);

    const onFocus = () => {
      fetchMonitorDetails(mid, mtype, resourceHours);
    };
    window.addEventListener('focus', onFocus);

    return () => {
      clearInterval(timer);
      window.removeEventListener('focus', onFocus);
    };
  }, [selectedMonitor?.id, resourceHours]); // eslint-disable-line

  // Stable identities so React.memo(MonitorRow) can actually bail out. Inline
  // arrow props changed on every render, which re-rendered every row and its
  // 30 heartbeat nodes on each incoming update.
  const handleSelectMonitorRow = useCallback((selectedM: any) => {
    setSelectedMonitor(selectedM);
    setSidebarOpen(false);
    setView('dashboard');
  }, []);

  const handleToggleSelectMonitorRow = useCallback((id: string) => {
    setSelectedMonitorIds(prev => (
      prev.includes(id) ? prev.filter(mid => mid !== id) : Array.from(new Set([...prev, id]))
    ));
  }, []);

  const handleSaveMonitor = async (data: any) => {
    if (!data) {
      // A CSV import has already created its monitors.
      setIsModalOpen(false);
      setEditingMonitor(null);
      fetchMonitorsDirectly();
      fetchStatsAndIncidents();
      return;
    }
    try {
      const h = { 'Content-Type': 'application/json', ...authHeaders() };
      const method = editingMonitor ? 'PUT' : 'POST';
      const url = editingMonitor ? `${API_URL}/api/targets/${encodeURIComponent(editingMonitor.id)}` : `${API_URL}/api/targets`;
      const res = await fetch(url, { method, headers: h, body: JSON.stringify(data) });
      if (res.ok) { setIsModalOpen(false); setEditingMonitor(null); fetchStatsAndIncidents(); }
      else { await handleApiResponseError(res, 'Failed to save monitor'); }
    } catch { showToast('Failed to save monitor.'); }
  };

  const handleToggleMonitor = async (m: any) => {
    try {
      const h = { 'Content-Type': 'application/json', ...authHeaders() };
      const p = { name: m.name, type: m.type, host: m.host, port: m.port, path: m.path, check_interval: m.check_interval, enabled: !m.enabled, tags: m.tags, config_json: m.config_json };
      const res = await fetch(`${API_URL}/api/targets/${encodeURIComponent(m.id)}`, { method: 'PUT', headers: h, body: JSON.stringify(p) });
      if (res.ok) fetchStatsAndIncidents();
      else if (res.status === 401) handleLogout();
    } catch { }
  };

  const handleDeleteMonitor = async (id: string) => {
    if (!window.confirm('Delete this monitor?')) return;
    try {
      const res = await fetch(`${API_URL}/api/targets/${encodeURIComponent(id)}`, { method: 'DELETE', headers: authHeaders() });
      if (res.ok) { setSelectedMonitor(null); fetchStatsAndIncidents(); }
      else if (res.status === 401) handleLogout();
    } catch { }
  };

  const fetchMonitorsDirectly = async () => {
    if (!token) {
      setInitialLoading(false);
      return;
    }
    try {
      const res = await fetch(`${API_URL}/api/targets`, { headers: authHeaders() });
      if (res.ok) {
        const data = await res.json();
        // Guarantee array shape to avoid runtime error
        const list = Array.isArray(data) ? data : (Array.isArray(data?.targets) ? data.targets : (Array.isArray(data?.data) ? data.data : []));
        setMonitors(list);

        // Resolve a shared ?monitor=<id> link once the list is available.
        // Runs only on the first load so it can't fight the user's navigation.
        if (!deepLinkResolved.current) {
          deepLinkResolved.current = true;
          const wanted = new URLSearchParams(window.location.search).get('monitor');
          if (wanted) {
            const match = list.find((m: any) => m.id === wanted);
            if (match) {
              setSelectedMonitor(match);
              setView('dashboard');
            }
          }
        }
      } else if (res.status === 401) {
        handleLogout();
      }
    } catch { } finally {
      setInitialLoading(false);
    }
  };

  const openSpModal = (page?: StatusPageData) => {
    if (monitors.length === 0) {
      fetchMonitorsDirectly();
    }
    if (page) {
      setEditingPage(page);
      setSpForm({ name: page.name, slug: page.slug, description: page.description || '', monitor_ids: page.monitor_ids, is_public: page.is_public });
    } else {
      setEditingPage(null);
      setSpForm(DEFAULT_SP_FORM);
    }
    setSpSearch('');
    setShowSpModal(true);
  };

  const handleSaveStatusPage = async () => {
    if (!spForm.name || !spForm.slug) { showToast('Name and slug are required.'); return; }
    setSpSaving(true);
    try {
      const h = { 'Content-Type': 'application/json', ...authHeaders() };
      const method = editingPage ? 'PUT' : 'POST';
      const url = editingPage ? `${API_URL}/api/status-pages/${editingPage.id}` : `${API_URL}/api/status-pages/`;
      const res = await fetch(url, { method, headers: h, body: JSON.stringify(spForm) });
      if (res.ok) { await fetchStatusPages(); setShowSpModal(false); }
      else { await handleApiResponseError(res, 'Failed to save status page'); }
    } catch { showToast('Failed to save status page.'); }
    setSpSaving(false);
  };

  const handleDeleteStatusPage = async (id: string) => {
    if (!window.confirm('Delete this status page?')) return;
    try {
      const res = await fetch(`${API_URL}/api/status-pages/${id}`, { method: 'DELETE', headers: authHeaders() });
      if (res.ok) await fetchStatusPages();
      else if (res.status === 401) handleLogout();
    } catch { }
  };

  const copyPublicUrl = async (slug: string) => {
    const url = `${window.location.origin}/status/${slug}`;
    const ok = await copyToClipboard(url);
    if (!ok) return;
    setCopiedSlug(slug);
    setTimeout(() => setCopiedSlug(null), 2000);
  };

  // The list is changed before the server answers, so a refused request must undo it.
  const finishBatch = async (requests: Promise<Response>[], action: string) => {
    const results = await Promise.allSettled(requests);
    if (results.some(r => r.status === 'fulfilled' && r.value.status === 401)) {
      handleLogout();
      return;
    }
    const failed = results.filter(r => r.status === 'rejected' || !r.value.ok).length;
    if (failed > 0) {
      showToast(`Could not ${action} ${failed} of ${results.length} monitor(s).`);
      await fetchMonitorsDirectly();
    }
  };

  const handleRenameTag = async (oldTag: string, newTag: string) => {
    if (!oldTag || !newTag || tagEquals(oldTag, newTag)) return;
    const trimmedNew = normalizeTag(newTag);
    const oldNorm = normalizeTag(oldTag);
    const affected = monitors.filter(m => tagIncludes(m.tags, oldNorm));

    setMonitors(prev => prev.map(m => {
      if (tagIncludes(m.tags, oldNorm)) {
        const current = normalizeTags(m.tags);
        const updatedTags = normalizeTags(current.map((t: string) => tagEquals(t, oldNorm) ? trimmedNew : t));
        return { ...m, tags: updatedTags };
      }
      return m;
    }));

    await finishBatch(affected.map(m => {
      const current = normalizeTags(m.tags);
      const updatedTags = normalizeTags(current.map((t: string) => tagEquals(t, oldNorm) ? trimmedNew : t));
      return fetch(`${API_URL}/api/targets/${encodeURIComponent(m.id)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
        body: JSON.stringify({ ...m, tags: updatedTags })
      });
    }), 'update');
  };

  const handleDeleteTag = async (tagToDelete: string) => {
    const target = normalizeTag(tagToDelete);
    const affected = monitors.filter(m => tagIncludes(m.tags, target));

    setMonitors(prev => prev.map(m => {
      if (tagIncludes(m.tags, target)) {
        const updatedTags = removeTags(m.tags, [target]);
        return { ...m, tags: updatedTags };
      }
      return m;
    }));

    await finishBatch(affected.map(m => {
      const updatedTags = removeTags(m.tags, [target]);
      return fetch(`${API_URL}/api/targets/${encodeURIComponent(m.id)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
        body: JSON.stringify({ ...m, tags: updatedTags })
      });
    }), 'update');
  };

  const handleAddTag = (_newTag: string) => { };

  const handleApplyBatchEdit = async (data: {
    tagAction: 'add' | 'replace' | 'remove' | 'keep';
    tagsStr: string;
    checkInterval: number | null;
    enabledState: 'enable' | 'disable' | 'keep';
  }) => {
    if (selectedMonitorIds.length === 0) return;

    const parsedInputTags = normalizeTags(data.tagsStr);
    const affected = monitors.filter(m => selectedMonitorIds.includes(m.id));

    setMonitors(prev => prev.map(m => {
      if (!selectedMonitorIds.includes(m.id)) return m;
      let newTags = normalizeTags(m.tags);
      if (data.tagAction === 'add') {
        newTags = mergeTags(newTags, parsedInputTags);
      } else if (data.tagAction === 'replace') {
        newTags = parsedInputTags;
      } else if (data.tagAction === 'remove') {
        newTags = removeTags(newTags, parsedInputTags);
      }
      return {
        ...m,
        tags: newTags,
        check_interval: data.checkInterval !== null ? data.checkInterval : m.check_interval,
        enabled: data.enabledState === 'keep' ? m.enabled : data.enabledState === 'enable'
      };
    }));

    await finishBatch(affected.map(m => {
      let newTags = normalizeTags(m.tags);
      if (data.tagAction === 'add') {
        newTags = mergeTags(newTags, parsedInputTags);
      } else if (data.tagAction === 'replace') {
        newTags = parsedInputTags;
      } else if (data.tagAction === 'remove') {
        newTags = removeTags(newTags, parsedInputTags);
      }
      const updatedTarget = {
        ...m,
        tags: newTags,
        check_interval: data.checkInterval !== null ? data.checkInterval : m.check_interval,
        enabled: data.enabledState === 'keep' ? m.enabled : data.enabledState === 'enable'
      };
      return fetch(`${API_URL}/api/targets/${encodeURIComponent(m.id)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
        body: JSON.stringify(updatedTarget)
      });
    }), 'update');
    setIsBatchEditModalOpen(false);
    setSelectedMonitorIds([]);
    setIsBatchMode(false);
  };

  const handleBatchToggleEnabled = async () => {
    if (selectedMonitorIds.length === 0) return;
    const affected = monitors.filter(m => selectedMonitorIds.includes(m.id));
    const allEnabled = affected.every(m => m.enabled);
    const targetState = !allEnabled;

    setMonitors(prev => prev.map(m => selectedMonitorIds.includes(m.id) ? { ...m, enabled: targetState } : m));

    await finishBatch(affected.map(m => fetch(`${API_URL}/api/targets/${encodeURIComponent(m.id)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: JSON.stringify({ ...m, enabled: targetState })
    })), 'update');
  };

  const handleBatchDelete = async () => {
    if (selectedMonitorIds.length === 0) return;
    if (!window.confirm(`Are you sure you want to delete ${selectedMonitorIds.length} selected monitor(s)?`)) return;

    const idsToDelete = [...selectedMonitorIds];
    setMonitors(prev => prev.filter(m => !idsToDelete.includes(m.id)));
    setSelectedMonitorIds([]);

    await finishBatch(idsToDelete.map(id => fetch(`${API_URL}/api/targets/${encodeURIComponent(id)}`, {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${token}` }
    })), 'delete');
  };

  const ENV_KEYWORDS = ['prod', 'production', 'staging', 'stag', 'dev', 'development', 'test', 'uat'];
  const isEnvTagHelper = (tag: string) => ENV_KEYWORDS.includes(tag.toLowerCase());

  // Safe list to ensure no non-array can crash the dashboard
  const safeMonitors = Array.isArray(monitors) ? monitors : [];

  const { allTags, groupTags, envTags, filteredMonitors, sidebarCounts } = useMemo(() => {
    const all = normalizeTags(safeMonitors.map(m => normalizeTags(m?.tags)).flat());
    const grp = all.filter(t => !isEnvTagHelper(t) && !isSiteTag(t));
    const presentEnv = all.filter(t => isEnvTagHelper(t));
    const env = normalizeTags(['prod', 'staging', 'dev', ...presentEnv]);

    const tagFiltered = safeMonitors.filter(m => {
      const matchSearch = m.name?.toLowerCase().includes(searchTerm.toLowerCase()) || m.host?.toLowerCase().includes(searchTerm.toLowerCase());

      const targetTags = normalizeTags(m.tags);
      const matchGroup = selectedGroupTag
        ? targetTags.some((t: string) => tagEquals(t, selectedGroupTag))
        : true;

      const matchEnv = selectedEnvTag
        ? targetTags.some((t: string) => {
          const tLower = t.toLowerCase();
          const selLower = selectedEnvTag.toLowerCase();
          if (tLower === selLower) return true;
          if ((selLower === 'staging' || selLower === 'stag') && (tLower === 'staging' || tLower === 'stag')) return true;
          if ((selLower === 'prod' || selLower === 'production') && (tLower === 'prod' || tLower === 'production')) return true;
          if ((selLower === 'dev' || selLower === 'development') && (tLower === 'dev' || tLower === 'development')) return true;
          return false;
        })
        : true;

      const matchSite = selectedSiteTag ? tagIncludes(targetTags, selectedSiteTag) : true;

      return matchSearch && matchGroup && matchEnv && matchSite;
    });

    const filtered = statusFilter
      ? tagFiltered.filter(m => statusBucket(m.status) === statusFilter)
      : tagFiltered;

    const counts = { total: tagFiltered.length, up: 0, down: 0, warn: 0 };
    for (const m of tagFiltered) {
      const bucket = statusBucket(m.status);
      if (bucket) counts[bucket]++;
    }

    return {
      allTags: all,
      groupTags: grp,
      envTags: env,
      filteredMonitors: filtered,
      sidebarCounts: counts
    };
  }, [safeMonitors, searchTerm, selectedGroupTag, selectedEnvTag, selectedSiteTag, statusFilter]);

  const allShownSelected = filteredMonitors.length > 0 && filteredMonitors.every((m: any) => selectedMonitorIds.includes(m.id));
  const selectedAllEnabled = safeMonitors.filter(m => selectedMonitorIds.includes(m.id)).every(m => m.enabled);

  /** True when anything is narrowing the sidebar list. */
  const isListFiltered = Boolean(searchTerm || selectedGroupTag || selectedEnvTag || selectedSiteTag || statusFilter);

  /** Count of active chip/status filters, surfaced on the disclosure header. */
  const activeFilterCount =
    (selectedGroupTag ? 1 : 0) + (selectedEnvTag ? 1 : 0) + (selectedSiteTag ? 1 : 0) + (statusFilter ? 1 : 0);

  const clearAllFilters = () => {
    setSearchTerm('');
    setSelectedGroupTag(null);
    setSelectedEnvTag(null);
    setSelectedSiteTag(null);
    setStatusFilter(null);
  };

  const downCount = (stats.status_summary?.down || 0) + (stats.status_summary?.critical || 0);
  const warnCount = (stats.status_summary?.warning || 0);

  const homeStats = useMemo(() => {
    const outages: any[] = [];
    let enabled = 0;
    let uptimeSum = 0;
    let uptimeCount = 0;
    let latencySum = 0;
    let latencyCount = 0;
    let slowCount = 0;

    for (const m of filteredMonitors) {
      if (m.enabled) {
        enabled++;
        uptimeSum += m.uptime_24h ?? 100;
        uptimeCount++;
      }
      const isSlow = m.response_time_ms != null && m.response_time_ms >= 1000;
      if (isSlow) slowCount++;
      if (m.status === 'down' || m.status === 'critical' || m.status === 'warning' || isSlow) {
        outages.push(m);
      }
      if (m.response_time_ms > 0) {
        latencySum += m.response_time_ms;
        latencyCount++;
      }
    }

    return {
      outages,
      enabled,
      paused: filteredMonitors.length - enabled,
      avgUptime: uptimeCount > 0 ? uptimeSum / uptimeCount : 100,
      avgLatency: latencyCount > 0 ? latencySum / latencyCount : 0,
      slowCount,
    };
  }, [filteredMonitors]);
  const sm = selectedMonitor;
  const isHostMetricType = sm && ['snmp', 'ssh', 'push'].includes(sm.type?.toLowerCase());
  const isDatabaseType = sm && ['db', 'mongodb', 'redis'].includes(sm.type?.toLowerCase());

  // Routing override for public status pages
  const pathname = window.location.pathname;
  if (pathname.startsWith('/status/')) {
    const slug = pathname.replace('/status/', '');
    return <PublicStatusPage slug={slug} />;
  }

  // Redesigned Sign-in screen (Calm, Left-Aligned, 60-Block Reactive Strip)
  if (!token) {
    const getStripBlockClass = (idx: number) => {
      // 1. Signed in or Password updated: all green
      if (loginStatus === 'success' || (authMode === 'reset' && resetNotice)) {
        return 'signin-strip-block success';
      }
      // 2. Sign-in failed or Link expired: all idle, last block red
      if (loginStatus === 'failed' || (authMode === 'reset' && resetTokenValid === false)) {
        if (idx === 59) return 'signin-strip-block failure';
        return 'signin-strip-block';
      }
      // 3. Signing in: blocks fill left to right
      if (loginStatus === 'signing-in') {
        if (idx < stripFillIndex) return 'signin-strip-block filling';
        return 'signin-strip-block';
      }
      // 4. Idle
      return 'signin-strip-block';
    };

    return (
      <div className="signin-screen">
        <div className="signin-panel">
        <header className="signin-header">
          <SnoompLogo variant="full" width={200} />
        </header>

        {/* Form Column: max-width 400px, left-aligned at 48px from edge */}
        <main className="signin-body">
          <div className="signin-form-col">
            {authMode === 'login' && (
              <>
                <h1 className="signin-heading">Sign in to Snoomp</h1>
                {authError && <div className="signin-alert" role="alert">{authError}</div>}

                <form onSubmit={handleLogin} aria-busy={loginStatus === 'signing-in'}>
                  <div className="signin-field-group">
                    <label htmlFor="login-username" className="signin-label">Username</label>
                    <input
                      id="login-username"
                      name="username"
                      autoComplete="username"
                      spellCheck={false}
                      type="text"
                      required
                      className="signin-input"
                      value={username}
                      onChange={e => setUsername(e.target.value)}
                      disabled={loginStatus === 'signing-in'}
                    />
                  </div>

                  <div className="signin-field-group">
                    <div className="signin-field-header">
                      <label htmlFor="login-password" className="signin-label">Password</label>
                      <button
                        type="button"
                        className="signin-link"
                        onClick={() => {
                          setAuthMode('forgot');
                          setAuthError('');
                          setForgotError('');
                          setForgotNotice('');
                          setLoginStatus('idle');
                        }}
                      >
                        Forgot password?
                      </button>
                    </div>
                    <div className="signin-input-wrapper">
                      <input
                        id="login-password"
                        name="password"
                        autoComplete="current-password"
                        type={showPassword ? 'text' : 'password'}
                        required
                        className="signin-input"
                        value={password}
                        onChange={e => setPassword(e.target.value)}
                        onKeyDown={e => setCapsLockOn(Boolean(e.getModifierState && e.getModifierState('CapsLock')))}
                        onKeyUp={e => setCapsLockOn(Boolean(e.getModifierState && e.getModifierState('CapsLock')))}
                        disabled={loginStatus === 'signing-in'}
                      />
                      <button
                        type="button"
                        className="signin-input-toggle"
                        aria-label={showPassword ? 'Hide password' : 'Show password'}
                        onClick={() => setShowPassword(p => !p)}
                        tabIndex={-1}
                      >
                        {showPassword ? <EyeSlash size={16} /> : <Eye size={16} />}
                      </button>
                    </div>
                    {capsLockOn && <div className="signin-caps-warn">Caps Lock is on</div>}
                  </div>

                  <button
                    type="submit"
                    className="signin-btn-primary"
                    disabled={loginStatus === 'signing-in'}
                  >
                    {loginStatus === 'signing-in' ? 'Signing in…' : 'Sign in'}
                  </button>
                </form>
              </>
            )}

            {authMode === 'forgot' && (
              <>
                {forgotNotice ? (
                  <>
                    <h1 className="signin-heading">Check your email</h1>
                    <p className="signin-subtext">
                      If an account matches what you entered, a reset link is on its way. Open it on this device to choose a new password.
                    </p>
                    <button
                      type="button"
                      className="signin-link"
                      onClick={() => {
                        setAuthMode('login');
                        setForgotNotice('');
                        setForgotError('');
                      }}
                    >
                      Back to sign in
                    </button>
                  </>
                ) : (
                  <>
                    <h1 className="signin-heading">Reset your password</h1>
                    <p className="signin-subtext">
                      Enter your username or email. We send a reset link to the email on your account.
                    </p>
                    {forgotError && <div className="signin-alert" role="alert">{forgotError}</div>}

                    <form onSubmit={handleForgotPassword}>
                      <div className="signin-field-group">
                        <label htmlFor="forgot-identifier" className="signin-label">Username or email</label>
                        <input
                          id="forgot-identifier"
                          name="identifier"
                          type="text"
                          required
                          className="signin-input"
                          value={forgotIdentifier}
                          onChange={e => setForgotIdentifier(e.target.value)}
                          disabled={forgotSubmitting}
                          autoComplete="username email"
                        />
                      </div>

                      <button
                        type="submit"
                        className="signin-btn-primary"
                        disabled={forgotSubmitting}
                      >
                        {forgotSubmitting ? 'Sending…' : 'Send reset link'}
                      </button>

                      <div style={{ marginTop: '16px', textAlign: 'center' }}>
                        <button
                          type="button"
                          className="signin-link"
                          onClick={() => {
                            setAuthMode('login');
                            setForgotError('');
                            setForgotNotice('');
                          }}
                        >
                          Back to sign in
                        </button>
                      </div>
                    </form>
                  </>
                )}
              </>
            )}

            {authMode === 'reset' && (
              <>
                {resetTokenValid === false ? (
                  <>
                    <h1 className="signin-heading">This link has expired</h1>
                    <div className="signin-alert" role="alert">
                      The reset link is invalid or has already been used. Request a new one to continue.
                    </div>
                    <button
                      type="button"
                      className="signin-btn-primary"
                      onClick={() => {
                        setAuthMode('forgot');
                        setResetError('');
                        setResetTokenValid(null);
                      }}
                    >
                      Request a new link
                    </button>
                    <div style={{ marginTop: '16px', textAlign: 'center' }}>
                      <button
                        type="button"
                        className="signin-link"
                        onClick={() => {
                          setAuthMode('login');
                          setResetError('');
                          setResetTokenValid(null);
                        }}
                      >
                        Back to sign in
                      </button>
                    </div>
                  </>
                ) : resetNotice ? (
                  <>
                    <h1 className="signin-heading">Password updated</h1>
                    <p className="signin-subtext">Sign in with your new password.</p>
                    <button
                      type="button"
                      className="signin-btn-primary"
                      onClick={() => {
                        setAuthMode('login');
                        setResetNotice('');
                        setResetError('');
                        setNewPassword('');
                        setConfirmPassword('');
                        setResetTokenValid(null);
                      }}
                    >
                      Sign in
                    </button>
                  </>
                ) : (
                  <>
                    <h1 className="signin-heading">Choose a new password</h1>
                    <p className="signin-subtext">Use at least 8 characters, with a letter and a number.</p>
                    {resetError && <div className="signin-alert" role="alert">{resetError}</div>}

                    <form onSubmit={handleResetPassword}>
                      <div className="signin-field-group">
                        <label htmlFor="reset-new-password" className="signin-label">New password</label>
                        <div className="signin-input-wrapper">
                          <input
                            id="reset-new-password"
                            name="newPassword"
                            type={showNewPassword ? 'text' : 'password'}
                            required
                            minLength={8}
                            className="signin-input"
                            value={newPassword}
                            onChange={e => setNewPassword(e.target.value)}
                            disabled={resetSubmitting}
                            autoComplete="new-password"
                          />
                          <button
                            type="button"
                            className="signin-input-toggle"
                            aria-label={showNewPassword ? 'Hide password' : 'Show password'}
                            onClick={() => setShowNewPassword(p => !p)}
                            tabIndex={-1}
                          >
                            {showNewPassword ? <EyeSlash size={16} /> : <Eye size={16} />}
                          </button>
                        </div>
                      </div>

                      <div className="signin-field-group">
                        <label htmlFor="reset-confirm-password" className="signin-label">Confirm new password</label>
                        <div className="signin-input-wrapper">
                          <input
                            id="reset-confirm-password"
                            name="confirmPassword"
                            type={showConfirmPassword ? 'text' : 'password'}
                            required
                            minLength={8}
                            className="signin-input"
                            value={confirmPassword}
                            onChange={e => setConfirmPassword(e.target.value)}
                            disabled={resetSubmitting}
                            autoComplete="new-password"
                          />
                          <button
                            type="button"
                            className="signin-input-toggle"
                            aria-label={showConfirmPassword ? 'Hide password' : 'Show password'}
                            onClick={() => setShowConfirmPassword(p => !p)}
                            tabIndex={-1}
                          >
                            {showConfirmPassword ? <EyeSlash size={16} /> : <Eye size={16} />}
                          </button>
                        </div>
                      </div>

                      <button
                        type="submit"
                        className="signin-btn-primary"
                        disabled={resetSubmitting}
                      >
                        {resetSubmitting ? 'Saving…' : 'Save new password'}
                      </button>

                      <div style={{ marginTop: '16px', textAlign: 'center' }}>
                        <button
                          type="button"
                          className="signin-link"
                          onClick={() => {
                            setAuthMode('login');
                            setResetError('');
                            setResetNotice('');
                          }}
                        >
                          Cancel
                        </button>
                      </div>
                    </form>
                  </>
                )}
              </>
            )}
          </div>
        </main>

        {/* 60-Block Reactive Strip */}
        <div className="signin-strip" aria-hidden="true">
          {Array.from({ length: 60 }).map((_, idx) => (
            <div key={idx} className={getStripBlockClass(idx)} />
          ))}
        </div>

        {/* Footer: Version on left, 36px Theme Toggle on right */}
        <footer className="signin-footer">
          <span className="signin-version">snoomp v{typeof __APP_VERSION__ !== 'undefined' ? __APP_VERSION__ : '1.5.1'}</span>
          <button
            type="button"
            className="signin-theme-toggle"
            aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
          >
            {theme === 'dark' ? <Sun size={20} /> : <Moon size={20} />}
          </button>
        </footer>
        </div>

        {/* data-theme keeps the logo in its dark-background colours */}
        <div className="signin-art" data-theme="dark" aria-hidden="true">
          <SnoompLogo width={1000} />
        </div>
      </div>
    );
  }

  return (
    <div className="app-root" style={{ display: 'flex', flexDirection: 'column', height: '100vh', overflow: 'hidden' }}>
      {/* Accessible high-contrast skip link in both dark and light themes (WCAG 1.4.3) */}
      <a href="#main-content" style={{ position: 'absolute', top: '-1000px', left: '12px', background: 'var(--bg-elevated)', color: 'var(--text-primary)', border: '2px solid var(--accent)', padding: '8px 16px', borderRadius: 'var(--radius-sm)', fontWeight: 600, fontSize: '14px', zIndex: 10000, boxShadow: '0 4px 12px var(--shadow)' }} onFocus={e => e.currentTarget.style.top = '12px'} onBlur={e => e.currentTarget.style.top = '-999px'}>Skip to main content</a>
      {toastMsg && (
        <div role="status" aria-live="polite" className="toast-notification">
          {toastMsg}
        </div>
      )}

      {/* ─────────────────────────────────────
          TOP NAVBAR
         ───────────────────────────────────── */}
      <nav className="top-navbar">
        {/* Drawer toggle — CSS hides it at/above the breakpoint, so it costs
            nothing on desktop and needs no viewport state to render. */}
        {view !== 'executive' && (
          <button
            type="button"
            ref={drawerToggleRef}
            className="sidebar-drawer-toggle"
            aria-label={sidebarOpen ? 'Close monitor list' : 'Open monitor list'}
            aria-expanded={sidebarOpen}
            aria-controls="sidebar-nav"
            onClick={() => setSidebarOpen(o => !o)}
          >
            {sidebarOpen ? <X size={20} aria-hidden="true" /> : <List size={20} aria-hidden="true" />}
          </button>
        )}

        {/* Logo and Wordmark */}
        <a
          href="#"
          className="navbar-logo"
          aria-label="Snoomp Dashboard Home"
          onClick={(e) => { e.preventDefault(); setSelectedMonitor(null); setView('dashboard'); }}
        >
          <SnoompLogo variant="ui" width={128} className="is-ui" />
          <SnoompLogo width={44} className="is-mark" />
        </a>

        <div className="navbar-spacer" />

        <div className="nav-links">
          <button
            type="button"
            className={`top-nav-link ${view === 'dashboard' && !selectedMonitor ? 'active' : ''}`}
            onClick={() => { setSelectedMonitor(null); setView('dashboard'); }}
          >
            Cockpit
          </button>

          <button
            type="button"
            className={`top-nav-link ${view === 'executive' ? 'active' : ''}`}
            onClick={() => setView('executive')}
          >
            Executive summary
          </button>

          <button
            type="button"
            className={`top-nav-link ${view === 'status-pages' ? 'active' : ''}`}
            onClick={() => setView('status-pages')}
          >
            Status pages
          </button>

          <button
            type="button"
            id="nav-hcp-storage"
            className={`top-nav-link ${view === 'hcp' ? 'active' : ''}`}
            onClick={() => { setSelectedMonitor(null); setView('hcp'); }}
          >
            HCP storage
          </button>
        </div>

        <div className="navbar-actions">

          {/* Static Live dot indicator */}
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '12px', fontWeight: 500, color: 'var(--muted)', marginLeft: '4px', marginRight: '4px' }}>
            <span style={{ width: '8px', height: '8px', borderRadius: '50%', background: 'var(--up)' }} aria-hidden="true" />
            <span>Live</span>
          </div>

          {/* 36px Icon Theme Toggle */}
          <button
            type="button"
            className="signin-theme-toggle"
            aria-label={`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`}
            onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
            style={{ marginRight: '8px' }}
          >
            {theme === 'dark' ? <Sun size={20} /> : <Moon size={20} />}
          </button>

          {/* User avatar */}
          <div ref={profileMenuRef} style={{ position: 'relative' }}>
            <button
              type="button"
              className="nav-avatar"
              onClick={() => setShowProfileMenu(!showProfileMenu)}
              title="Profile Options"
              aria-label="User account menu"
              aria-expanded={showProfileMenu}
              aria-haspopup="true"
              style={{ cursor: 'pointer', background: 'transparent', border: 'none' }}
            >
              {role === 'admin' ? 'A' : 'U'}
            </button>
            {showProfileMenu && (
              <div style={{
                position: 'absolute',
                top: 'calc(100% + 8px)',
                right: 0,
                background: 'var(--bg-elevated)',
                border: '1px solid var(--border)',
                borderRadius: 'var(--radius-md)',
                padding: '8px',
                width: '160px',
                boxShadow: '0 4px 12px rgba(0,0,0,0.5)',
                zIndex: 1000,
                display: 'flex',
                flexDirection: 'column',
                gap: '4px'
              }}>
                <button
                  onClick={() => { setShowProfileMenu(false); setShowPreferencesModal(true); }}
                  style={{ background: 'transparent', border: 'none', padding: '8px 12px', textAlign: 'left', cursor: 'pointer', borderRadius: '4px', fontSize: '14px', color: 'var(--text-primary)', display: 'flex', alignItems: 'center', gap: '8px' }}
                  onMouseEnter={(e) => e.currentTarget.style.background = 'rgba(var(--overlay-rgb), 0.05)'}
                  onMouseLeave={(e) => e.currentTarget.style.background = 'transparent'}
                >
                  <Sliders size={16} /> User Preferences
                </button>
                <button
                  onClick={() => { setShowProfileMenu(false); setShowUpdateModal(true); }}
                  style={{ background: 'transparent', border: 'none', padding: '8px 12px', textAlign: 'left', cursor: 'pointer', borderRadius: '4px', fontSize: '14px', color: 'var(--text-primary)', display: 'flex', alignItems: 'center', gap: '8px' }}
                  onMouseEnter={(e) => e.currentTarget.style.background = 'rgba(var(--overlay-rgb), 0.05)'}
                  onMouseLeave={(e) => e.currentTarget.style.background = 'transparent'}
                >
                  <ArrowCircleUp size={16} style={{ color: hasUpdate ? 'var(--accent-text)' : 'inherit' }} />
                  <span>Check for Updates</span>
                  {hasUpdate && (
                    <span style={{ marginLeft: 'auto', background: 'var(--accent)', color: 'var(--panel)', fontSize: '12px', fontWeight: 700, padding: '0px 8px', borderRadius: '8px' }}>
                      NEW
                    </span>
                  )}
                </button>
                <div style={{ height: '1px', background: 'var(--border)', margin: '4px 0' }} />
                <button
                  onClick={() => { setShowProfileMenu(false); handleLogout(); }}
                  style={{ background: 'transparent', border: 'none', padding: '8px 12px', textAlign: 'left', cursor: 'pointer', borderRadius: '4px', fontSize: '14px', color: 'var(--color-down)' }}
                  onMouseEnter={(e) => e.currentTarget.style.background = 'rgba(var(--down-rgb), 0.1)'}
                  onMouseLeave={(e) => e.currentTarget.style.background = 'transparent'}
                >
                  Log Out
                </button>
              </div>
            )}
          </div>
        </div>
      </nav>

      {stats.monitoring?.running === false && (
        <div role="alert" style={{ display: 'flex', alignItems: 'center', gap: '12px', padding: '8px 20px', background: 'var(--panel)', borderBottom: '2px solid var(--color-down)', color: 'var(--text)', fontSize: '14px' }}>
          <Warning size={20} weight="fill" style={{ color: 'var(--color-down)', flexShrink: 0 }} aria-hidden="true" />
          <span>
            <strong>Snoomp has stopped checking.</strong>{' '}
            {stats.monitoring.last_check
              ? `Last check: ${new Date(stats.monitoring.last_check).toLocaleString()}.`
              : 'No check has been recorded.'}{' '}
            The statuses below are out of date and outages are not reported. Check the worker on the server.
          </span>
        </div>
      )}

      {/* ─────────────────────────────────────
          BODY: Sidebar + Main
         ───────────────────────────────────── */}
      {initialLoading ? (
        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: '16px' }}>
          <SnoompLoader label="Initializing dashboard…" width={96} />
        </div>
      ) : (
        <div className="app-layout">

          {/* ─── SIDEBAR ─── */}
          {view !== 'executive' && (
            <aside
              id="sidebar-nav"
              className={`sidebar ${sidebarOpen ? 'is-open' : ''}`}
              aria-label="Monitors"
            >

              {/* Full-width "Add monitor" primary button */}
              {role !== 'viewer' && (
                <div style={{ padding: '0 var(--sidebar-gutter)', marginBottom: '8px' }}>
                  <button
                    type="button"
                    className="primary"
                    style={{
                      width: '100%',
                      height: '36px',
                      background: 'var(--accent)',
                      color: 'var(--btn-primary-text)',
                      border: 'none',
                      borderRadius: '8px',
                      fontWeight: 600,
                      fontSize: '14px',
                      cursor: 'pointer',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      gap: '8px'
                    }}
                    onClick={() => { setEditingMonitor(null); setIsModalOpen(true); setView('dashboard'); }}
                  >
                    <Plus size={16} /> Add monitor
                  </button>
                </div>
              )}

              {/* Search */}
              <div style={{ padding: '0 var(--sidebar-gutter)', marginBottom: '8px' }}>
                <div style={{ position: 'relative', width: '100%' }}>
                  <MagnifyingGlass size={16} style={{ position: 'absolute', left: '12px', top: '50%', transform: 'translateY(-50%)', color: 'var(--muted)', pointerEvents: 'none' }} />
                  <input
                    type="search"
                    aria-label="Search monitors"
                    placeholder="Search monitors…"
                    value={searchTerm}
                    onChange={e => setSearchTerm(e.target.value)}
                    style={{
                      width: '100%',
                      height: '36px',
                      background: 'var(--panel)',
                      border: '1px solid var(--field)',
                      borderRadius: '8px',
                      paddingLeft: '32px',
                      paddingRight: '12px',
                      fontSize: '14px',
                      color: 'var(--text)',
                      outline: 'none',
                      boxSizing: 'border-box'
                    }}
                  />
                </div>
              </div>

              {/* Status filter: 4 equal buttons (All, Up, Down, Warn) */}
              <div className="sidebar-status-filter-grid" role="group" aria-label="Filter by status">
                <button
                  type="button"
                  className={`sidebar-status-btn ${!statusFilter ? 'active' : ''}`}
                  aria-pressed={!statusFilter}
                  onClick={() => setStatusFilter(null)}
                >
                  <span className="sidebar-status-count all">{monitors.length}</span>
                  <span className="sidebar-status-label">All</span>
                </button>
                {STATUS_FILTERS.map(key => (
                  <button
                    key={key}
                    type="button"
                    className={`sidebar-status-btn ${statusFilter === key ? 'active' : ''}`}
                    aria-pressed={statusFilter === key}
                    onClick={() => setStatusFilter(statusFilter === key ? null : key)}
                  >
                    <span className={`sidebar-status-count ${key}`}>{sidebarCounts[key]}</span>
                    <span className="sidebar-status-label">{key === 'warn' ? 'Warn' : key === 'up' ? 'Up' : 'Down'}</span>
                  </button>
                ))}
              </div>

              {/* Sidebar filters: one row with Filters disclosure and Group by select */}
              <div style={{ padding: '0 var(--sidebar-gutter)', marginBottom: '8px' }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}>
                  <button
                    type="button"
                    className="sidebar-disclosure"
                    aria-expanded={filtersOpen}
                    aria-controls="sidebar-filter-panel"
                    onClick={toggleFilters}
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: '8px',
                      background: 'transparent',
                      border: 'none',
                      color: 'var(--text)',
                      fontSize: '14px',
                      fontWeight: 500,
                      cursor: 'pointer',
                      padding: '4px 0'
                    }}
                  >
                    <CaretDown
                      size={12}
                      style={{
                        transform: filtersOpen ? 'rotate(0deg)' : 'rotate(-90deg)',
                        transition: 'transform var(--t-fast)'
                      }}
                    />
                    <span>Filters</span>
                    {activeFilterCount > 0 && (
                      <span style={{ fontSize: '12px', background: 'var(--panel2)', color: 'var(--accent-text)', padding: '0px 8px', borderRadius: '12px', fontWeight: 600 }}>
                        {activeFilterCount}
                      </span>
                    )}
                  </button>

                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <label htmlFor="sidebar-group-by-select" style={{ fontSize: '12px', color: 'var(--muted)', whiteSpace: 'nowrap' }}>
                      Group by
                    </label>
                    <select
                      id="sidebar-group-by-select"
                      aria-label="Group monitors by"
                      value={groupBy}
                      onChange={(e) => {
                        const val = e.target.value as 'none' | 'tags' | 'type';
                        setGroupBy(val);
                        localStorage.setItem('snoomp_group_by', val);
                      }}
                      style={{
                        width: 'auto',
                        flexShrink: 0,
                        minHeight: '32px',
                        padding: '4px 8px',
                        fontSize: '12px',
                        borderRadius: '8px',
                        background: 'var(--panel)',
                        border: '1px solid var(--field)',
                        color: 'var(--text)'
                      }}
                    >
                      <option value="none">Ungrouped</option>
                      <option value="tags">Tags</option>
                      <option value="type">Type</option>
                    </select>
                  </div>
                </div>

                {filtersOpen && (
                  <div id="sidebar-filter-panel" style={{ marginTop: '8px', display: 'flex', flexDirection: 'column', gap: '12px', padding: '12px', background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: '8px' }}>
                    <div>
                      <div style={{ fontSize: '12px', color: 'var(--muted)', marginBottom: '8px' }}>
                        System or application group
                      </div>
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px' }}>
                        <button
                          type="button"
                          className={`filter-chip ${!selectedGroupTag ? 'active' : ''}`}
                          onClick={() => setSelectedGroupTag(null)}
                          aria-pressed={!selectedGroupTag}
                          style={{ fontSize: '12px', height: '24px', minHeight: '24px', padding: '0 8px', borderRadius: '8px', border: '1px solid var(--border)', background: !selectedGroupTag ? 'var(--panel2)' : 'transparent', color: 'var(--text)', cursor: 'pointer' }}
                        >
                          All systems
                        </button>
                        {groupTags.map(tag => (
                          <TagChip
                            key={tag}
                            tag={tag}
                            isLight={theme === 'light'}
                            tagColorsMap={instanceSettings?.appearance?.tag_colors}
                            selected={selectedGroupTag === tag}
                            onClick={() => setSelectedGroupTag(selectedGroupTag === tag ? null : tag)}
                          />
                        ))}
                      </div>
                    </div>

                    <div>
                      <div style={{ fontSize: '12px', color: 'var(--muted)', marginBottom: '8px' }}>
                        Environment
                      </div>
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px' }}>
                        <button
                          type="button"
                          className={`filter-chip ${!selectedEnvTag ? 'active' : ''}`}
                          onClick={() => setSelectedEnvTag(null)}
                          aria-pressed={!selectedEnvTag}
                          style={{ fontSize: '12px', height: '24px', minHeight: '24px', padding: '0 8px', borderRadius: '8px', border: '1px solid var(--border)', background: !selectedEnvTag ? 'var(--panel2)' : 'transparent', color: 'var(--text)', cursor: 'pointer' }}
                        >
                          All environments
                        </button>
                        {envTags.map(tag => (
                          <TagChip
                            key={tag}
                            tag={tag}
                            isLight={theme === 'light'}
                            tagColorsMap={instanceSettings?.appearance?.tag_colors}
                            selected={selectedEnvTag === tag}
                            onClick={() => setSelectedEnvTag(selectedEnvTag === tag ? null : tag)}
                          />
                        ))}
                      </div>
                    </div>

                    <div>
                      <div style={{ fontSize: '12px', color: 'var(--muted)', marginBottom: '8px' }}>
                        Site
                      </div>
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px' }}>
                        <button
                          type="button"
                          className={`filter-chip ${!selectedSiteTag ? 'active' : ''}`}
                          onClick={() => setSelectedSiteTag(null)}
                          aria-pressed={!selectedSiteTag}
                          style={{ fontSize: '12px', height: '24px', minHeight: '24px', padding: '0 8px', borderRadius: '8px', border: '1px solid var(--border)', background: !selectedSiteTag ? 'var(--panel2)' : 'transparent', color: 'var(--text)', cursor: 'pointer' }}
                        >
                          All sites
                        </button>
                        {SITE_TAGS.map(tag => (
                          <TagChip
                            key={tag}
                            tag={tag}
                            isLight={theme === 'light'}
                            tagColorsMap={instanceSettings?.appearance?.tag_colors}
                            selected={selectedSiteTag === tag}
                            onClick={() => setSelectedSiteTag(selectedSiteTag === tag ? null : tag)}
                          />
                        ))}
                      </div>
                    </div>
                  </div>
                )}
              </div>

              {/* Number of monitors shown, and the switch to select several */}
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '0 var(--sidebar-gutter)', minHeight: '28px' }}>
                <span style={{ fontSize: '12px', color: 'var(--muted)' }}>
                  {filteredMonitors.length} {filteredMonitors.length === 1 ? 'monitor' : 'monitors'}
                </span>
                {role !== 'viewer' && filteredMonitors.length > 0 && (
                  <button
                    type="button"
                    className="secondary"
                    aria-pressed={isBatchMode}
                    title={isBatchMode ? 'Stop selecting' : 'Select several monitors to edit, pause or delete'}
                    onClick={() => { setIsBatchMode(!isBatchMode); setSelectedMonitorIds([]); }}
                    style={{ fontSize: '12px', padding: '4px 8px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                  >
                    <CheckSquare size={16} aria-hidden="true" /> {isBatchMode ? 'Cancel' : 'Select'}
                  </button>
                )}
              </div>

              {/* Batch Action Bar */}
              {isBatchMode && (
                <div style={{ background: 'var(--bg-elevated)', border: '1px solid var(--accent-glow)', padding: '12px 12px', borderRadius: '12px', margin: '8px 12px 4px', display: 'flex', flexDirection: 'column', gap: '8px' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span style={{ fontSize: '12px', fontWeight: '700', color: 'var(--accent-text)' }}>
                      {selectedMonitorIds.length} Selected
                    </span>
                    <button
                      type="button"
                      className="secondary"
                      style={{ fontSize: '12px', padding: '4px 8px' }}
                      onClick={() => {
                        if (allShownSelected) {
                          setSelectedMonitorIds([]);
                        } else {
                          setSelectedMonitorIds(prev => Array.from(new Set([...prev, ...filteredMonitors.map(m => m.id)])));
                        }
                      }}
                    >
                      {allShownSelected ? 'Deselect All' : 'Select All'}
                    </button>
                  </div>

                  {selectedMonitorIds.length > 0 && (
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '8px' }}>
                      <button
                        type="button"
                        onClick={() => setIsBatchEditModalOpen(true)}
                        style={{ fontSize: '12px', padding: '8px 8px', background: 'var(--accent-dim)', color: 'var(--accent-text)', border: '1px solid var(--accent-glow)', borderRadius: '8px', fontWeight: 600, cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '4px' }}
                      >
                        <PencilSimple size={16} aria-hidden="true" /> Edit
                      </button>
                      <button
                        type="button"
                        onClick={handleBatchToggleEnabled}
                        style={{ fontSize: '12px', padding: '8px 8px', background: 'var(--surface-raised)', color: 'var(--text-primary)', border: '1px solid var(--border)', borderRadius: '8px', fontWeight: 600, cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '4px' }}
                      >
                        <Power size={16} aria-hidden="true" /> {selectedAllEnabled ? 'Pause' : 'Enable'}
                      </button>
                      <button
                        type="button"
                        onClick={handleBatchDelete}
                        style={{ fontSize: '12px', padding: '8px 8px', background: 'var(--color-down-glow)', color: 'var(--color-down)', border: '1px solid var(--border)', borderRadius: '8px', fontWeight: 600, cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '4px' }}
                      >
                        <Trash size={16} aria-hidden="true" /> Delete
                      </button>
                    </div>
                  )}
                </div>
              )}

              {/* Monitor list — flat, or grouped into collapsible sections */}
              <div className="sidebar-list">
                {(() => {
                  if (filteredMonitors.length === 0) {
                    return (
                      <div style={{ padding: '20px', textAlign: 'center', color: 'var(--text-muted)', fontSize: '12px', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '8px' }}>
                        <span>No monitors match your filters.</span>
                        {isListFiltered && (
                          <button
                            type="button"
                            onClick={clearAllFilters}
                            style={{
                              fontSize: '12px',
                              padding: '4px 12px',
                              borderRadius: '8px',
                              background: 'var(--bg-elevated)',
                              border: '1px solid var(--border)',
                              color: 'var(--accent-text)',
                              cursor: 'pointer'
                            }}
                          >
                            Clear filters
                          </button>
                        )}
                      </div>
                    );
                  }

                  // Renders one monitor row in the sidebar list using memoized component
                  const renderMonitorItem = (m: any) => {
                    const isActive = sm?.id === m.id && view === 'dashboard';
                    const isSelected = selectedMonitorIds.includes(m.id);
                    return (
                      <MonitorRow
                        key={m.id}
                        monitor={m}
                        isActive={isActive}
                        isBatchMode={isBatchMode}
                        isSelected={isSelected}
                        slaConfig={instanceSettings.sla}
                        onSelect={handleSelectMonitorRow}
                        onToggleSelect={handleToggleSelectMonitorRow}
                      />
                    );
                  };

                  if (groupBy === 'none') {
                    return filteredMonitors.map(renderMonitorItem);
                  }

                  // Group monitors by their first tag, or "UNGROUPED"
                  const groups: { [key: string]: any[] } = {};
                  filteredMonitors.forEach(m => {
                    let groupKey = 'UNGROUPED';
                    if (groupBy === 'tags') {
                      const norm = normalizeTags(m.tags);
                      groupKey = norm.length > 0 ? norm[0] : 'UNGROUPED';
                    } else if (groupBy === 'type') {
                      groupKey = m.type ? m.type.toUpperCase() : 'UNKNOWN';
                    }

                    if (!groups[groupKey]) {
                      groups[groupKey] = [];
                    }
                    groups[groupKey].push(m);
                  });

                  const toggleGroup = (groupName: string) => {
                    setCollapsedGroups(prev =>
                      prev.includes(groupName)
                        ? prev.filter(g => g !== groupName)
                        : [...prev, groupName]
                    );
                  };

                  return Object.keys(groups).sort((a, b) => {
                    if (a === 'UNGROUPED') return 1;
                    if (b === 'UNGROUPED') return -1;
                    return a.localeCompare(b);
                  }).map(groupName => {
                    const isCollapsed = collapsedGroups.includes(groupName);
                    const groupMonitors = groups[groupName];
                    const activeCount = groupMonitors.filter(m => m.status === 'up').length;

                    return (
                      <div key={groupName} style={{ marginBottom: '8px' }}>
                        <button
                          type="button"
                          className="sidebar-group-header"
                          onClick={() => toggleGroup(groupName)}
                          aria-expanded={!isCollapsed}
                          aria-label={`Toggle ${groupName} group`}
                        >
                          <div className={`group-header-title ${isCollapsed ? 'collapsed' : ''}`}>
                            <CaretDown size={12} />
                            <span>{groupName}</span>
                          </div>
                          <span className="group-count-badge">
                            {activeCount}/{groupMonitors.length}
                          </span>
                        </button>
                        {!isCollapsed && (
                          <div style={{ paddingLeft: '4px' }}>
                            {groupMonitors.map(renderMonitorItem)}
                          </div>
                        )}
                      </div>
                    );
                  });
                })()}
              </div>

              {/* Version Footer Badge */}
              <div style={{ padding: '12px 16px', borderTop: '1px solid var(--border)', fontSize: '12px', color: 'var(--text-muted)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginTop: 'auto' }}>
                <span>Snoomp Enterprise</span>
                <button
                  type="button"
                  onClick={() => setShowUpdateModal(true)}
                  title={hasUpdate ? `Update available: v${latestVersion} (Click to inspect)` : 'Click to check for updates'}
                  style={{
                    background: hasUpdate ? 'var(--accent-dim)' : 'var(--bg-elevated)',
                    border: `1px solid ${hasUpdate ? 'var(--accent)' : 'var(--border)'}`,
                    minHeight: '28px',
                    padding: '4px 8px',
                    borderRadius: '12px',
                    fontWeight: 600,
                    color: 'var(--accent-text)',
                    cursor: 'pointer',
                    display: 'flex',
                    alignItems: 'center',
                    gap: '4px',
                    transition: 'all 0.15s ease'
                  }}
                  onMouseEnter={(e) => { e.currentTarget.style.borderColor = 'var(--accent)'; }}
                  onMouseLeave={(e) => { e.currentTarget.style.borderColor = hasUpdate ? 'var(--accent)' : 'var(--border)'; }}
                >
                  {hasUpdate && (
                    <span
                      style={{
                        width: '8px',
                        height: '8px',
                        borderRadius: '50%',
                        background: 'var(--accent)',
                        boxShadow: '0 0 6px var(--accent)'
                      }}
                    />
                  )}
                  <span>{appVersion}</span>
                  {hasUpdate && <span style={{ fontSize: '12px', opacity: 0.9 }}>• Update</span>}
                </button>
              </div>
            </aside>
          )}

          {/* ─── MAIN PANEL ─── */}
          {/* Scrim. Only hit-testable while the drawer is open (CSS), and
              presentational — Esc and the toggle are the labelled affordances. */}
          <div
            className={`sidebar-scrim ${sidebarOpen ? 'is-open' : ''}`}
            onClick={() => setSidebarOpen(false)}
            aria-hidden="true"
          />

          <main id="main-content" className="main-content" ref={mainContentRef}>

            {view === 'executive' ? (
              <React.Suspense fallback={<ChartSkeleton height={360} />}>
                <ExecutiveDashboard
                  targets={monitors}
                  slaConfig={instanceSettings.sla}
                  slaTrend={slaTrend}
                  slaTrendLoading={slaTrendLoading}
                  onSelectDomain={tag => {
                    setSelectedGroupTag(tag);
                    setSelectedMonitor(null);
                    setView('dashboard');
                  }}
                  onPrint={() => getPdf('/api/reports/executive.pdf', 'executive')}
                  downloadingPdf={downloadingPdf === 'executive'}
                />
              </React.Suspense>
            ) : view === 'status-pages' ? (
              <div className="status-pages-view anim-fade-in">
                <div className="status-pages-header">
                  <div>
                    <h2>Status Pages</h2>
                    <p style={{ fontSize: '14px', color: 'var(--text-muted)', marginTop: '4px' }}>
                      Create public-facing status pages for your monitors
                    </p>
                  </div>
                  <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                    <button
                      className="secondary"
                      onClick={() => getPdf('/api/reports/fleet.pdf', 'statusPages')}
                      style={{ display: 'flex', alignItems: 'center', gap: '8px' }}
                    >
                      <Printer size={16} aria-hidden="true" />
                      {downloadingPdf === 'statusPages' ? 'Building PDF…' : 'Download PDF'}
                    </button>
                    {role !== 'viewer' && (
                      <button type="button" className="primary" onClick={() => openSpModal()}>
                        <Plus size={16} /> New Status Page
                      </button>
                    )}
                  </div>
                </div>

                {statusPages.length === 0 ? (
                  <div className="empty-state" style={{ height: 'auto', padding: '60px 40px' }}>
                    <div className="empty-state-icon">
                      <Globe size={24} style={{ color: 'var(--text-muted)' }} />
                    </div>
                    <h2>No Status Pages Yet</h2>
                    <p>Create a public status page to share your system health with users, customers, or stakeholders (no login required).</p>
                    {role !== 'viewer' && (
                      <button onClick={() => openSpModal()} style={{ marginTop: '20px' }}>
                        <Plus size={16} /> Create First Status Page
                      </button>
                    )}
                  </div>
                ) : (
                  <div className="status-page-cards">
                    {statusPages.map(page => (
                      <div key={page.id} className="sp-card">
                        <div className="sp-card-name">{page.name}</div>
                        <div className="sp-card-slug">
                          <Globe size={12} />
                          /status/{page.slug}
                        </div>
                        {page.description && (
                          <div className="sp-card-desc">{page.description}</div>
                        )}

                        {/* Public URL copy row */}
                        <div className="sp-url-row">
                          <input
                            readOnly
                            value={`${window.location.origin}/status/${page.slug}`}
                            style={{ fontSize: '12px', color: 'var(--text-muted)' }}
                          />
                          <IconButton
                            icon={copiedSlug === page.slug ? <Check size={16} /> : <Copy size={16} />}
                            variant={copiedSlug === page.slug ? 'success' : 'cyan'}
                            size="sm"
                            onClick={() => copyPublicUrl(page.slug)}
                            title="Copy public URL"
                            aria-label="Copy public URL"
                          />
                          <IconButton
                            icon={<ArrowSquareOut size={16} />}
                            variant="cyan"
                            size="sm"
                            onClick={() => window.open(`/status/${page.slug}`, '_blank')}
                            title="Open public page"
                            aria-label="Open public page"
                          />
                        </div>

                        <div className="sp-card-footer">
                          <span className="sp-monitor-count">
                            {page.monitor_ids.length} monitor{page.monitor_ids.length !== 1 ? 's' : ''}
                          </span>
                          <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                            {page.is_public && <span className="sp-public-badge">Public</span>}
                            {role !== 'viewer' && (
                              <>
                                <IconButton
                                  icon={<PencilSimple size={16} />}
                                  variant="accent"
                                  size="sm"
                                  onClick={() => openSpModal(page)}
                                  title="Edit Status Page"
                                  aria-label="Edit Status Page"
                                />
                                <IconButton
                                  icon={<Trash size={16} />}
                                  variant="danger"
                                  size="sm"
                                  onClick={() => handleDeleteStatusPage(page.id)}
                                  title="Delete Status Page"
                                  aria-label="Delete Status Page"
                                />
                              </>
                            )}
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>

            ) : view === 'hcp' ? (
              <React.Suspense fallback={<ChartSkeleton height={360} />}>
                <HcpStorageDashboard token={token} apiUrl={API_URL} onToast={showToast} />
              </React.Suspense>
            ) : sm ? (
              <div className="anim-fade-in">

                {/* Sticky header */}
                <div className="monitor-detail-header">
                  <div>
                    <div className="detail-title-row" style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
                      {/* Status chip (dot + capitalized status e.g. "Up") */}
                      {(() => {
                        const rawStatus = (sm.status || 'off').toLowerCase();
                        const statusKey = rawStatus === 'up' ? 'up' : rawStatus === 'down' ? 'down' : (rawStatus === 'warning' || rawStatus === 'warn') ? 'warn' : 'off';
                        const dotColor = statusKey === 'up' ? 'var(--up)' : statusKey === 'down' ? 'var(--down)' : statusKey === 'warn' ? 'var(--warn)' : 'var(--muted)';
                        const statusLabel = statusKey === 'up' ? 'Up' : statusKey === 'down' ? 'Down' : statusKey === 'warn' ? 'Warn' : 'Off';
                        return (
                          <div
                            style={{
                              display: 'inline-flex',
                              alignItems: 'center',
                              gap: '8px',
                              padding: '4px 8px',
                              borderRadius: '8px',
                              background: 'var(--panel2)',
                              border: '1px solid var(--border)',
                              fontSize: '12px',
                              fontWeight: 600,
                              color: 'var(--text)'
                            }}
                          >
                            <span
                              style={{
                                width: '8px',
                                height: '8px',
                                borderRadius: '50%',
                                backgroundColor: dotColor,
                                flexShrink: 0
                              }}
                              aria-hidden="true"
                            />
                            <span>{statusLabel}</span>
                          </div>
                        );
                      })()}
                      <h1 style={{ fontSize: '28px', fontWeight: 600, color: 'var(--text)', margin: 0 }}>
                        {sm.name}
                      </h1>
                    </div>
                    {/* Meta line: host:port and latency in mono, then tag chips */}
                    <div style={{ display: 'flex', alignItems: 'center', gap: '12px', marginTop: '8px', flexWrap: 'wrap' }}>
                      <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--muted)' }}>
                        {sm.type?.toLowerCase().startsWith('http') ? (
                          <a
                            href={`${sm.type}://${sm.host}${sm.port ? `:${sm.port}` : ''}${sm.path || ''}`}
                            target="_blank"
                            rel="noreferrer"
                            style={{ color: 'var(--accent-text)', textDecoration: 'none' }}
                          >
                            {sm.host}{sm.port ? `:${sm.port}` : ''}{sm.path || ''}
                          </a>
                        ) : (
                          <>{sm.host}{sm.port ? `:${sm.port}` : ''}{sm.path || ''}</>
                        )}
                        {sm.response_time_ms > 0 && (
                          <span style={{ marginLeft: '12px', color: 'var(--text)', fontVariantNumeric: 'tabular-nums' }}>
                            {sm.response_time_ms.toFixed(1)} ms
                          </span>
                        )}
                      </div>
                      {sm.tags && sm.tags.length > 0 && (
                        <div style={{ display: 'inline-flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                          {normalizeTags(sm.tags).map((t: string) => (
                            <TagChip key={t} tag={t} isLight={theme === 'light'} tagColorsMap={instanceSettings.appearance?.tag_colors} />
                          ))}
                        </div>
                      )}
                    </div>
                  </div>

                  <div className="monitor-detail-actions" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    {role !== 'viewer' && (
                      <>
                        <button
                          type="button"
                          className="primary"
                          style={{
                            display: 'inline-flex',
                            alignItems: 'center',
                            gap: '8px',
                            padding: '8px 16px',
                            fontSize: '14px',
                            fontWeight: 600,
                            borderRadius: '8px',
                            height: '36px',
                            minHeight: '36px'
                          }}
                          onClick={() => handleRefreshMonitor(sm.id)}
                          title="Trigger immediate check"
                        >
                          <Icon icon={ArrowsClockwise} size={16} />
                          <span>Check now</span>
                        </button>

                        <button
                          type="button"
                          className="secondary"
                          style={{
                            display: 'inline-flex',
                            alignItems: 'center',
                            gap: '8px',
                            padding: '8px 16px',
                            fontSize: '14px',
                            fontWeight: 500,
                            borderRadius: '8px',
                            height: '36px',
                            minHeight: '36px'
                          }}
                          onClick={() => handleToggleMonitor(sm)}
                          title={sm.enabled ? 'Pause monitor' : 'Resume monitor'}
                        >
                          <Icon icon={sm.enabled ? Pause : Play} size={16} />
                          <span>{sm.enabled ? 'Pause' : 'Resume'}</span>
                        </button>
                      </>
                    )}

                    <div style={{ position: 'relative' }} ref={detailMenuRef}>
                      <IconButton
                        ref={detailMenuBtnRef}
                        icon={<Icon icon={DotsThreeVertical} size={20} weight="bold" />}
                        variant="neutral"
                        size="md"
                        title="More actions"
                        aria-label="More actions"
                        aria-expanded={detailMenuOpen}
                        aria-haspopup="true"
                        onClick={() => setDetailMenuOpen(prev => !prev)}
                      />

                      {detailMenuOpen && (
                        <div
                          className="overflow-dropdown-menu"
                          aria-label="Monitor actions"
                          style={{ minWidth: '264px', whiteSpace: 'nowrap' }}
                        >
                          <button
                            type="button"
                            className="dropdown-item"
                            onClick={async () => {
                              setDetailMenuOpen(false);
                              detailMenuBtnRef.current?.focus();
                              const url = monitorShareUrl(sm.id);
                              const ok = await copyToClipboard(url);
                              setShareState(ok ? 'copied' : 'failed');
                              setTimeout(() => setShareState('idle'), 2500);
                            }}
                          >
                            <Icon icon={shareState === 'copied' ? Check : Copy} size={16} />
                            <span>{shareState === 'copied' ? 'Link copied' : 'Copy link'}</span>
                          </button>

                          <button
                            type="button"
                            className="dropdown-item"
                            onClick={() => {
                              setDetailMenuOpen(false);
                              detailMenuBtnRef.current?.focus();
                              handleGenerateReport(sm, 168);
                            }}
                          >
                            <Icon icon={FileText} size={16} />
                            <span>Availability report (7 days)</span>
                          </button>

                          <button
                            type="button"
                            className="dropdown-item"
                            onClick={() => {
                              setDetailMenuOpen(false);
                              detailMenuBtnRef.current?.focus();
                              handleGenerateUtilizationReport(sm, 168);
                            }}
                          >
                            <Icon icon={Pulse} size={16} />
                            <span>Utilization report (7 days)</span>
                          </button>

                          {role !== 'viewer' && (
                            <>
                              <button
                                type="button"
                                className="dropdown-item"
                                onClick={() => {
                                  setDetailMenuOpen(false);
                                  detailMenuBtnRef.current?.focus();
                                  setEditingMonitor(sm);
                                  setIsModalOpen(true);
                                }}
                              >
                                <Icon icon={PencilSimple} size={16} />
                                <span>Edit monitor</span>
                              </button>

                              <div className="dropdown-divider" />

                              <button
                                type="button"
                                className="dropdown-item dropdown-item--danger"
                                style={{ color: 'var(--down)' }}
                                onClick={() => {
                                  setDetailMenuOpen(false);
                                  detailMenuBtnRef.current?.focus();
                                  handleDeleteMonitor(sm.id);
                                }}
                              >
                                <Icon icon={Trash} size={16} />
                                <span>Delete monitor</span>
                              </button>
                            </>
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                </div>

                <div className="monitor-detail-body" style={{ padding: '24px 28px', display: 'flex', flexDirection: 'column', gap: '16px' }}>
                  {/* Last 60 checks */}
                  {(() => {
                    const upChecks = heartbeats.filter((hb: any) => hb.status === 'up').length;
                    const totalChecks = heartbeats.length;
                    const summaryText = `${upChecks} of ${totalChecks} up`;
                    return (
                      <div className="detail-section" style={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: '12px', padding: '20px' }}>
                      <div className="section-title" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '12px' }}>
                        <h2 style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)', margin: 0 }}>Last 60 checks</h2>
                        <span style={{ fontSize: '12px', color: 'var(--muted)', fontFamily: 'var(--font-mono)', fontVariantNumeric: 'tabular-nums' }}>
                          {summaryText}
                        </span>
                      </div>
                      <div
                        className="heartbeat-timeline"
                        role="img"
                        aria-label={summaryText}
                        style={{ display: 'flex', gap: '4px', height: '28px', width: '100%' }}
                      >
                        {heartbeats.map((hb: any, i: number) => (
                          <div
                            key={hb.id || i}
                            className={`hb-block ${hb.status}`}
                            style={{ flex: 1, borderRadius: '2px', minWidth: 0 }}
                            title={`${new Date(hb.checked_at).toLocaleString()} - Status: ${(hb.status || '').toUpperCase()} - Latency: ${new Intl.NumberFormat(navigator.language).format(hb.response_time_ms || 0)} ms${hb.error ? ' - ' + hb.error : ''}`}
                          />
                        ))}
                        {heartbeats.length === 0 && (
                          <div style={{ color: 'var(--muted)', fontSize: '12px', display: 'flex', alignItems: 'center' }}>
                            No heartbeat data yet.
                          </div>
                        )}
                      </div>
                      <div className="timeline-footer" style={{ display: 'flex', justifyContent: 'space-between', marginTop: '8px', fontSize: '12px', color: 'var(--muted)' }}>
                        <span>Oldest</span>
                        <span>Now</span>
                      </div>
                    </div>
                  );
                })()}

                {/* Host Resource Metrics (snmp, ssh, push) */}
                {isHostMetricType && sm.metrics && (
                  <>
                    <div className="system-metrics-grid" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 340px), 1fr))', gap: '16px' }}>
                      {/* Resources panel */}
                      <div className="system-panel" style={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: '12px', padding: '20px' }}>
                        <h2 style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)', margin: '0 0 16px 0' }}>Resources</h2>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
                          {/* CPU Row */}
                          {(() => {
                            const pct = sm.metrics.cpu_percent ?? 0;
                            const meterColor = pct >= 90 ? 'var(--down)' : pct >= 80 ? 'var(--warn)' : 'var(--bar)';
                            return (
                              <div>
                                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: '8px' }}>
                                  <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px' }}>
                                    <span style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)' }}>CPU</span>
                                    {sm.metrics.cpu_cores != null && (
                                      <span style={{ fontSize: '12px', color: 'var(--muted)' }}>
                                        {sm.metrics.cpu_cores} cores
                                      </span>
                                    )}
                                  </div>
                                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 600, color: 'var(--text)', fontVariantNumeric: 'tabular-nums' }}>
                                    {Math.round(pct)}%
                                  </span>
                                </div>
                                <div
                                  role="progressbar"
                                  aria-valuenow={Math.round(pct)}
                                  aria-valuemin={0}
                                  aria-valuemax={100}
                                  aria-label="CPU usage"
                                  style={{ height: '8px', background: 'var(--track)', borderRadius: '4px', overflow: 'hidden' }}
                                >
                                  <div style={{ width: `${Math.min(100, Math.max(0, pct))}%`, height: '100%', backgroundColor: meterColor, transition: 'width 0.2s ease' }} />
                                </div>
                              </div>
                            );
                          })()}

                          {/* Memory Row */}
                          {(() => {
                            const pct = sm.metrics.mem_percent ?? 0;
                            const meterColor = pct >= 90 ? 'var(--down)' : pct >= 80 ? 'var(--warn)' : 'var(--bar)';
                            return (
                              <div>
                                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: '8px' }}>
                                  <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px' }}>
                                    <span style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)' }}>Memory</span>
                                    {sm.metrics.ram_total_gb != null && (
                                      <span style={{ fontSize: '12px', color: 'var(--muted)' }}>
                                        {sm.metrics.ram_total_gb} GB total
                                      </span>
                                    )}
                                  </div>
                                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 600, color: 'var(--text)', fontVariantNumeric: 'tabular-nums' }}>
                                    {Math.round(pct)}%
                                  </span>
                                </div>
                                <div
                                  role="progressbar"
                                  aria-valuenow={Math.round(pct)}
                                  aria-valuemin={0}
                                  aria-valuemax={100}
                                  aria-label="Memory usage"
                                  style={{ height: '8px', background: 'var(--track)', borderRadius: '4px', overflow: 'hidden' }}
                                >
                                  <div style={{ width: `${Math.min(100, Math.max(0, pct))}%`, height: '100%', backgroundColor: meterColor, transition: 'width 0.2s ease' }} />
                                </div>
                              </div>
                            );
                          })()}

                          {/* Disk Row */}
                          {(() => {
                            const pct = sm.metrics.disk_percent ?? 0;
                            const meterColor = pct >= 90 ? 'var(--down)' : pct >= 80 ? 'var(--warn)' : 'var(--bar)';
                            return (
                              <div>
                                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: '8px' }}>
                                  <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px' }}>
                                    <span style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)' }}>Disk</span>
                                    {sm.metrics.disk_total_gb != null && (
                                      <span style={{ fontSize: '12px', color: 'var(--muted)' }}>
                                        {sm.metrics.disk_total_gb} GB total
                                      </span>
                                    )}
                                  </div>
                                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 600, color: 'var(--text)', fontVariantNumeric: 'tabular-nums' }}>
                                    {Math.round(pct)}%
                                  </span>
                                </div>
                                <div
                                  role="progressbar"
                                  aria-valuenow={Math.round(pct)}
                                  aria-valuemin={0}
                                  aria-valuemax={100}
                                  aria-label="Disk usage"
                                  style={{ height: '8px', background: 'var(--track)', borderRadius: '4px', overflow: 'hidden' }}
                                >
                                  <div style={{ width: `${Math.min(100, Math.max(0, pct))}%`, height: '100%', backgroundColor: meterColor, transition: 'width 0.2s ease' }} />
                                </div>
                              </div>
                            );
                          })()}
                        </div>

                        {/* Divider */}
                        <div style={{ height: '1px', background: 'var(--border)', margin: '16px 0' }} />

                        {/* Uptime */}
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' }}>
                          <div>
                            <div style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)' }}>Uptime</div>
                            <div style={{ fontSize: '12px', color: 'var(--muted)', marginTop: '4px' }}>Since last reboot</div>
                          </div>
                          <div style={{ fontFamily: 'var(--font-mono)', fontSize: '14px', fontWeight: 600, color: 'var(--text)', fontVariantNumeric: 'tabular-nums' }}>
                            {formatUptime(sm.metrics.uptime)}
                          </div>
                        </div>
                      </div>

                      {/* Volumes panel */}
                      {(() => {
                        const visibleDisks = visibleVolumes(sm.metrics.disks);
                        const hiddenCount = (sm.metrics.disks?.length || 0) - visibleDisks.length;
                        return (
                          <div
                            className="system-panel"
                            style={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: '12px', padding: '20px' }}
                          >
                            <h2
                              style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)', margin: '0 0 16px 0', cursor: hiddenCount > 0 ? 'help' : 'default' }}
                              title={hiddenCount > 0 ? `${hiddenCount} system volumes hidden` : undefined}
                            >
                              Volumes
                            </h2>

                            {visibleDisks.length === 0 ? (
                              <div style={{ color: 'var(--muted)', fontSize: '12px', padding: '16px 0', textAlign: 'center' }}>
                                No mounted volumes reported.
                              </div>
                            ) : (
                              <table className="volumes-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
                                <thead>
                                  <tr style={{ borderBottom: '1px solid var(--border)', textAlign: 'left', color: 'var(--muted)' }}>
                                    <th scope="col" style={{ padding: '8px 0', fontWeight: 500 }}>Mount</th>
                                    <th scope="col" style={{ padding: '8px 12px', fontWeight: 500, width: '152px' }}>Used</th>
                                    <th scope="col" style={{ padding: '8px 0', fontWeight: 500, textAlign: 'right', width: '72px' }}>Size</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {visibleDisks.map((dk: any, idx: number) => {
                                    const pct = dk.used_percent ?? dk.use_pct ?? 0;
                                    const meterColor = pct >= 90 ? 'var(--down)' : pct >= 80 ? 'var(--warn)' : 'var(--bar)';
                                    const isNfs = dk.filesystem?.includes(':') || dk.mount?.includes('nfs');
                                    return (
                                      <tr key={idx} style={{ borderBottom: idx < visibleDisks.length - 1 ? '1px solid var(--border)' : 'none' }}>
                                        <td style={{ padding: '8px 0', verticalAlign: 'middle' }}>
                                          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                                            <span style={{ fontWeight: 600, color: 'var(--text)' }} title={dk.mount}>
                                              {dk.mount}
                                            </span>
                                            {isNfs && (
                                              <span style={{ fontSize: '12px', background: 'var(--panel2)', border: '1px solid var(--border)', color: 'var(--muted)', padding: '0px 4px', borderRadius: '4px', fontWeight: 500 }}>
                                                NFS
                                              </span>
                                            )}
                                          </div>
                                          {dk.filesystem && (
                                            <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--muted)', marginTop: '4px', maxWidth: '160px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={dk.filesystem}>
                                              {dk.filesystem}
                                            </div>
                                          )}
                                        </td>
                                        <td style={{ padding: '8px 12px', verticalAlign: 'middle' }}>
                                          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                                            <div
                                              role="progressbar"
                                              aria-valuenow={Math.round(pct)}
                                              aria-valuemin={0}
                                              aria-valuemax={100}
                                              aria-label={`${dk.mount} used`}
                                              style={{ flex: 1, height: '8px', background: 'var(--track)', borderRadius: '4px', overflow: 'hidden' }}
                                            >
                                              <div style={{ width: `${Math.min(100, Math.max(0, pct))}%`, height: '100%', backgroundColor: meterColor, transition: 'width 0.2s ease' }} />
                                            </div>
                                            <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--text)', fontVariantNumeric: 'tabular-nums', width: '36px', textAlign: 'right' }}>
                                              {Math.round(pct)}%
                                            </span>
                                          </div>
                                        </td>
                                        <td style={{ padding: '8px 0', textAlign: 'right', verticalAlign: 'middle', fontFamily: 'var(--font-mono)', color: 'var(--text)', fontVariantNumeric: 'tabular-nums' }}>
                                          {dk.size_gb != null ? `${dk.size_gb} GB` : 'n/a'}
                                        </td>
                                      </tr>
                                    );
                                  })}
                                </tbody>
                              </table>
                            )}
                          </div>
                        );
                      })()}
                    </div>

                    {/* Slow connection latency phase diagnostics (SSH >= 1000ms) */}
                    {sm.type === 'ssh' && sm.response_time_ms >= 1000 && sm.metrics?.timing?.connect_ms != null && (
                      <details style={{ marginTop: '16px', background: 'var(--panel)', border: '1px solid var(--warn)', borderRadius: '12px', padding: '12px 16px' }}>
                        <summary style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', cursor: 'pointer', userSelect: 'none' }}>
                          <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--warn)', display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                            <Pulse size={16} aria-hidden="true" />
                            Latency Phase Diagnostics (Slow Check)
                          </span>
                          <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--warn)', fontFamily: 'var(--font-mono)' }}>
                            Bottleneck: {sm.metrics.timing.bottleneck}
                          </span>
                        </summary>
                        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 200px), 1fr))', gap: '12px', marginTop: '12px' }}>
                          <div style={{ background: 'var(--panel2)', border: '1px solid var(--border)', borderRadius: '8px', padding: '8px 12px' }}>
                            <div style={{ fontSize: '12px', color: 'var(--muted)', marginBottom: '4px' }}>Phase 1: TCP Handshake &amp; Auth</div>
                            <div style={{ fontSize: '16px', fontWeight: 600, fontFamily: 'var(--font-mono)', color: sm.metrics.timing.connect_ms >= 500 ? 'var(--warn)' : 'var(--text)' }}>
                              {sm.metrics.timing.connect_ms} ms
                            </div>
                          </div>
                          <div style={{ background: 'var(--panel2)', border: '1px solid var(--border)', borderRadius: '8px', padding: '8px 12px' }}>
                            <div style={{ fontSize: '12px', color: 'var(--muted)', marginBottom: '4px' }}>Phase 2: Remote Shell Execution</div>
                            <div style={{ fontSize: '16px', fontWeight: 600, fontFamily: 'var(--font-mono)', color: sm.metrics.timing.exec_ms >= 500 ? 'var(--warn)' : 'var(--text)' }}>
                              {sm.metrics.timing.exec_ms} ms
                            </div>
                          </div>
                        </div>
                      </details>
                    )}

                    {/* Resource History chart with segmented toggle and legend */}
                    {['snmp', 'ssh', 'push'].includes(sm.type?.toLowerCase()) && (
                      <div className="resource-history-panel" style={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: '12px', padding: '20px' }}>
                        <div style={{ marginBottom: '16px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: '20px', flexWrap: 'wrap' }}>
                            <h2 style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)', margin: 0 }}>Resource history</h2>
                            <div style={{ display: 'flex', alignItems: 'center', gap: '16px', fontSize: '12px', color: 'var(--muted)' }}>
                              <div style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                                <span style={{ width: '12px', height: '2px', background: 'var(--c1)', borderRadius: '1px' }} aria-hidden="true" />
                                <span>CPU</span>
                              </div>
                              <div style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                                <span style={{ width: '12px', height: '2px', background: 'var(--c2)', borderRadius: '1px' }} aria-hidden="true" />
                                <span>Memory</span>
                              </div>
                              <div style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                                <span style={{ width: '12px', height: '2px', background: 'var(--c3)', borderRadius: '1px' }} aria-hidden="true" />
                                <span>Disk</span>
                              </div>
                            </div>
                          </div>

                          <div className="segmented-toggle" role="group" aria-label="Timeframe">
                            {[
                              { label: '24 hours', value: 24 },
                              { label: '7 days', value: 168 },
                              { label: '30 days', value: 720 },
                            ].map(t => (
                              <button
                                key={t.value}
                                type="button"
                                className={`segmented-btn ${resourceHours === t.value ? 'active' : ''}`}
                                aria-pressed={resourceHours === t.value}
                                onClick={() => handleResourceHoursChange(t.value)}
                              >
                                {t.label}
                              </button>
                            ))}
                          </div>
                        </div>

                        {metricsHistory.length > 0 ? (
                          <React.Suspense fallback={<ChartSkeleton />}>
                            <ResourceHistoryChart metricsHistory={metricsHistory} resourceHours={resourceHours} />
                          </React.Suspense>
                        ) : (
                          <div style={{ color: 'var(--muted)', fontSize: '12px', padding: '24px 0', textAlign: 'center' }}>
                            No metric history data available for this timeframe ({resourceHours === 24 ? '24 hours' : resourceHours === 168 ? '7 days' : '30 days'}).
                          </div>
                        )}
                      </div>
                    )}
                  </>
                )}

                {/* Database Engine Diagnostics & Overview */}
                {isDatabaseType && (
                  <div className="detail-section">
                    <div className="db-diagnostics-section">
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                          <Database size={16} style={{ color: 'var(--accent-text)' }} />
                          <h2 style={{ fontSize: '14px', fontWeight: '700', color: 'var(--text-primary)', letterSpacing: '0.3px', margin: 0 }}>
                            Engine Diagnostics
                          </h2>
                          <span style={{ fontSize: '12px', color: 'var(--text-muted)', background: 'var(--accent-dim)', padding: '4px 8px', borderRadius: '12px', fontWeight: '500' }}>
                            {dbEngineStatus?.type?.toUpperCase() || 'LIVE'}
                          </span>
                        </div>
                        <button
                          className="secondary"
                          style={{ fontSize: '12px', padding: '4px 12px', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: '4px', borderRadius: '8px', transition: 'all 0.2s ease' }}
                          onClick={() => fetchDbEngineStatus(sm.id)}
                          disabled={dbEngineLoading}
                        >
                          <ArrowsClockwise size={12} style={{ animation: dbEngineLoading ? 'spin 1s linear infinite' : 'none' }} />
                          {dbEngineLoading ? 'Querying…' : 'Refresh'}
                        </button>
                      </div>

                      {dbEngineStatus ? (
                        <div>
                          {/* Stat cards row */}
                          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: '12px', marginBottom: '16px' }}>
                            <div style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '12px', padding: '12px', textAlign: 'center' }}>
                              <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>Total Size</div>
                              <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>
                                {dbEngineStatus.info?.storage_size_mb ? (dbEngineStatus.info.storage_size_mb > 1024 ? `${(dbEngineStatus.info.storage_size_mb / 1024).toFixed(1)} GB` : `${dbEngineStatus.info.storage_size_mb} MB`) : 'n/a'}
                              </div>
                              <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>{dbEngineStatus.info?.database_count || 'n/a'} databases</div>
                            </div>
                            <div style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '12px', padding: '12px', textAlign: 'center' }}>
                              <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>Connections</div>
                              <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>
                                {dbEngineStatus.info?.active_connections ?? 'n/a'}
                                <span style={{ fontSize: '12px', fontWeight: '400', color: 'var(--text-muted)' }}> / {dbEngineStatus.info?.max_connections ?? 'n/a'}</span>
                              </div>
                              <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>active / max</div>
                            </div>
                            <div style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '12px', padding: '12px', textAlign: 'center' }}>
                              <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>Shared Buffers</div>
                              <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>
                                {dbEngineStatus.info?.shared_buffers || 'n/a'}
                              </div>
                              <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>cache: {dbEngineStatus.info?.effective_cache_size || 'n/a'}</div>
                            </div>
                            <div style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '12px', padding: '12px', textAlign: 'center' }}>
                              <div style={{ fontSize: '12px', color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>Uptime</div>
                              <div style={{ fontSize: '20px', fontWeight: '700', color: 'var(--text-primary)', fontFamily: 'var(--font-mono)' }}>
                                {dbEngineStatus.info?.uptime_seconds ? `${Math.floor(dbEngineStatus.info.uptime_seconds / 86400)}d` : 'n/a'}
                              </div>
                              <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                                {dbEngineStatus.info?.uptime_seconds ? `${Math.floor((dbEngineStatus.info.uptime_seconds % 86400) / 3600)}h ${Math.floor((dbEngineStatus.info.uptime_seconds % 3600) / 60)}m` : 'since boot'}
                              </div>
                            </div>
                          </div>

                          {/* Version banner */}
                          <div style={{ background: 'var(--surface-raised)', border: '1px solid var(--border)', borderRadius: '8px', padding: '8px 16px', marginBottom: '16px', display: 'flex', alignItems: 'center', gap: '8px', fontSize: '12px' }}>
                            <HardDrives size={16} style={{ color: 'var(--accent-text)', flexShrink: 0 }} />
                            <span style={{ color: 'var(--text-muted)' }}>Engine:</span>
                            <span style={{ color: 'var(--text-primary)', fontWeight: '500', fontFamily: 'var(--font-mono)', fontSize: '12px' }}>
                              {dbEngineStatus.info?.version || 'Unknown'}
                            </span>
                          </div>

                          {/* Tab selector */}
                          <div role="tablist" aria-label="Engine diagnostics tabs" style={{ display: 'flex', gap: '4px', marginBottom: '12px', background: 'var(--bg-secondary)', borderRadius: '8px', padding: '4px', border: '1px solid var(--border)' }}>
                            {[
                              { key: 'slow_queries', label: 'Active & Slow Queries', count: dbEngineStatus.slow_queries?.length },
                              { key: 'tables', label: sm.type.toLowerCase() === 'db' ? 'Databases' : 'Collections', count: dbEngineStatus.tables?.length },
                              { key: 'tablespaces', label: 'Tablespaces', count: dbEngineStatus.tablespaces?.length },
                            ].map(tab => (
                              <button
                                key={tab.key}
                                id={`tab-${tab.key}`}
                                role="tab"
                                aria-selected={dbActiveTab === tab.key}
                                aria-controls={`tabpanel-${tab.key}`}
                                type="button"
                                style={{
                                  flex: 1, padding: '8px 12px', fontSize: '12px', fontWeight: '600', cursor: 'pointer',
                                  background: dbActiveTab === tab.key ? 'var(--bg-elevated)' : 'transparent',
                                  color: dbActiveTab === tab.key ? 'var(--accent-text)' : 'var(--text-secondary)',
                                  border: dbActiveTab === tab.key ? '1px solid var(--border)' : '1px solid transparent',
                                  borderRadius: '8px',
                                  transition: 'all 0.2s ease',
                                }}
                                onClick={() => setDbActiveTab(tab.key as "slow_queries" | "tables" | "tablespaces")}
                              >
                                {tab.label} {tab.count != null && <span style={{ opacity: 0.7, fontWeight: '400' }}>({tab.count})</span>}
                              </button>
                            ))}
                          </div>

                          {/* Tab Content: Active / Slow & Idle Queries */}
                          {dbActiveTab === 'slow_queries' && (
                            <div role="tabpanel" id="tabpanel-slow_queries" aria-labelledby="tab-slow_queries" style={{ maxHeight: '280px', overflow: 'auto', borderRadius: '8px', border: '1px solid var(--border)' }}>
                              {dbEngineStatus.slow_queries?.length === 0 ? (
                                <div style={{ padding: '24px', textAlign: 'center', fontSize: '12px', color: 'var(--text-muted)' }}>
                                  <Pulse size={20} style={{ opacity: 0.3, marginBottom: '8px' }} />
                                  <div>No slow queries or idle connection leaks found</div>
                                  <div style={{ fontSize: '12px', marginTop: '4px', opacity: 0.6 }}>All active queries completing within normal response time</div>
                                </div>
                              ) : (
                                <table style={{ width: '100%', minWidth: '940px', borderCollapse: 'collapse', fontSize: '12px', textAlign: 'left' }}>
                                  <caption className="sr-only">Active database connections and slow queries</caption>
                                  <thead>
                                    <tr style={{ background: 'var(--bg-elevated)', borderBottom: '1px solid var(--border)', position: 'sticky', top: 0, zIndex: 1 }}>
                                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>PID</th>
                                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>User</th>
                                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Client IP</th>
                                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>App Name</th>
                                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Database</th>
                                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>State</th>
                                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Duration</th>
                                      <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Query Statement</th>
                                    </tr>
                                  </thead>
                                  <tbody>
                                    {dbEngineStatus.slow_queries.map((sq: any, i: number) => {
                                      const durSec = sq.duration_sec || 0;
                                      const isLong = durSec > 300;
                                      const durStr = durSec >= 3600 ? `${Math.floor(durSec / 3600)}h ${Math.floor((durSec % 3600) / 60)}m` : durSec >= 60 ? `${Math.floor(durSec / 60)}m ${Math.floor(durSec % 60)}s` : `${durSec.toFixed(1)}s`;
                                      return (
                                        <tr key={i} style={{ borderBottom: '1px solid var(--border)', transition: 'background 0.15s', background: isLong ? 'var(--surface-raised)' : 'transparent', borderLeft: isLong ? '3px solid var(--color-down)' : '3px solid transparent' }}>
                                          <td style={{ padding: '8px 12px', fontFamily: 'var(--font-mono)', fontSize: '12px' }}>{sq.pid}</td>
                                          <td style={{ padding: '8px 12px', fontWeight: '500' }}>{sq.usename}</td>
                                          <td style={{ padding: '8px 12px', fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--accent-text)' }}>{sq.client_addr || 'local'}</td>
                                          <td style={{ padding: '8px 12px', fontSize: '12px', color: 'var(--text-secondary)' }}>{sq.application_name || 'n/a'}</td>
                                          <td style={{ padding: '8px 12px', fontSize: '12px', color: 'var(--text-secondary)' }}>{sq.datname || 'n/a'}</td>
                                          <td style={{ padding: '8px 12px' }}>
                                            {/* Neutral surface tint with semantic color text and indicator dot (WCAG AA >= 4.5:1, fixes P0.2) */}
                                            <span style={{
                                              fontSize: '12px',
                                              padding: '4px 8px',
                                              borderRadius: '4px',
                                              fontWeight: '600',
                                              background: 'var(--surface-raised)',
                                              border: '1px solid var(--border)',
                                              color: sq.state === 'active' ? 'var(--color-up)' : 'var(--color-warning)',
                                              display: 'inline-flex',
                                              alignItems: 'center',
                                              gap: '4px'
                                            }}>
                                              <span style={{
                                                width: '8px',
                                                height: '8px',
                                                borderRadius: '50%',
                                                background: sq.state === 'active' ? 'var(--color-up)' : 'var(--color-warning)',
                                                flexShrink: 0
                                              }} />
                                              {sq.state}
                                            </span>
                                          </td>
                                          <td style={{ padding: '8px 12px', fontWeight: '600', fontFamily: 'var(--font-mono)', fontSize: '12px', color: isLong ? 'var(--color-down)' : durSec > 30 ? 'var(--color-warning)' : 'var(--color-up)' }}>
                                            {durStr}
                                          </td>
                                          <td style={{ padding: '8px 12px', minWidth: '320px' }}>
                                            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                                              <div
                                                tabIndex={0}
                                                style={{
                                                  fontFamily: 'var(--font-mono)',
                                                  fontSize: '12px',
                                                  color: 'var(--text-primary)',
                                                  whiteSpace: 'nowrap',
                                                  overflowX: 'auto',
                                                  maxWidth: '460px',
                                                  display: 'block',
                                                  background: 'var(--bg-secondary)',
                                                  padding: '4px 8px',
                                                  borderRadius: '4px',
                                                  border: '1px solid var(--border)'
                                                }}
                                                title={sq.query}
                                              >
                                                <code>{sq.query}</code>
                                              </div>
                                              <button
                                                type="button"
                                                title="Copy SQL Query"
                                                onClick={async (e) => {
                                                  e.stopPropagation();
                                                  const btn = e.currentTarget;
                                                  const ok = await copyToClipboard(sq.query);
                                                  btn.innerText = ok ? 'Copied!' : 'Failed';
                                                  setTimeout(() => { btn.innerText = 'Copy'; }, 1500);
                                                }}
                                                style={{
                                                  fontSize: '12px',
                                                  padding: '4px 8px',
                                                  background: 'var(--bg-elevated)',
                                                  border: '1px solid var(--border)',
                                                  borderRadius: '4px',
                                                  color: 'var(--accent-text)',
                                                  cursor: 'pointer',
                                                  whiteSpace: 'nowrap',
                                                  flexShrink: 0
                                                }}
                                              >
                                                Copy
                                              </button>
                                            </div>
                                          </td>
                                        </tr>
                                      );
                                    })}
                                  </tbody>
                                </table>
                              )}
                            </div>
                          )}

                          {/* Tab Content: Databases */}
                          {dbActiveTab === 'tables' && (
                            <div role="tabpanel" id="tabpanel-tables" aria-labelledby="tab-tables" style={{ maxHeight: '340px', overflowY: 'auto', borderRadius: '8px', border: '1px solid var(--border)' }}>
                              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px', textAlign: 'left' }}>
                                <caption className="sr-only">Database and collection sizes</caption>
                                <thead>
                                  <tr style={{ background: 'var(--bg-elevated)', borderBottom: '1px solid var(--border)', position: 'sticky', top: 0, zIndex: 1 }}>
                                    <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>#</th>
                                    <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>{sm.type.toLowerCase() === 'db' ? 'Database Name' : 'Collection'}</th>
                                    <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px', textAlign: 'right' }}>Size</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {dbEngineStatus.tables?.map((tbl: any, i: number) => {
                                    return (
                                      <tr key={i} style={{ borderBottom: '1px solid var(--border)', background: 'transparent', transition: 'background 0.15s' }}>
                                        <td style={{ padding: '8px 12px', fontSize: '12px', color: 'var(--text-muted)', fontFamily: 'var(--font-mono)' }}>{i + 1}</td>
                                        <td style={{ padding: '8px 12px', fontWeight: '400', color: 'var(--text-primary)' }}>
                                          <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                                            <Database size={12} style={{ color: 'var(--text-muted)', opacity: 0.4, flexShrink: 0 }} />
                                            {tbl.table_name}
                                          </span>
                                        </td>
                                        <td style={{ padding: '8px 12px', textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: '500' }}>{tbl.total_size}</td>
                                      </tr>
                                    );
                                  })}
                                </tbody>
                              </table>
                            </div>
                          )}

                          {/* Tab Content: Tablespaces */}
                          {dbActiveTab === 'tablespaces' && (
                            <div role="tabpanel" id="tabpanel-tablespaces" aria-labelledby="tab-tablespaces" style={{ maxHeight: '340px', overflowY: 'auto', borderRadius: '8px', border: '1px solid var(--border)' }}>
                              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px', textAlign: 'left' }}>
                                <caption className="sr-only">Storage tablespace allocations</caption>
                                <thead>
                                  <tr style={{ background: 'var(--bg-elevated)', borderBottom: '1px solid var(--border)', position: 'sticky', top: 0, zIndex: 1 }}>
                                    <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>#</th>
                                    <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Tablespace Name</th>
                                    <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Location / Path</th>
                                    <th scope="col" style={{ padding: '8px 12px', color: 'var(--text-muted)', fontWeight: '600', fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.5px', textAlign: 'right' }}>Total Size</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {dbEngineStatus.tablespaces && dbEngineStatus.tablespaces.length > 0 ? (
                                    dbEngineStatus.tablespaces.map((ts: any, i: number) => (
                                      <tr key={i} style={{ borderBottom: '1px solid var(--border)', background: 'transparent' }}>
                                        <td style={{ padding: '8px 12px', fontSize: '12px', color: 'var(--text-muted)', fontFamily: 'var(--font-mono)' }}>{i + 1}</td>
                                        <td style={{ padding: '8px 12px', fontWeight: '600', color: 'var(--text-primary)' }}>
                                          <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                                            <HardDrive size={12} style={{ color: 'var(--accent-text)', flexShrink: 0 }} />
                                            {ts.tablespace_name}
                                          </span>
                                        </td>
                                        <td style={{ padding: '8px 12px', fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--text-secondary)' }}>{ts.location}</td>
                                        <td style={{ padding: '8px 12px', textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: '600', color: 'var(--accent-text)' }}>{ts.size}</td>
                                      </tr>
                                    ))
                                  ) : (
                                    <tr>
                                      <td colSpan={4} style={{ padding: '20px', textAlign: 'center', color: 'var(--text-muted)' }}>
                                        No separate tablespaces configured (using default database storage).
                                      </td>
                                    </tr>
                                  )}
                                </tbody>
                              </table>
                            </div>
                          )}
                        </div>
                      ) : (
                        <div style={{ padding: '32px 0', textAlign: 'center', color: 'var(--text-muted)', fontSize: '12px' }}>
                          <Database size={24} style={{ opacity: 0.15, marginBottom: '12px' }} />
                          <div>{dbEngineLoading ? 'Querying database engine…' : 'Click Refresh to load live engine diagnostics'}</div>
                        </div>
                      )}
                    </div>

                    {/* Engine metrics, charted under their real names.
                        The checkers also squeeze these into cpu/mem/disk_percent
                        for the legacy resource chart; this reads details_json
                        directly so nothing is renamed or rescaled. */}
                    <div className="chart-section" style={{ marginTop: '16px' }}>
                      <div className="section-title" style={{ marginBottom: '8px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
                        <h2 style={{ fontSize: 'inherit', margin: 0, fontWeight: 'inherit' }}>
                          {sm.type?.toLowerCase() === 'db' ? 'PostgreSQL Metrics'
                            : sm.type?.toLowerCase() === 'mongodb' ? 'MongoDB Metrics'
                              : 'Redis Metrics'}
                          {' '}({resourceHours === 24 ? '24h' : resourceHours === 168 ? '7d' : '30d'})
                        </h2>
                        <div style={{ display: 'flex', gap: '4px', alignItems: 'center' }} role="group" aria-label="Metric timeframe">
                          {[
                            { label: '24 hrs', value: 24 },
                            { label: '7 days', value: 168 },
                            { label: '30 days', value: 720 },
                          ].map(t => (
                            <button
                              key={t.value}
                              type="button"
                              className="secondary"
                              aria-pressed={resourceHours === t.value}
                              style={{
                                fontSize: '12px', padding: '4px 8px', borderRadius: 'var(--radius-sm)',
                                background: resourceHours === t.value ? 'var(--accent-dim)' : 'transparent',
                                color: resourceHours === t.value ? 'var(--accent-text)' : 'var(--text-muted)',
                                border: resourceHours === t.value ? '1px solid var(--accent)' : '1px solid transparent',
                                cursor: 'pointer',
                                fontWeight: resourceHours === t.value ? 600 : 400,
                              }}
                              onClick={() => handleResourceHoursChange(t.value)}
                            >
                              {t.label}
                            </button>
                          ))}
                        </div>
                      </div>
                      <React.Suspense fallback={<ChartSkeleton />}>
                        <DatabaseMetricsChart
                          engine={sm.type?.toLowerCase() as 'db' | 'mongodb' | 'redis'}
                          metrics={metricsHistory}
                          rangeHours={resourceHours}
                        />
                      </React.Suspense>
                    </div>

                    {/* Latency History Chart for Database Monitors */}
                    {heartbeats.length > 0 && (
                      <div className="chart-section" style={{ marginTop: '16px' }}>
                        <div className="section-title" style={{ marginBottom: '8px' }}>
                          <h2 style={{ fontSize: 'inherit', margin: 0, fontWeight: 'inherit' }}>Database Query Latency (24h)</h2>
                        </div>
                        <React.Suspense fallback={<ChartSkeleton />}>
                          <LatencyChart heartbeats={heartbeats} variant="database" />
                        </React.Suspense>
                      </div>
                    )}
                  </div>
                )}

                {/* Standard Response Latency for HTTP, TCP, Ping, DNS */}
                {!isHostMetricType && !isDatabaseType && (
                  <div className="detail-section">
                    <div className="section-title">
                      <h2 style={{ fontSize: 'inherit', margin: 0, fontWeight: 'inherit' }}>Response Latency</h2>
                    </div>
                    {heartbeats.length > 0 ? (
                      <div className="chart-section">
                        <React.Suspense fallback={<ChartSkeleton />}>
                          <LatencyChart heartbeats={heartbeats} variant="standard" />
                        </React.Suspense>
                      </div>
                    ) : (
                      <div style={{ color: 'var(--text-muted)', fontSize: '12px', textAlign: 'center', padding: '20px' }}>No chart data.</div>
                    )}

                    {/* Only with measured phases: without them the profiler shows estimates */}
                    {sm.type?.toLowerCase() === 'http' && sm.metrics?.timing?.dns_ms != null && (
                      <HttpLatencyProfiler monitor={sm} />
                    )}
                  </div>
                )}

                {/* Error */}
                {sm.error && (
                  <div className="detail-section">
                    <div className="error-alert">
                      <div className="error-alert-title">Active Error</div>
                      <div className="error-alert-msg">{sm.error}</div>
                    </div>
                  </div>
                )}

                {/* Push docs */}
                {sm.type?.toLowerCase() === 'push' && (
                  <div className="detail-section">
                    <div className="push-info-card">
                      <div className="push-info-title">Push Monitor Setup</div>
                      <p className="push-info-desc">Configure your scripts or cron jobs to push status updates to SNOOMP periodically.</p>
                      <div className="code-block">
                        {`# Heartbeat ping:
curl "${API_URL}/api/dashboard/push/${sm.id}"

# Push metrics:
curl -X POST -H "Content-Type: application/json" \\
  -d '{"cpu_percent":12.5,"mem_percent":45.0,"disk_percent":30.0,"uptime":"5 days"}' \\
  "${API_URL}/api/dashboard/push/${sm.id}"`}
                      </div>
                    </div>
                  </div>
                )}
                </div>
              </div>
            ) : (
              <div className="anim-fade-in" style={{ padding: '24px' }}>
                {/* Executive Header */}
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '24px', borderBottom: '1px solid var(--border)', paddingBottom: '16px' }}>
                  <div>
                    <h1 style={{ fontSize: '28px', fontWeight: 700, fontFamily: 'var(--font-header)', letterSpacing: '-0.02em', margin: 0 }}>
                      Cockpit
                    </h1>
                    <p style={{ fontSize: '14px', color: 'var(--text-muted)', marginTop: '4px' }}>
                      Real-time fleet operations and incident triage. Select an endpoint to inspect detailed telemetry.
                    </p>
                  </div>
                  <button
                    className="secondary"
                    disabled={downloadingPdf === 'fleet'}
                    onClick={() => getPdf('/api/reports/fleet.pdf', 'fleet')}
                    style={{ display: 'flex', alignItems: 'center', gap: '8px' }}
                  >
                    <FileText size={16} /> {downloadingPdf === 'fleet' ? 'Building PDF…' : 'Download PDF'}
                  </button>
                </div>

                {/* Status Alert Banner */}
                {(() => {
                  const hasDown = downCount > 0;
                  const hasWarn = !hasDown && (warnCount > 0 || homeStats.slowCount > 0);
                  const bannerBg = hasDown ? 'rgba(var(--down-rgb), 0.1)' : (hasWarn ? 'var(--color-warning-glow)' : 'rgba(var(--up-rgb), 0.1)');
                  const bannerBorder = hasDown ? '1px solid rgba(var(--down-rgb), 0.25)' : (hasWarn ? '1px solid var(--color-warning)' : '1px solid rgba(var(--up-rgb), 0.25)');
                  const dotColor = hasDown ? 'var(--color-down)' : (hasWarn ? 'var(--color-warning)' : 'var(--color-up)');
                  const dotGlow = hasDown ? '0 0 8px var(--color-down)' : (hasWarn ? '0 0 8px var(--color-warning)' : '0 0 8px var(--color-up-glow)');
                  const title = hasDown
                    ? `${downCount} Active Incident(s) Detected`
                    : (hasWarn ? `${warnCount || homeStats.slowCount} Latency / Performance Warning(s) Detected` : 'All Systems Operational');
                  const desc = hasDown
                    ? 'Some infrastructure components are experiencing connectivity issues or degraded performance.'
                    : (hasWarn
                      ? 'One or more monitors exceeded latency threshold (>= 1000ms) or resource limits.'
                      : 'All monitored endpoints and resources are responding normally.');

                  return (
                    <div style={{
                      background: bannerBg,
                      border: bannerBorder,
                      borderRadius: 'var(--radius-md)',
                      padding: '16px 20px',
                      display: 'flex',
                      alignItems: 'center',
                      gap: '12px',
                      marginBottom: '20px'
                    }}>
                      <div style={{
                        width: '12px', height: '12px', borderRadius: '50%',
                        background: dotColor,
                        boxShadow: dotGlow,
                        animation: 'ripple 2s infinite'
                      }} />
                      <div>
                        <h2 style={{ margin: 0, fontWeight: 700, fontSize: '14px', color: 'var(--text-primary)' }}>
                          {title}
                        </h2>
                        <p style={{ margin: '4px 0 0', fontSize: '12px', color: 'var(--text-secondary)' }}>
                          {desc}
                        </p>
                      </div>
                    </div>
                  );
                })()}

                {/* KPI cards grid */}
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 200px), 1fr))', gap: '16px', marginBottom: '24px' }}>
                  <div className="metric-card" style={{ padding: '20px', alignItems: 'flex-start', textAlign: 'left' }}>
                    <span className="metric-label" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <div style={{ width: 8, height: 8, borderRadius: '50%', background: 'var(--color-up)' }} />
                      Uptime, last 24 hours
                    </span>
                    <div style={{ fontSize: '28px', fontWeight: 600, color: 'var(--text-primary)', marginTop: '8px', fontFamily: 'var(--font-mono)', fontVariantNumeric: 'tabular-nums', letterSpacing: '-0.5px' }}>
                      {homeStats.avgUptime.toFixed(2)}%
                    </div>
                  </div>

                  <div className="metric-card" style={{ padding: '20px', alignItems: 'flex-start', textAlign: 'left' }}>
                    <span className="metric-label" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <div style={{ width: 8, height: 8, borderRadius: '50%', background: 'var(--text-muted)' }} />
                      Monitored hosts
                    </span>
                    <div style={{ fontSize: '28px', fontWeight: 600, color: 'var(--text-primary)', marginTop: '8px', fontFamily: 'var(--font-mono)', letterSpacing: '-0.5px' }}>
                      {filteredMonitors.length}
                    </div>
                    <span className="radial-sub" style={{ textAlign: 'left' }}>{homeStats.enabled} enabled / {homeStats.paused} paused</span>
                  </div>

                  <div className="metric-card" style={{ padding: '20px', alignItems: 'flex-start', textAlign: 'left' }}>
                    <span className="metric-label" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <div style={{
                        width: 8, height: 8, borderRadius: '50%',
                        background: downCount > 0 ? 'var(--color-down)' : ((warnCount > 0 || homeStats.slowCount > 0) ? 'var(--color-warning)' : 'var(--text-muted)')
                      }} />
                      Open alerts
                    </span>
                    <div style={{
                      fontSize: '28px', fontWeight: 600,
                      color: downCount > 0 ? 'var(--color-down)' : ((warnCount > 0 || homeStats.slowCount > 0) ? 'var(--color-warning)' : 'var(--text-primary)'),
                      marginTop: '8px', fontFamily: 'var(--font-mono)', letterSpacing: '-0.5px'
                    }}>
                      {downCount > 0 ? downCount : (warnCount || homeStats.slowCount)}
                    </div>
                    <span className="radial-sub" style={{ textAlign: 'left' }}>
                      {downCount > 0
                        ? 'Monitors unreachable or returning errors'
                        : ((warnCount > 0 || homeStats.slowCount > 0) ? 'Monitors exceeding latency or threshold limits' : 'No service disruptions')}
                    </span>
                  </div>

                  <div className="metric-card" style={{ padding: '20px', alignItems: 'flex-start', textAlign: 'left' }}>
                    <span className="metric-label" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <div style={{ width: 8, height: 8, borderRadius: '50%', background: 'var(--color-warning)' }} />
                      Average response
                    </span>
                    <div style={{ fontSize: '28px', fontWeight: 600, color: 'var(--text-primary)', marginTop: '8px', fontFamily: 'var(--font-mono)', fontVariantNumeric: 'tabular-nums', letterSpacing: '-0.5px' }}>
                      {numberFmt.format(homeStats.avgLatency)} ms
                    </div>
                  </div>
                </div>

                {/* Outages & Hosts Overview Grid */}
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 360px), 1fr))', gap: '20px', marginBottom: '24px' }}>
                  {/* Active Incidents / Outages */}
                  <div style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderRadius: 'var(--radius-lg)', padding: '20px' }}>
                    <h3 style={{ margin: '0 0 12px', fontSize: '20px', fontWeight: 600, letterSpacing: '-0.01em' }}>Outages and alerts</h3>
                    {homeStats.outages.length === 0 ? (
                      <div style={{ padding: '24px', textAlign: 'center', color: 'var(--text-muted)', fontSize: '14px' }}>
                        No active outages or alerts detected.
                      </div>
                    ) : (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                        {homeStats.outages.map(m => {
                          const isWarn = m.status === 'warning' || (m.status !== 'down' && m.status !== 'critical' && m.response_time_ms >= 1000);
                          const errText = m.error || (m.response_time_ms >= 1000 ? `High Latency (${numberFmt.format(m.response_time_ms)} ms)` : 'Threshold Exceeded');
                          const timing = m.metrics?.timing;
                          return (
                            <button
                              key={m.id}
                              type="button"
                              className={`outage-row ${isWarn ? 'warning' : ''}`}
                              onClick={() => { setSelectedMonitor(m); setView('dashboard'); }}
                              aria-label={`Open ${m.name}, status ${m.status || 'alert'}`}
                              title={errText}
                            >
                              <span className="outage-row-main">
                                <span className="outage-row-name">{m.name}</span>
                                <span className="outage-row-host">
                                  {m.host} ({m.type.toUpperCase()})
                                  {timing && (
                                    <span style={{ marginLeft: '8px', color: 'var(--color-warning)', fontWeight: 500 }}>
                                      · Connect: {timing.connect_ms}ms, Exec: {timing.exec_ms}ms ({timing.bottleneck})
                                    </span>
                                  )}
                                </span>
                              </span>
                              <span className="outage-row-err">{errText}</span>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>

                  {/* Quick Monitors Table */}
                  <div style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderRadius: 'var(--radius-lg)', padding: '20px' }}>
                    <h3 style={{ margin: '0 0 12px', fontSize: '20px', fontWeight: 600, letterSpacing: '-0.01em' }}>Infrastructure overview</h3>
                    <div style={{ maxHeight: '200px', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '8px' }}>
                      {filteredMonitors.map(m => (
                        <button
                          key={m.id}
                          type="button"
                          className="infra-row"
                          onClick={() => { setSelectedMonitor(m); setView('dashboard'); }}
                          aria-label={`Open ${m.name}, status ${m.status || 'unknown'}`}
                        >
                          <span className="infra-row-main">
                            <span className={`status-dot ${m.status || 'off'}`} style={{ width: '8px', height: '8px' }} />
                            <span className="infra-row-name">{m.name}</span>
                          </span>
                          <span className="infra-row-stats">
                            <span
                              className="infra-row-ms"
                              style={m.response_time_ms >= 1000 ? { color: 'var(--color-warning)', fontWeight: 600 } : undefined}
                            >
                              {m.response_time_ms > 0 ? `${numberFmt.format(m.response_time_ms)} ms` : 'n/a'}
                            </span>
                            <span
                              className="infra-row-uptime"
                              style={{ color: m.status === 'up' ? 'var(--color-up)' : 'var(--color-down)' }}
                            >
                              {m.uptime_24h ? `${m.uptime_24h.toFixed(1)}%` : 'n/a'}
                            </span>
                          </span>
                        </button>
                      ))}
                    </div>
                  </div>
                </div>

                {/* Recent Incidents list */}
                {incidents.length > 0 && (
                  <div style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderRadius: 'var(--radius-lg)', padding: '20px' }}>
                    <div className="section-title" style={{ marginBottom: '12px' }}>Recent incidents</div>
                    <div className="incidents-list" style={{ maxHeight: '200px', overflowY: 'auto' }}>
                      {incidents.map((inc: any) => (
                        <div key={inc.id} className="incident-row" style={{ padding: '8px 4px' }}>
                          <div>
                            <span className="incident-name" style={{ color: inc.to_status === 'up' ? 'var(--color-up)' : 'var(--color-down)' }}>{inc.target_name}</span>
                            <span className="incident-transition"> {inc.from_status.toUpperCase()} → {inc.to_status.toUpperCase()}</span>
                          </div>
                          <span className="incident-time">{new Date(inc.started_at).toLocaleString()}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </main>
        </div>
      )}

      {/* ─── MODALS (LAZY LOADED) ─── */}
      <React.Suspense fallback={null}>
        <UserPreferencesModal
          isOpen={showPreferencesModal}
          onClose={() => setShowPreferencesModal(false)}
          apiUrl={API_URL}
          token={token}
          onTokenChange={(next) => { localStorage.setItem('snoomp_token', next); setToken(next); }}
          role={role}
          monitors={monitors}
          allTags={allTags}
          onRenameTag={handleRenameTag}
          onDeleteTag={handleDeleteTag}
          onAddTag={handleAddTag}
          accent={accentColor}
          onAccentChange={changeAccent}
          isLight={theme === 'light'}
          onSaved={(saved) => {
            setInstanceSettings(saved);
            applyAppearance(saved.appearance);
          }}
        />

        <BatchEditModal
          isOpen={isBatchEditModalOpen}
          onClose={() => setIsBatchEditModalOpen(false)}
          selectedCount={selectedMonitorIds.length}
          selectedMonitors={monitors.filter(m => selectedMonitorIds.includes(m.id))}
          existingTags={allTags}
          onApplyBatch={handleApplyBatchEdit}
        />

        <MonitorModal
          isOpen={isModalOpen}
          onClose={() => { setIsModalOpen(false); setEditingMonitor(null); }}
          onSave={handleSaveMonitor}
          editingMonitor={editingMonitor}
          globalThresholds={instanceSettings.thresholds}
          token={token}
          existingTags={allTags}
          onToast={showToast}
        />

        <UpdateModal
          isOpen={showUpdateModal}
          onClose={() => setShowUpdateModal(false)}
          apiUrl={API_URL}
          token={token}
          currentAppVersion={appVersion}
          onUpdateDetected={(info) => {
            setHasUpdate(info.has_update);
            if (info.latest_version) setLatestVersion(info.latest_version);
          }}
        />
      </React.Suspense>

      {/* ─── STATUS PAGE CREATE/EDIT MODAL ─── */}
      {showSpModal && (
        <Dialog isOpen={showSpModal} onClose={() => setShowSpModal(false)} aria-labelledby="sp-modal-title" className="modal-content" style={{ width: '540px', padding: '24px', borderRadius: '24px', background: 'var(--bg-secondary)', border: '1px solid var(--border)', boxShadow: 'var(--shadow-lg)' }}>
          <div className="modal-header" style={{ marginBottom: '20px' }}>
            <div>
              <span style={{ fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.15em', color: 'var(--text-muted)', fontWeight: 700 }}>Status Page Configuration</span>
              <h3 id="sp-modal-title" style={{ margin: 0, fontSize: '20px', fontWeight: 700, fontFamily: 'var(--font-header)' }}>{editingPage ? 'Edit Status Page' : 'New Status Page'}</h3>
            </div>
            <IconButton
              icon={<X size={16} />}
              variant="neutral"
              size="sm"
              title="Close modal"
              aria-label="Close modal"
              onClick={() => setShowSpModal(false)}
            />
          </div>

          <div className="form-group" style={{ marginBottom: '16px' }}>
            <label htmlFor="sp-page-name" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--text-secondary)' }}>Page Name *</label>
            <input
              id="sp-page-name"
              type="text" placeholder="e.g. Production Status"
              value={spForm.name}
              onChange={e => setSpForm(p => ({ ...p, name: e.target.value }))}
              style={{ borderRadius: '12px', padding: '12px 16px' }}
            />
          </div>

          <div className="form-row" style={{ gap: '16px', marginBottom: '16px' }}>
            <div className="form-group" style={{ flex: 1 }}>
              <label htmlFor="sp-page-slug" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--text-secondary)' }}>Slug (URL path) *</label>
              <input
                id="sp-page-slug"
                type="text" placeholder="e.g. production"
                value={spForm.slug}
                onChange={e => setSpForm(p => ({ ...p, slug: e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, '-') }))}
                style={{ borderRadius: '12px', padding: '12px 16px' }}
              />
            </div>
            <div className="form-group" style={{ flex: 1 }}>
              <label htmlFor="sp-page-visibility" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--text-secondary)' }}>Visibility</label>
              <select id="sp-page-visibility" value={spForm.is_public ? 'public' : 'private'} onChange={e => setSpForm(p => ({ ...p, is_public: e.target.value === 'public' }))} style={{ borderRadius: '12px', padding: '12px 16px' }}>
                <option value="public">Public (no login)</option>
                <option value="private">Private</option>
              </select>
            </div>
          </div>

          <div className="form-group" style={{ marginBottom: '16px' }}>
            <label htmlFor="sp-page-desc" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--text-secondary)' }}>Description</label>
            <textarea
              id="sp-page-desc"
              rows={2} placeholder="Optional description shown on the status page"
              value={spForm.description}
              onChange={e => setSpForm(p => ({ ...p, description: e.target.value }))}
              style={{ resize: 'vertical', borderRadius: '12px', padding: '12px 16px' }}
            />
          </div>

          <div className="form-group" style={{ marginBottom: '20px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '12px' }}>
              <label htmlFor="sp-monitor-search" style={{ margin: 0, fontSize: '12px', fontWeight: 600, color: 'var(--text-secondary)' }}>Monitors to Display</label>
              <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                <input
                  id="sp-monitor-search"
                  type="search"
                  placeholder="Search monitors…"
                  value={spSearch}
                  onChange={e => setSpSearch(e.target.value)}
                  style={{ padding: '8px 12px', fontSize: '12px', width: '160px', borderRadius: '8px' }}
                />
                <button
                  type="button"
                  className="secondary"
                  style={{ padding: '8px 12px', fontSize: '12px', borderRadius: '8px' }}
                  onClick={() => {
                    const filteredIds = monitors
                      .filter(m => (m.name + (m.host || '')).toLowerCase().includes(spSearch.toLowerCase()))
                      .map(m => m.id);

                    const allSelected = filteredIds.every(id => spForm.monitor_ids.includes(id));
                    if (allSelected) {
                      setSpForm(p => ({ ...p, monitor_ids: p.monitor_ids.filter(id => !filteredIds.includes(id)) }));
                    } else {
                      setSpForm(p => ({ ...p, monitor_ids: Array.from(new Set([...p.monitor_ids, ...filteredIds])) }));
                    }
                  }}
                >
                  {monitors
                    .filter(m => (m.name + (m.host || '')).toLowerCase().includes(spSearch.toLowerCase()))
                    .every(m => spForm.monitor_ids.includes(m.id)) && monitors.filter(m => (m.name + (m.host || '')).toLowerCase().includes(spSearch.toLowerCase())).length > 0
                    ? 'Deselect All' : 'Select All'}
                </button>
              </div>
            </div>
            <div className="sp-form-monitors" style={{ border: '1px solid var(--border)', borderRadius: '12px', padding: '8px', maxHeight: '180px', overflowY: 'auto', background: 'var(--bg-void)' }}>
              {monitors.length === 0 ? (
                <div style={{ padding: '20px 16px', textAlign: 'center', color: 'var(--text-muted)', fontSize: '12px' }}>
                  No monitors available yet. Add a monitor first or{' '}
                  <button type="button" onClick={fetchMonitorsDirectly} style={{ background: 'none', border: 'none', color: 'var(--accent-text)', cursor: 'pointer', textDecoration: 'underline', fontWeight: 600, padding: 0, font: 'inherit' }}>
                    click to reload
                  </button>
                </div>
              ) : monitors.filter(m => (m.name + (m.host || '')).toLowerCase().includes(spSearch.toLowerCase())).length === 0 ? (
                <div style={{ padding: '20px 16px', textAlign: 'center', color: 'var(--text-muted)', fontSize: '12px' }}>
                  No monitors matching &quot;&quot;{spSearch}&quot;&quot;
                </div>
              ) : (
                monitors
                  .filter(m => (m.name + (m.host || '')).toLowerCase().includes(spSearch.toLowerCase()))
                  .map(m => (
                    <label key={m.id} className="sp-monitor-check" style={{ display: 'flex', alignItems: 'center', gap: '12px', padding: '8px 12px', borderRadius: '8px', cursor: 'pointer', transition: 'background 0.15s' }}>
                      <input
                        type="checkbox"
                        checked={spForm.monitor_ids.includes(m.id)}
                        onChange={e => {
                          if (e.target.checked) {
                            setSpForm(p => ({ ...p, monitor_ids: [...p.monitor_ids, m.id] }));
                          } else {
                            setSpForm(p => ({ ...p, monitor_ids: p.monitor_ids.filter(id => id !== m.id) }));
                          }
                        }}
                        style={{ margin: 0 }}
                      />
                      <div className={`status-dot ${m.status || 'off'}`} style={{ width: '8px', height: '8px', flexShrink: 0, borderRadius: '50%' }} />
                      <span style={{ fontWeight: 600, fontSize: '14px' }}>{m.name}</span>
                      <span style={{ marginLeft: 'auto', fontSize: '12px', color: 'var(--text-muted)', fontFamily: 'var(--font-mono)' }}>{m.host}</span>
                    </label>
                  ))
              )}
            </div>
          </div>

          {/* Preview URL */}
          {spForm.slug && (
            <div className="form-group">
              <label htmlFor="sp-url-preview">Public URL Preview</label>
              <div className="sp-url-row">
                <input id="sp-url-preview" aria-label="Public URL Preview" readOnly value={`${window.location.origin}/status/${spForm.slug}`} style={{ fontSize: '12px', color: 'var(--text-muted)' }} />
              </div>
            </div>
          )}

          <div className="form-actions">
            <button className="secondary" onClick={() => setShowSpModal(false)}>Cancel</button>
            <button onClick={handleSaveStatusPage} disabled={spSaving}>
              {spSaving ? 'Saving…' : (editingPage ? 'Update Page' : 'Create Page')}
            </button>
          </div>
        </Dialog>
      )}

      {/* ─── PDF REPORT GENERATION MODAL ─── */}
      {showReportModal && reportTarget && (
        <Dialog isOpen={showReportModal} onClose={() => setShowReportModal(false)} aria-labelledby="report-modal-title" className="modal-content" style={{ width: '640px', maxWidth: '95vw', background: 'var(--bg-elevated)' }}>
          <div className="modal-header">
            <h3 id="report-modal-title">
              {reportTab === 'availability' ? 'Availability Report' : 'Metric Utilization Report'}
            </h3>
            <IconButton
              icon={<X size={16} />}
              variant="neutral"
              size="sm"
              title="Close modal"
              aria-label="Close modal"
              onClick={() => setShowReportModal(false)}
            />
          </div>

          {/* Segmented Tab Switcher */}
          <div className="report-tab-switcher" role="tablist" aria-label="Report type">
            <button
              type="button"
              role="tab"
              aria-selected={reportTab === 'availability'}
              className={`report-tab-btn ${reportTab === 'availability' ? 'active' : ''}`}
              onClick={() => {
                setReportTab('availability');
                if (!reportData) handleGenerateReport(reportTarget, reportRange);
              }}
            >
              <FileText size={16} style={{ marginRight: '8px' }} />
              Availability & SLA
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={reportTab === 'utilization'}
              className={`report-tab-btn ${reportTab === 'utilization' ? 'active' : ''}`}
              onClick={() => {
                setReportTab('utilization');
                if (!utilizationData) handleGenerateUtilizationReport(reportTarget, reportRange);
              }}
            >
              <Pulse size={16} style={{ marginRight: '8px' }} />
              Metric Utilization
            </button>
          </div>

          <div style={{ marginBottom: '16px' }}>
            <div style={{ fontWeight: '700', fontSize: '14px', color: 'var(--text-primary)' }}>{reportTarget.name}</div>
            <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>{reportTarget.host} ({reportTarget.type.toUpperCase()})</div>
          </div>

          <div className="form-group" style={{ marginBottom: '16px' }}>
            <label htmlFor="report-time-range">Select Report Time Range</label>
            <select
              id="report-time-range"
              value={reportRange}
              onChange={e => {
                const hours = Number(e.target.value);
                setReportRange(hours);
                if (reportTab === 'availability') {
                  handleGenerateReport(reportTarget, hours);
                } else {
                  handleGenerateUtilizationReport(reportTarget, hours);
                }
              }}
              style={{ width: '100%', padding: '12px' }}
            >
              <option value={24}>Last 24 Hours</option>
              <option value={168}>Last 7 Days</option>
              <option value={720}>Last 30 Days</option>
              <option value={2160}>Last 90 Days</option>
            </select>
          </div>

          {/* TAB 1: AVAILABILITY REPORT */}
          {reportTab === 'availability' && (
            reportLoading ? (
              <div aria-live="polite" style={{ padding: '40px 0', textAlign: 'center', color: 'var(--text-muted)' }}>
                Querying database and calculating availability statistics...
              </div>
            ) : reportData ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
                {/* Stats Summary Preview */}
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '12px' }}>
                  <div style={{ background: 'var(--surface-raised)', padding: '12px', borderRadius: '8px', textAlign: 'center', border: '1px solid var(--border)' }}>
                    <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>Uptime</div>
                    <div style={{ fontSize: '20px', fontWeight: '800', color: 'var(--color-up)', marginTop: '4px', fontVariantNumeric: 'tabular-nums' }}>
                      {reportData.uptimePct.toFixed(2)}%
                    </div>
                  </div>
                  <div style={{ background: 'var(--surface-raised)', padding: '12px', borderRadius: '8px', textAlign: 'center', border: '1px solid var(--border)' }}>
                    <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>MTTR</div>
                    <div style={{ fontSize: '20px', fontWeight: '800', color: 'var(--text-primary)', marginTop: '4px', fontVariantNumeric: 'tabular-nums' }}>
                      {reportData.mttrMin} Mins
                    </div>
                  </div>
                  <div style={{ background: 'var(--surface-raised)', padding: '12px', borderRadius: '8px', textAlign: 'center', border: '1px solid var(--border)' }}>
                    <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>MTBF</div>
                    <div style={{ fontSize: '20px', fontWeight: '800', color: 'var(--text-primary)', marginTop: '4px', fontVariantNumeric: 'tabular-nums' }}>
                      {reportData.mtbfHours} Hours
                    </div>
                  </div>
                </div>

                <div style={{ fontSize: '12px', color: 'var(--text-secondary)' }}>
                  Total outages in period: <span style={{ fontWeight: '700', color: reportData.failures > 0 ? 'var(--color-down)' : 'var(--text-muted)' }}>{reportData.failures}</span>
                </div>

                <div className="form-actions" style={{ marginTop: '12px' }}>
                  <button className="secondary" onClick={() => setShowReportModal(false)}>Close</button>
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={downloadingPdf === 'monitor'}
                    onClick={() => reportTarget && getPdf(
                      `/api/reports/targets/${encodeURIComponent(reportTarget.id)}.pdf?hours=${reportRange}`,
                      'monitor',
                    )}
                  >
                    <DownloadSimple size={16} aria-hidden="true" />
                    {downloadingPdf === 'monitor' ? 'Building PDF…' : 'Download Availability PDF'}
                  </button>
                </div>
              </div>
            ) : null
          )}

          {/* TAB 2: METRIC UTILIZATION REPORT */}
          {reportTab === 'utilization' && (
            utilizationLoading ? (
              <div aria-live="polite" style={{ padding: '40px 0', textAlign: 'center', color: 'var(--text-muted)' }}>
                Aggregating resource metrics and analyzing saturation...
              </div>
            ) : utilizationData ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
                {!utilizationData.has_metrics ? (
                  <div style={{ padding: '24px 16px', textAlign: 'center', background: 'var(--surface-raised)', borderRadius: '8px', border: '1px solid var(--border)' }}>
                    <Cpu size={28} style={{ color: 'var(--text-muted)', marginBottom: '8px', opacity: 0.7 }} />
                    <div style={{ fontSize: '14px', fontWeight: '600', color: 'var(--text-primary)', marginBottom: '4px' }}>
                      No Metric Telemetry Available
                    </div>
                    <div style={{ fontSize: '12px', color: 'var(--text-muted)', maxWidth: '420px', margin: '0 auto' }}>
                      {utilizationData.message || 'This monitor does not collect system resource telemetry. Metric utilization reports are available for SSH, SNMP, Push, and Database monitors.'}
                    </div>
                  </div>
                ) : (
                  <>
                    {/* Capacity Verdict Banner */}
                    <div className={`report-verdict-banner ${utilizationData.verdict_level}`}>
                      <div>
                        <div style={{ fontSize: '14px', fontWeight: '700', color: 'var(--text-primary)' }}>
                          {utilizationData.verdict}
                        </div>
                        <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                          {utilizationData.verdict_summary}
                        </div>
                      </div>
                      <span className={`report-verdict-badge ${utilizationData.verdict_level}`}>
                        {utilizationData.verdict_level.toUpperCase()}
                      </span>
                    </div>

                    {/* KPI 3-Card Summary */}
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '12px' }}>
                      <div className="report-metric-card" style={{ textAlign: 'center' }}>
                        <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>CPU Utilization</div>
                        <div style={{ fontSize: '20px', fontWeight: '800', color: 'var(--text-primary)', marginTop: '4px' }}>
                          {utilizationData.cpu ? `${utilizationData.cpu.avg}%` : 'N/A'}
                        </div>
                        <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                          {utilizationData.cpu ? `Peak: ${utilizationData.cpu.max}% · p95: ${utilizationData.cpu.p95}%` : 'No readings'}
                        </div>
                      </div>

                      <div className="report-metric-card" style={{ textAlign: 'center' }}>
                        <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>Memory (RAM)</div>
                        <div style={{ fontSize: '20px', fontWeight: '800', color: 'var(--text-primary)', marginTop: '4px' }}>
                          {utilizationData.memory ? `${utilizationData.memory.avg}%` : 'N/A'}
                        </div>
                        <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                          {utilizationData.memory ? `Peak: ${utilizationData.memory.max}%` : 'No readings'}
                          {utilizationData.host_info?.ram_total_gb ? ` · ${utilizationData.host_info.ram_total_gb} GB` : ''}
                        </div>
                      </div>

                      <div className="report-metric-card" style={{ textAlign: 'center' }}>
                        <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>Storage / Disk</div>
                        <div style={{ fontSize: '20px', fontWeight: '800', color: 'var(--text-primary)', marginTop: '4px' }}>
                          {utilizationData.disk ? `${utilizationData.disk.avg}%` : 'N/A'}
                        </div>
                        <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                          {utilizationData.disk ? `Peak: ${utilizationData.disk.max}%` : 'No readings'}
                          {utilizationData.partitions?.length ? ` · ${utilizationData.partitions.length} vols` : ''}
                        </div>
                      </div>
                    </div>

                    {/* Partitions list if present */}
                    {utilizationData.partitions && utilizationData.partitions.length > 0 && (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                        <div style={{ fontSize: '12px', fontWeight: '700', color: 'var(--text-secondary)', textTransform: 'uppercase', letterSpacing: '0.5px' }}>
                          Volume Breakdown
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', maxHeight: '112px', overflowY: 'auto' }}>
                          {utilizationData.partitions.slice(0, 4).map((p: any, idx: number) => (
                            <div key={idx} className="report-partition-row">
                              <span style={{ fontWeight: '600', color: 'var(--text-primary)' }}>{p.mount}</span>
                              <span style={{ color: 'var(--text-muted)' }}>
                                {p.used_gb != null && p.size_gb != null
                                  ? `${p.used_gb >= 1 ? `${p.used_gb.toFixed(1)}` : `${Math.round(p.used_gb * 1024)}M`} / ${p.size_gb >= 1 ? `${p.size_gb.toFixed(1)} GB` : `${Math.round(p.size_gb * 1024)} MB`}`
                                  : (p.size_gb != null ? (p.size_gb >= 1 ? `${p.size_gb.toFixed(1)} GB` : `${Math.round(p.size_gb * 1024)} MB`) : '')}
                              </span>
                              <span style={{ fontWeight: '700', color: (p.use_pct >= 90) ? 'var(--color-down)' : (p.use_pct >= 80 ? 'var(--color-warn)' : 'var(--text-primary)') }}>
                                {p.use_pct != null ? `${p.use_pct.toFixed(1)}%` : '-'}
                              </span>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}

                    {/* Saturation summary text */}
                    <div style={{ fontSize: '12px', color: 'var(--text-secondary)' }}>
                      Saturation spikes (&gt; 80% threshold):{' '}
                      <span style={{ fontWeight: '700', color: utilizationData.saturation?.total_spikes > 0 ? 'var(--color-warn)' : 'var(--color-up)' }}>
                        {utilizationData.saturation?.total_spikes || 0} incidents
                      </span>
                      {utilizationData.host_info?.uptime ? ` · Uptime: ${formatUptime(utilizationData.host_info.uptime)}` : ''}
                    </div>
                  </>
                )}

                <div className="form-actions" style={{ marginTop: '12px' }}>
                  <button className="secondary" onClick={() => setShowReportModal(false)}>Close</button>
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={downloadingPdf === 'utilization' || !utilizationData.has_metrics}
                    onClick={() => reportTarget && getPdf(
                      `/api/reports/targets/${encodeURIComponent(reportTarget.id)}/utilization.pdf?hours=${reportRange}`,
                      'utilization',
                    )}
                  >
                    <DownloadSimple size={16} aria-hidden="true" />
                    {downloadingPdf === 'utilization' ? 'Building PDF…' : 'Download Utilization PDF'}
                  </button>
                </div>
              </div>
            ) : null
          )}
        </Dialog>
      )}

      {/* ─── PRINT-ONLY AVAILABILITY REPORT ─── */}
      

      

      

      


    </div>
  );
}

export default App;
