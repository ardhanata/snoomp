import { useState, useEffect, useRef } from 'react';
import { ArrowCircleUp, List, Moon, Sliders, Sun, X } from '@phosphor-icons/react';
import { isSafeLogoUrl } from '../lib/theme';
import { SnoompLogo } from './SnoompLogo';
import type { Ref } from 'react';

/** The pages of the menu. */
export type View = 'dashboard' | 'status-pages' | 'executive' | 'incidents' | 'hcp' | 'preferences' | 'monitor-form';

interface Props {
  view: View;
  hasMonitor: boolean;
  /** State of the live connection. Null while the first connection opens. */
  live: boolean | null;
  onOpen: (view: View) => void;
  /** Undefined on a page without the list of monitors. */
  drawer?: { isOpen: boolean; onToggle: () => void; buttonRef: Ref<HTMLButtonElement> };
  theme: string;
  onTheme: (theme: string) => void;
  role: string | null;
  hasUpdate: boolean;
  onShowUpdate: () => void;
  onSignOut: () => void;
  brandName?: string;
  brandLogo?: string;
}

const OFFLINE_HELP = 'The data can be out of date. Snoomp tries to connect again.';

/** The menu at the top of every page. */
export default function TopBar({ view, hasMonitor, live, onOpen, drawer, theme, onTheme, role, hasUpdate, onShowUpdate, onSignOut, brandName, brandLogo }: Props) {
  const [showProfileMenu, setShowProfileMenu] = useState(false);
  const profileMenuRef = useRef<HTMLDivElement>(null);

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


  return (
    <nav className="top-navbar">
      {/* Hidden by CSS on a wide screen. */}
      {drawer && (
        <button
          type="button"
          ref={drawer.buttonRef}
          className="sidebar-drawer-toggle"
          aria-label={drawer.isOpen ? 'Close monitor list' : 'Open monitor list'}
          aria-expanded={drawer.isOpen}
          aria-controls="sidebar-nav"
          onClick={drawer.onToggle}
        >
          {drawer.isOpen ? <X size={20} aria-hidden="true" /> : <List size={20} aria-hidden="true" />}
        </button>
      )}

      {(() => {
        const cleanName = (brandName || '').trim() || 'Snoomp';
        const safeLogo = isSafeLogoUrl(brandLogo);
        const hasCustomName = cleanName.toLowerCase() !== 'snoomp';
        return (
          <a
            href="#"
            className="navbar-logo"
            aria-label={`${cleanName} Dashboard Home`}
            onClick={(e) => { e.preventDefault(); onOpen('dashboard'); }}
          >
            {safeLogo || hasCustomName ? (
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', minWidth: 0 }}>
                {safeLogo ? (
                  <img
                    src={safeLogo}
                    alt={cleanName}
                    style={{ height: '26px', maxWidth: '140px', objectFit: 'contain', display: 'block' }}
                  />
                ) : null}
                {hasCustomName || !safeLogo ? (
                  <span style={{ fontSize: '16px', fontWeight: 700, color: 'var(--text)', letterSpacing: '-0.02em', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', maxWidth: '160px' }}>
                    {cleanName}
                  </span>
                ) : null}
              </span>
            ) : (
              <>
                <SnoompLogo variant="ui" width={128} className="is-ui" />
                <SnoompLogo width={44} className="is-mark" />
              </>
            )}
          </a>
        );
      })()}

      <div className="navbar-spacer" />

      <div className="nav-links">
        <button
          type="button"
          className={`top-nav-link ${view === 'dashboard' && !hasMonitor ? 'active' : ''}`}
          onClick={() => onOpen('dashboard')}
        >
          Cockpit
        </button>

        <button
          type="button"
          className={`top-nav-link ${view === 'executive' ? 'active' : ''}`}
          onClick={() => onOpen('executive')}
        >
          Executive summary
        </button>

        <button
          type="button"
          className={`top-nav-link ${view === 'incidents' ? 'active' : ''}`}
          onClick={() => onOpen('incidents')}
        >
          Incidents
        </button>

        <button
          type="button"
          className={`top-nav-link ${view === 'status-pages' ? 'active' : ''}`}
          onClick={() => onOpen('status-pages')}
        >
          Status pages
        </button>

        <button
          type="button"
          id="nav-hcp-storage"
          className={`top-nav-link ${view === 'hcp' ? 'active' : ''}`}
          onClick={() => onOpen('hcp')}
        >
          HCP storage
        </button>
      </div>

      <div className="navbar-actions">

        {/* Always present: a screen reader announces only changes inside an existing status region. */}
        <div
          role="status"
          title={live === false ? OFFLINE_HELP : undefined}
          style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '12px', fontWeight: 500, color: live === false ? 'var(--warn)' : 'var(--muted)', marginLeft: '4px', marginRight: '4px' }}
        >
          {live !== null && (
            <>
              <span style={{ width: '8px', height: '8px', borderRadius: '50%', background: live ? 'var(--up)' : 'var(--warn)' }} aria-hidden="true" />
              <span>{live ? 'Live' : 'Offline'}</span>
              {!live && <span className="sr-only">. {OFFLINE_HELP}</span>}
            </>
          )}
        </div>

        <button
          type="button"
          className="signin-theme-toggle"
          aria-label={`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`}
          onClick={() => onTheme(theme === 'dark' ? 'light' : 'dark')}
          style={{ marginRight: '8px' }}
        >
          {theme === 'dark' ? <Sun size={20} /> : <Moon size={20} />}
        </button>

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
                onClick={() => { setShowProfileMenu(false); onOpen('preferences'); }}
                style={{ background: 'transparent', border: 'none', padding: '8px 12px', textAlign: 'left', cursor: 'pointer', borderRadius: '4px', fontSize: '14px', color: 'var(--text-primary)', display: 'flex', alignItems: 'center', gap: '8px' }}
                onMouseEnter={(e) => e.currentTarget.style.background = 'rgba(var(--overlay-rgb), 0.05)'}
                onMouseLeave={(e) => e.currentTarget.style.background = 'transparent'}
              >
                <Sliders size={16} /> Preferences
              </button>
              <button
                onClick={() => { setShowProfileMenu(false); onShowUpdate(); }}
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
                onClick={() => { setShowProfileMenu(false); onSignOut(); }}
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
  );
}
