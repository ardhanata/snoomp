import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Warning } from '@phosphor-icons/react';

import './styles/dashboard.css';
import './styles/toast.css';
import { ChartSkeleton } from './components/ChartSkeleton';
import { ConfirmDialog } from './components/ConfirmDialog';
import type { DatabaseTab } from './components/DatabaseDetails';
import ErrorBoundary from './components/ErrorBoundary';
import FleetDashboard from './components/FleetDashboard';
import MonitorDetail from './components/MonitorDetail';
import MonitorSidebar from './components/MonitorSidebar';
import SignIn from './components/SignIn';
import { SnoompLoader } from './components/SnoompLogo';
import StatusPages from './components/StatusPages';
import type { StatusPageData } from './components/StatusPages';
import { Toast } from './components/Toast';
import type { ToastMessage, ToastTone } from './components/Toast';
import TopBar from './components/TopBar';
import { TagColors } from './components/TagChip';
import type { View } from './components/TopBar';
import { useMonitorActions } from './hooks/useMonitorActions';
import { useMonitorDetails } from './hooks/useMonitorDetails';
import { useMonitorFilters } from './hooks/useMonitorFilters';
import { useMonitors } from './hooks/useMonitors';
import { downloadPdf } from './lib/downloadPdf';
import { API_URL, authHeaders } from './lib/session';
import type { Session } from './lib/session';
import { InstanceSettings, applyAppearance, fetchSettings, readCache } from './lib/settings';
import { applyAccent, readUserTheme, saveUserTheme, usePrintSurface, type UserThemeOverride } from './lib/theme';
import { withMaintenance } from './utils/maintenance';
import { formatDateTime } from './utils/time';
import { HCP_PARAMS, INCIDENT_PARAMS } from './utils/urlState';

/* Pages with charts load when they are opened: the chart library is some 110 KB. */
const PublicStatusPage = React.lazy(() => import('./components/PublicStatusPage'));
const PublicStatusIndex = React.lazy(() => import('./components/PublicStatusPage').then(m => ({ default: m.PublicStatusIndex })));
const MonitorModal = React.lazy(() => import('./components/MonitorModal'));
const MonitorReport = React.lazy(() => import('./components/MonitorReport'));
const BatchEditModal = React.lazy(() => import('./components/BatchEditModal'));
const PreferencesPage = React.lazy(() => import('./components/UserPreferencesModal'));
const UpdateModal = React.lazy(() => import('./components/UpdateModal'));
const HcpStorageDashboard = React.lazy(() => import('./components/HcpStorageDashboard'));
const IncidentsPage = React.lazy(() => import('./components/IncidentsPage'));
const ExecutiveDashboard = React.lazy(() => import('./components/ExecutiveDashboard'));

const TITLES: Partial<Record<View, string>> = {
  executive: 'Executive dashboard', 'status-pages': 'Status pages', incidents: 'Incidents', preferences: 'Preferences', hcp: 'HCP storage', 'monitor-form': 'Monitor',
};
/** Pages without the list of monitors. */
const FULL_WIDTH: View[] = ['executive', 'incidents', 'preferences', 'monitor-form'];

/** /status and /status/<name> need no account. */
const isStatusPath = () => /^\/status(\/|$)/.test(window.location.pathname);
const isResetPasswordPath = () => window.location.pathname === '/reset-password';

const parseMonitorFormPath = (pathname: string): { mode: 'new' } | { mode: 'edit'; id: string } | null => {
  if (pathname === '/monitors/new' || pathname === '/monitors/new/') return { mode: 'new' };
  const match = pathname.match(/^\/monitors\/([^/]+)\/edit\/?$/);
  if (!match) return null;
  const id = safeDecodeURIComponent(match[1]);
  return id ? { mode: 'edit', id } : null;
};

const safeDecodeURIComponent = (value: string): string => {
  try {
    return decodeURIComponent(value);
  } catch {
    return '';
  }
};

function useTheme() {
  const [theme, setTheme] = useState(() => localStorage.getItem('snoomp_theme') || 'dark');
  const [accent, setAccent] = useState(() => localStorage.getItem('snoomp_accent') || '#3b82f6');
  const [userTheme, setUserTheme] = useState<UserThemeOverride>(() => readUserTheme());
  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('snoomp_theme', theme);
    localStorage.setItem('snoomp_accent', accent);
    saveUserTheme(userTheme);
  }, [theme, accent, userTheme]);
  return { theme, setTheme, accent, setAccent, userTheme, setUserTheme };
}

function App() {
  const look = useTheme();
  const [account, setAccount] = useState(() => ({ token: localStorage.getItem('snoomp_token'), role: localStorage.getItem('snoomp_role') }));
  const signIn = (token: string, role: string | null) => {
    localStorage.setItem('snoomp_token', token);
    if (role) localStorage.setItem('snoomp_role', role);
    else localStorage.removeItem('snoomp_role');
    setAccount({ token, role });
  };
  const signOut = useCallback(() => {
    const currentToken = localStorage.getItem('snoomp_token');
    if (currentToken) {
      fetch(`${API_URL}/api/auth/logout`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${currentToken}` },
      }).catch(() => {});
    }
    localStorage.removeItem('snoomp_token');
    localStorage.removeItem('snoomp_role');
    setAccount({ token: null, role: null });
  }, []);

  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key !== 'snoomp_token' && e.key !== 'snoomp_role' && e.key !== null) return;
      const nextToken = localStorage.getItem('snoomp_token');
      if (!nextToken) {
        setAccount({ token: null, role: null });
        return;
      }
      setAccount({ token: nextToken, role: localStorage.getItem('snoomp_role') });
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);

  const [toast, setToast] = useState<ToastMessage | null>(null);
  const toastTimer = useRef<ReturnType<typeof setTimeout>>();
  useEffect(() => () => clearTimeout(toastTimer.current), []);
  const showToast = useCallback((text: string, tone: ToastTone = 'success') => {
    clearTimeout(toastTimer.current);
    setToast({ text, tone, id: Date.now() });
    toastTimer.current = setTimeout(() => setToast(null), tone === 'error' ? 8000 : 5000);
  }, []);

  const isSignedIn = Boolean(account.token && !isResetPasswordPath());
  useEffect(() => {
    if (!isSignedIn) applyAccent(look.accent, look.theme);
  }, [isSignedIn, look.accent, look.theme]);

  if (isStatusPath()) {
    const slug = safeDecodeURIComponent(window.location.pathname.split('/')[2] ?? '');
    return <React.Suspense fallback={null}>{slug ? <PublicStatusPage slug={slug} /> : <PublicStatusIndex />}</React.Suspense>;
  }
  return (
    <>
      <ConfirmDialog />
      {toast ? <Toast key={toast.id} toast={toast} onClose={() => setToast(null)} /> : null}
      {isSignedIn
        ? <Workspace session={{ ...account, signOut, toast: showToast }} look={look} onToken={token => signIn(token, account.role)} />
        : <SignIn theme={look.theme} onTheme={look.setTheme} onSignedIn={signIn} />}
    </>
  );
}

interface WorkspaceProps {
  session: Session;
  look: ReturnType<typeof useTheme>;
  /** After a change of the password the server gives a new token. */
  onToken: (token: string) => void;
}

/** Everything behind the sign-in: which page is open, and the data that the pages share. */
function Workspace({ session, look, onToken }: WorkspaceProps) {
  const { token, role, signOut, toast: showToast } = session;
  const { theme, setTheme } = look;
  const [firstParams] = useState(() => new URLSearchParams(window.location.search));
  const [firstFormRoute] = useState(() => (role === 'viewer' ? null : parseMonitorFormPath(window.location.pathname)));
  const [view, setView] = useState<View>(() => (firstFormRoute ? 'monitor-form' : ((firstParams.get('view') as View) || 'dashboard')));
  const fullWidth = FULL_WIDTH.includes(view);
  // Kept when another page opens, so that a change that is not saved stays.
  const preferencesOpened = useRef(false);
  if (view === 'preferences') preferencesOpened.current = true;

  const [selection, setSelectedMonitor] = useState<any>(null);
  /** The monitor in the form; null for a new one, undefined when it is closed. */
  const [formMonitor, setFormMonitor] = useState<any>(() => (firstFormRoute?.mode === 'new' ? null : undefined));
  const pendingEditId = useRef<string | null>(firstFormRoute?.mode === 'edit' ? firstFormRoute.id : null);
  const data = useMonitors(session, list => {
    const editId = pendingEditId.current;
    if (editId) {
      pendingEditId.current = null;
      const editMatch = list.find(m => m.id === editId) ?? null;
      if (editMatch) {
        setSelectedMonitor(editMatch);
        setFormMonitor(editMatch);
        setView('monitor-form');
        return;
      }
      setFormMonitor(undefined);
      setView('dashboard');
      return;
    }
    // A shared link to a monitor.
    const wanted = new URLSearchParams(window.location.search).get('monitor');
    const match = wanted ? list.find(m => m.id === wanted) : null;
    if (match) {
      setSelectedMonitor(match);
      setView('dashboard');
    }
  });
  const monitors = useMemo(() => data.monitors.map(withMaintenance), [data.monitors]);
  const monitorsRef = useRef<any[]>(monitors);
  monitorsRef.current = monitors;
  // Read from the list, so that the page of a monitor follows each change of it.
  const selectedMonitor = useMemo(() => {
    if (!selection || !monitors.length) return selection;
    return monitors.find(m => m.id === selection.id) ?? null;
  }, [selection, monitors]);
  const selectedMonitorId: string | undefined = selectedMonitor?.id;

  const details = useMonitorDetails(selectedMonitor, session, data.onChecks);
  const filters = useMonitorFilters(monitors);
  const { filteredMonitors, searchTerm, selectedGroupTag, selectedEnvTag, selectedSiteTag, statusFilter, groupBy, setSelectedGroupTag, clearAllFilters, syncFromUrl } = filters;
  const [databaseTab, setDatabaseTab] = useState<DatabaseTab>((firstParams.get('dbTab') as DatabaseTab) || 'slow_queries');

  const [statusPages, setStatusPages] = useState<StatusPageData[]>([]);
  const fetchStatusPages = async () => {
    try {
      const res = await fetch(`${API_URL}/api/status-pages/`, { headers: authHeaders(token) });
      if (res.status === 401) { signOut(); return; }
      if (res.ok) setStatusPages(await res.json());
    } catch { /* the pages stay as they were */ }
  };
  useEffect(() => { fetchStatusPages(); }, [token]); // eslint-disable-line
  const pagesWith = (ids: string[]) => statusPages.filter(p => p.monitor_ids.some(id => ids.includes(id))).map(p => p.name);

  const actions = useMonitorActions(session, {
    monitors: data.monitors, setMonitors: data.setMonitors, refresh: data.refresh, refreshStats: data.refreshStats,
    refreshStatusPages: fetchStatusPages, pagesWith,
  });

  // The same for all people; the cache gives the first paint its colours.
  const [instanceSettings, setInstanceSettings] = useState<InstanceSettings>(() => readCache());
  useEffect(() => {
    let current = true;
    fetchSettings(API_URL, token!).then(s => { if (current) setInstanceSettings(s); }).catch(() => { /* the cache stays */ });
    return () => { current = false; };
  }, [token]);
  useEffect(() => {
    applyAppearance(instanceSettings.appearance, theme, look.userTheme);
    if (!look.userTheme.accent && !instanceSettings.appearance.accent_color) {
      applyAccent(look.accent, theme);
    }
  }, [instanceSettings.appearance, theme, look.accent, look.userTheme]);

  const [version, setVersion] = useState({ current: `v${__APP_VERSION__}`, latest: '', hasUpdate: false });
  useEffect(() => {
    const read = async (path: string) => {
      const res = await fetch(`${API_URL}${path}`, { headers: authHeaders(token) }).catch(() => null);
      return res?.ok ? res.json() : null;
    };
    read('/api/version').then(v => { if (v?.version) setVersion(old => ({ ...old, current: `v${v.version}` })); });
    read('/api/system/check-updates').then(u => { if (u?.has_update) setVersion(old => ({ ...old, hasUpdate: true, latest: u.latest_version || '' })); });
  }, [token]);

  const [showUpdate, setShowUpdate] = useState(false);
  const [isBatchEditOpen, setIsBatchEditOpen] = useState(false);
  const [reportMonitor, setReportMonitor] = useState<any>(null);

  const [downloadingPdf, setDownloadingPdf] = useState<string | null>(null);
  const getPdf = useCallback(async (path: string, key: string) => {
    setDownloadingPdf(key);
    const res = await downloadPdf(`${API_URL}${path}`, token);
    setDownloadingPdf(null);
    if (!res.ok) showToast(res.error || 'The report is not ready. Try again.', 'error');
    else showToast(`Downloaded ${res.filename}`);
  }, [token, showToast]);
  usePrintSurface();

  // -- the list of monitors on a narrow screen ------------------------------------------------
  const [drawerOpen, setDrawerOpen] = useState(false);
  const drawerToggleRef = useRef<HTMLButtonElement>(null);
  const mainContentRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!drawerOpen) return;
    // Inert also keeps the Tab key out, which aria-hidden does not. React 18 has no type for it.
    const main = mainContentRef.current;
    main?.setAttribute('inert', '');
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const onKeyDown = (e: KeyboardEvent) => { if (e.key === 'Escape') setDrawerOpen(false); };
    // On a wide screen the list is a column again, and `inert` must not stay.
    const wide = window.matchMedia('(min-width: 901px)');
    const onWide = (e: MediaQueryListEvent) => { if (e.matches) setDrawerOpen(false); };
    document.addEventListener('keydown', onKeyDown);
    wide.addEventListener('change', onWide);
    return () => {
      main?.removeAttribute('inert');
      document.body.style.overflow = previousOverflow;
      document.removeEventListener('keydown', onKeyDown);
      wide.removeEventListener('change', onWide);
      drawerToggleRef.current?.focus();
    };
  }, [drawerOpen]);

  // -- the address of the page ----------------------------------------------------------------
  useEffect(() => {
    const brandName = (instanceSettings.appearance.brand_name || '').trim() || 'Snoomp';
    const title = view === 'monitor-form'
      ? (formMonitor?.id ? 'Edit monitor' : 'Add monitor')
      : view === 'dashboard' ? selectedMonitor?.name : TITLES[view];
    document.title = title ? `${title} - ${brandName}` : brandName;
  }, [view, selectedMonitor?.name, formMonitor?.id, instanceSettings.appearance.brand_name]);

  // Another page or monitor starts at its top.
  useEffect(() => { window.scrollTo({ top: 0, behavior: 'instant' }); }, [view, selectedMonitorId]);

  /** The page and monitor that the address shows. */
  const shownPlace = useRef<string | null>(null);

  // Waits for the list: before that, no monitor is selected and this would remove ?monitor= from a shared link.
  useEffect(() => {
    if (data.loading) return;
    // Another page or monitor is a step for the Back button; a filter is not.
    const formKey = view === 'monitor-form' ? (formMonitor?.id ?? 'new') : '';
    const place = `${view}/${view === 'monitor-form' ? formKey : (selectedMonitorId ?? '')}`;
    shownPlace.current ??= place;
    const moved = shownPlace.current !== place;
    // Safari permits some 100 changes in 30 seconds, and the search changes with each key.
    const timer = setTimeout(() => {
      const url = new URL(window.location.href);
      if (view === 'monitor-form') {
        url.pathname = formMonitor?.id ? `/monitors/${encodeURIComponent(formMonitor.id)}/edit` : '/monitors/new';
        url.search = '';
      } else {
        if (parseMonitorFormPath(url.pathname)) url.pathname = '/';
        const values: Record<string, string | null | undefined> = {
          q: searchTerm, group: selectedGroupTag, env: selectedEnvTag, site: selectedSiteTag, status: statusFilter,
          groupBy: groupBy !== 'none' ? groupBy : null,
          dbTab: databaseTab !== 'slow_queries' ? databaseTab : null,
          view: view !== 'dashboard' ? view : null,
          monitor: selectedMonitorId,
        };
        for (const [key, value] of Object.entries(values)) {
          if (value) url.searchParams.set(key, value); else url.searchParams.delete(key);
        }
        if (view !== 'dashboard' || selectedMonitorId) url.searchParams.delete('period');
        if (view !== 'executive') url.searchParams.delete('execPeriod');
        if (view !== 'preferences') url.searchParams.delete('section');
        if (view !== 'incidents') INCIDENT_PARAMS.forEach(key => url.searchParams.delete(key));
        if (view !== 'hcp') HCP_PARAMS.forEach(key => url.searchParams.delete(key));
      }
      if (url.toString() !== window.location.href) window.history[moved ? 'pushState' : 'replaceState']({}, '', url.toString());
      shownPlace.current = place;
    }, moved ? 0 : 300);
    return () => clearTimeout(timer);
  }, [data.loading, searchTerm, selectedGroupTag, selectedEnvTag, selectedSiteTag, statusFilter, groupBy, databaseTab, view, selectedMonitorId, formMonitor?.id]);

  // Back and Forward.
  useEffect(() => {
    const onPopState = () => {
      const formRoute = role === 'viewer' ? null : parseMonitorFormPath(window.location.pathname);
      if (formRoute) {
        if (formRoute.mode === 'new') {
          shownPlace.current = 'monitor-form/new';
          setFormMonitor(null);
          setView('monitor-form');
        } else {
          const found = monitorsRef.current.find(m => m.id === formRoute.id) ?? null;
          shownPlace.current = `monitor-form/${found?.id ?? ''}`;
          setSelectedMonitor(found);
          setFormMonitor(found ?? undefined);
          setView(found ? 'monitor-form' : 'dashboard');
        }
        return;
      }
      const params = new URLSearchParams(window.location.search);
      const nextView = (params.get('view') as View) || 'dashboard';
      const monitor = monitorsRef.current.find(m => m.id === params.get('monitor')) ?? null;
      shownPlace.current = `${nextView}/${monitor?.id ?? ''}`;
      setFormMonitor(undefined);
      setView(nextView);
      setSelectedMonitor(monitor);
      syncFromUrl(params);
      setDatabaseTab((params.get('dbTab') as DatabaseTab) || 'slow_queries');
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, [syncFromUrl, role]);

  // -- links between the pages ----------------------------------------------------------------
  const openView = useCallback((next: View) => { setSelectedMonitor(null); setFormMonitor(undefined); setView(next); }, []);
  const openAddMonitor = useCallback(() => { setFormMonitor(null); setDrawerOpen(false); setView('monitor-form'); }, []);
  const openEditMonitor = useCallback((m: any) => { setSelectedMonitor(m); setFormMonitor(m); setDrawerOpen(false); setView('monitor-form'); }, []);
  const closeMonitorForm = useCallback(() => { setFormMonitor(undefined); setView('dashboard'); }, []);
  const openMonitor = useCallback((m: any) => {
    setSelectedMonitor(monitorsRef.current.find(x => x.id === m.id) ?? m);
    setDrawerOpen(false);
    setView('dashboard');
  }, []);
  const openSystem = useCallback((tag: string) => {
    clearAllFilters();
    setSelectedGroupTag(tag);
    openView('dashboard');
  }, [clearAllFilters, openView, setSelectedGroupTag]);
  /** Same as following a link: Back returns to the page before. */
  const follow = useCallback((address: string) => {
    window.history.pushState({}, '', address);
    window.dispatchEvent(new PopStateEvent('popstate'));
  }, []);
  const openHcp = useCallback((endpointId: string) => follow(`/?view=hcp&hcp=${encodeURIComponent(endpointId)}`), [follow]);
  const openIncidents = useCallback((params: string) => follow(`/?view=incidents${params}`), [follow]);
  const openAllIncidents = useCallback(() => openIncidents(''), [openIncidents]);
  const downloadExecutive = useCallback((period: string) => getPdf(`/api/reports/executive.pdf?period=${period}`, 'executive'), [getPdf]);
  const isFiltered = filteredMonitors.length !== monitors.length;
  const downloadFleet = (hours: string) => getPdf(
    `/api/reports/fleet.pdf?hours=${hours}${isFiltered ? `&ids=${filteredMonitors.map(m => encodeURIComponent(m.id)).join(',')}` : ''}`, 'fleet');

  const saveMonitor = async (values: any) => {
    if (!values) {
      // A CSV import has already made its monitors.
      closeMonitorForm();
      data.refresh();
      data.refreshStats();
    } else if (await actions.save(values, formMonitor)) {
      closeMonitorForm();
    }
  };

  const page = () => {
    switch (view) {
      case 'preferences': return null;
      case 'monitor-form': return (
        <MonitorModal isOpen onClose={closeMonitorForm} onSave={saveMonitor}
          canManageChannels={role === 'admin'} editingMonitor={formMonitor ?? null} globalThresholds={instanceSettings.thresholds}
          defaults={instanceSettings.defaults} token={token} existingTags={filters.allTags} onToast={showToast} />
      );
      case 'executive': return (
        <ExecutiveDashboard monitors={monitors} token={token} apiUrl={API_URL} onOpenIncidents={openAllIncidents} onOpenSystem={openSystem}
          onOpenMonitor={openMonitor} onOpenHcp={openHcp} onDownload={downloadExecutive} downloading={downloadingPdf === 'executive'} />
      );
      case 'incidents': return (
        <IncidentsPage monitors={monitors} token={token} apiUrl={API_URL} role={role ?? 'viewer'} onOpenMonitor={openMonitor} onToast={showToast} />
      );
      case 'status-pages': return (
        <StatusPages session={session} pages={statusPages} monitors={monitors} onChanged={fetchStatusPages} onReloadMonitors={data.refresh}
          onOpenMonitor={openMonitor} downloading={downloadingPdf} onDownload={getPdf} />
      );
      case 'hcp': return <HcpStorageDashboard canEdit={role === 'admin' || role === 'editor'} token={token} apiUrl={API_URL} onToast={showToast} />;
      default: return selectedMonitor ? (
        <MonitorDetail key={selectedMonitor.id} monitor={selectedMonitor} details={details} session={session} actions={actions}
          onPages={pagesWith([selectedMonitor.id])}
          databaseTab={databaseTab} onDatabaseTab={setDatabaseTab} onEdit={() => openEditMonitor(selectedMonitor)}
          onReport={() => setReportMonitor(selectedMonitor)} onDeleted={() => setSelectedMonitor(null)}
          onOpenIncidents={openIncidents} onOpenStatusPages={() => openView('status-pages')} />
      ) : (
        <FleetDashboard monitors={filteredMonitors} filtered={isFiltered} onOpenHcp={openHcp} onOpenIncidents={openAllIncidents}
          token={token} apiUrl={API_URL} onSelect={openMonitor} onDownload={downloadFleet} downloading={downloadingPdf === 'fleet'} />
      );
    }
  };

  return (
    <TagColors.Provider value={instanceSettings.appearance?.tag_colors}>
    <div className="app-root" style={{ display: 'flex', flexDirection: 'column', minHeight: '100dvh' }}>
      <a href="#main-content" className="skip-link">Skip to main content</a>
      <TopBar view={view} hasMonitor={Boolean(selectedMonitor)} live={data.live} onOpen={openView} theme={theme} onTheme={setTheme} role={role}
        drawer={fullWidth ? undefined : { isOpen: drawerOpen, onToggle: () => setDrawerOpen(open => !open), buttonRef: drawerToggleRef }}
        hasUpdate={version.hasUpdate} onShowUpdate={() => setShowUpdate(true)} onSignOut={signOut}
        brandName={instanceSettings.appearance.brand_name} brandLogo={instanceSettings.appearance.brand_logo} />

      {data.stats.monitoring?.running === false && (
        <div role="alert" style={{ display: 'flex', alignItems: 'center', gap: '12px', padding: '8px 20px', background: 'var(--panel)', borderBottom: '2px solid var(--color-down)', color: 'var(--text)', fontSize: '14px' }}>
          <Warning size={20} weight="fill" style={{ color: 'var(--color-down)', flexShrink: 0 }} aria-hidden="true" />
          <span>
            <strong>Monitor checks stopped.</strong>{' '}
            {data.stats.monitoring.last_check
              ? `Last check: ${formatDateTime(data.stats.monitoring.last_check)}.`
              : 'There is no check in the database.'}{' '}
            Data on this page is outdated. Snoomp is not sending alerts. Restart the worker on the server.
          </span>
        </div>
      )}

      {data.loading ? (
        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: '16px' }}>
          <SnoompLoader label="Initializing dashboard…" width={96} />
        </div>
      ) : (
        <div className="app-layout">
          {fullWidth ? null : (
            <MonitorSidebar role={role} isOpen={drawerOpen} onAdd={openAddMonitor}
              onEditSelected={() => setIsBatchEditOpen(true)} monitorCount={monitors.length} filters={filters} actions={actions}
              openId={view === 'dashboard' ? selectedMonitorId ?? null : null} onOpen={openMonitor}
              settings={instanceSettings} version={version} onShowUpdate={() => setShowUpdate(true)} />
          )}
          {/* Only for the pointer: Esc and the button in the menu close the list too. */}
          <div className={`sidebar-scrim ${drawerOpen ? 'is-open' : ''}`} onClick={() => setDrawerOpen(false)} aria-hidden="true" />

          <main id="main-content" className="main-content" ref={mainContentRef}>
            <ErrorBoundary inline resetKey={`${view}/${selectedMonitorId ?? ''}`}>
              {preferencesOpened.current ? (
                <React.Suspense fallback={<ChartSkeleton height={360} />}>
                  <PreferencesPage isOpen={view === 'preferences'} onOpenMonitor={openMonitor} onToast={showToast} apiUrl={API_URL} token={token}
                    onTokenChange={onToken} role={role} monitors={monitors} allTags={filters.allTags} onRenameTag={actions.renameTag}
                    onDeleteTag={actions.deleteTag} accent={look.accent} onAccentChange={look.setAccent}
                    userTheme={look.userTheme} onUserThemeChange={look.setUserTheme} isLight={theme === 'light'}
                    onSaved={setInstanceSettings} />
                </React.Suspense>
              ) : null}
              <React.Suspense fallback={<ChartSkeleton height={360} />}>{page()}</React.Suspense>
            </ErrorBoundary>
          </main>
        </div>
      )}

      <React.Suspense fallback={null}>
        {isBatchEditOpen ? (
          <BatchEditModal isOpen={isBatchEditOpen} onClose={() => setIsBatchEditOpen(false)} selectedCount={actions.selected.length}
            selectedMonitors={actions.selected} existingTags={filters.allTags}
            onApplyBatch={async edit => { await actions.editSelected(edit); setIsBatchEditOpen(false); }} />
        ) : null}
        {showUpdate ? (
          <UpdateModal isOpen={showUpdate} onClose={() => setShowUpdate(false)} apiUrl={API_URL} token={token} currentAppVersion={version.current}
            canEdit={role === 'admin'}
            onUpdateDetected={info => setVersion(old => ({ ...old, hasUpdate: info.has_update, latest: info.latest_version || old.latest }))} />
        ) : null}
        {reportMonitor ? (
          <MonitorReport key={reportMonitor.id} monitor={reportMonitor} session={session} onClose={() => setReportMonitor(null)}
            downloading={downloadingPdf} onDownload={getPdf} />
        ) : null}
      </React.Suspense>
    </div>
    </TagColors.Provider>
  );
}

export default App;
