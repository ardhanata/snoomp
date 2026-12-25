import { useState } from 'react';
import { ArrowSquareOut, Check, Copy, FileText, Globe, PencilSimple, Plus, Trash, X } from '@phosphor-icons/react';
import IconButton from './IconButton';
import Dialog from './Dialog';
import { StatusPageState } from './StatusPageState';
import { confirmAction } from './ConfirmDialog';
import { copyToClipboard } from '../utils/clipboard';
import { API_URL, authHeaders, jsonHeaders, reportRefusal } from '../lib/session';
import type { Session } from '../lib/session';

export interface StatusPageData {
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

interface Props {
  session: Session;
  pages: StatusPageData[];
  monitors: any[];
  onChanged: () => Promise<void>;
  onReloadMonitors: () => void;
  onOpenMonitor: (monitor: any) => void;
  downloading: string | null;
  onDownload: (path: string, key: string) => void;
}

/** The list of status pages, and the window to make or change one. */
export default function StatusPages({ session, pages, monitors, onChanged, onReloadMonitors, onOpenMonitor, downloading, onDownload }: Props) {
  const { token, role, toast } = session;
  const [showSpModal, setShowSpModal] = useState(false);
  const [editingPage, setEditingPage] = useState<StatusPageData | null>(null);
  const [spForm, setSpForm] = useState<StatusPageForm>(DEFAULT_SP_FORM);
  const [spSaving, setSpSaving] = useState(false);
  const [copiedSlug, setCopiedSlug] = useState<string | null>(null);
  const [spSearch, setSpSearch] = useState('');

  const openSpModal = (page?: StatusPageData) => {
    if (monitors.length === 0) onReloadMonitors();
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
    if (!spForm.name || !spForm.slug) { toast('Enter a name and a slug.', 'error'); return; }
    setSpSaving(true);
    try {
      const method = editingPage ? 'PUT' : 'POST';
      const url = editingPage ? `${API_URL}/api/status-pages/${editingPage.id}` : `${API_URL}/api/status-pages/`;
      const res = await fetch(url, { method, headers: jsonHeaders(token), body: JSON.stringify(spForm) });
      if (res.ok) { await onChanged(); setShowSpModal(false); }
      else { await reportRefusal(res, 'The status page is not saved.', session); }
    } catch { toast('The status page is not saved.', 'error'); }
    setSpSaving(false);
  };

  const handleDeleteStatusPage = async (id: string) => {
    const name = pages.find(p => p.id === id)?.name ?? 'this status page';
    if (!(await confirmAction({
      title: `Delete the status page "${name}"?`,
      body: 'The public address stops. The monitors do not change.',
      action: 'Delete status page',
    }))) return;
    try {
      const res = await fetch(`${API_URL}/api/status-pages/${id}`, { method: 'DELETE', headers: authHeaders(token) });
      if (res.ok) await onChanged();
      else await reportRefusal(res, 'The status page is not deleted.', session);
    } catch { toast('The status page is not deleted.', 'error'); }
  };

  const copyPublicUrl = async (slug: string) => {
    const url = `${window.location.origin}/status/${slug}`;
    const ok = await copyToClipboard(url);
    if (!ok) return;
    setCopiedSlug(slug);
    setTimeout(() => setCopiedSlug(null), 2000);
  };

  return (
    <div className="status-pages-view anim-fade-in">
      <div className="status-pages-header">
        <div>
          <h1>Status Pages</h1>
          <p style={{ fontSize: '14px', color: 'var(--text-muted)', marginTop: '4px' }}>
            Show the status of your monitors on a public page.
          </p>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center' }}>
          {role !== 'viewer' && (
            <button type="button" className="primary" onClick={() => openSpModal()}>
              <Plus size={16} /> New Status Page
            </button>
          )}
        </div>
      </div>

      {pages.length === 0 ? (
        <div className="empty-state" style={{ height: 'auto', padding: '60px 40px' }}>
          <div className="empty-state-icon">
            <Globe size={24} style={{ color: 'var(--text-muted)' }} />
          </div>
          <h2>No status pages</h2>
          <p>People can open a public status page without an account.</p>
          {role !== 'viewer' && (
            <button onClick={() => openSpModal()} style={{ marginTop: '20px' }}>
              <Plus size={16} /> Create status page
            </button>
          )}
        </div>
      ) : (
        <div className="status-page-cards">
          {pages.map(page => (
            <div key={page.id} className="sp-card">
              <div className="sp-card-name">{page.name}</div>
              <div className="sp-card-slug">
                <Globe size={12} />
                /status/{page.slug}
              </div>
              {page.description && (
                <div className="sp-card-desc">{page.description}</div>
              )}

              <StatusPageState page={page} monitors={monitors} onSelect={onOpenMonitor} />

              <div className="sp-url-row">
                <input
                  readOnly
                  aria-label={`Public address of ${page.name}`}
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
                  <IconButton
                    icon={<FileText size={16} />}
                    size="sm"
                    disabled={downloading === page.id}
                    onClick={() => onDownload(`/api/reports/fleet.pdf?hours=720&page=${encodeURIComponent(page.id)}`, page.id)}
                    title="Download PDF of the last 30 days"
                    aria-label={`Download PDF of ${page.name}`}
                  />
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

      {showSpModal && (
        <Dialog guardInput isOpen={showSpModal} onClose={() => setShowSpModal(false)} aria-labelledby="sp-modal-title" className="modal-content" style={{ width: '540px', padding: '24px', borderRadius: '24px', background: 'var(--bg-secondary)', border: '1px solid var(--border)', boxShadow: 'var(--shadow-lg)' }}>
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
              type="text" placeholder="Example: Production Status"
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
                type="text" placeholder="Example: production"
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
              rows={2} placeholder="Text on the status page (optional)"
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
                  No monitors. Add a monitor, or{' '}
                  <button type="button" onClick={onReloadMonitors} style={{ background: 'none', border: 'none', color: 'var(--accent-text)', cursor: 'pointer', textDecoration: 'underline', fontWeight: 600, padding: 0, font: 'inherit' }}>
                    load the list again
                  </button>
                </div>
              ) : monitors.filter(m => (m.name + (m.host || '')).toLowerCase().includes(spSearch.toLowerCase())).length === 0 ? (
                <div style={{ padding: '20px 16px', textAlign: 'center', color: 'var(--text-muted)', fontSize: '12px' }}>
                  No monitor agrees with &quot;{spSearch}&quot;.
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
    </div>
  );
}
