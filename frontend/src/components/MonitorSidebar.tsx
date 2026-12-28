import { useState, useCallback } from 'react';
import { CaretDown, CheckSquare, MagnifyingGlass, PencilSimple, Plus, Power, Trash } from '@phosphor-icons/react';
import { TagChip } from './TagChip';
import MonitorRow from './MonitorRow';
import { normalizeTags, SITE_TAGS } from '../utils/tags';
import type { InstanceSettings } from '../lib/settings';
import { STATUS_FILTERS } from '../hooks/useMonitorFilters';
import type { MonitorFilters } from '../hooks/useMonitorFilters';
import type { MonitorActions } from '../hooks/useMonitorActions';

interface Props {
  role: string | null;
  isOpen: boolean;
  onAdd: () => void;
  onEditSelected: () => void;
  monitorCount: number;
  filters: MonitorFilters;
  actions: MonitorActions;
  openId: string | null;
  onOpen: (monitor: any) => void;
  isLight: boolean;
  settings: InstanceSettings;
  version: { current: string; latest: string; hasUpdate: boolean };
  onShowUpdate: () => void;
}

/** The list of monitors with its search, filters and groups, and the selection of several monitors. */
export default function MonitorSidebar({
  role, isOpen, onAdd, onEditSelected, filters, actions, openId, onOpen, isLight, settings, version, onShowUpdate,
}: Props) {
  const {
    searchTerm, setSearchTerm, selectedGroupTag, setSelectedGroupTag, selectedEnvTag, setSelectedEnvTag, selectedSiteTag, setSelectedSiteTag,
    statusFilter, setStatusFilter, groupBy, setGroupBy, groupTags, envTags, filteredMonitors, sidebarCounts,
    activeFilterCount, isListFiltered, clearAllFilters,
  } = filters;
  const { selected, selectedMonitorIds, setSelectedMonitorIds, isBatchMode, setIsBatchMode, toggleSelected, deleteSelected } = actions;
  const { hasUpdate } = version;
  const [collapsedGroups, setCollapsedGroups] = useState<string[]>([]);
  const [filtersOpen, setFiltersOpen] = useState(() => {
    try {
      return localStorage.getItem('snoomp_filters_open') !== 'false';
    } catch {
      return true;
    }
  });
  const allShownSelected = filteredMonitors.length > 0 && filteredMonitors.every((m: any) => selectedMonitorIds.includes(m.id));

  const toggleFilters = () => {
    const next = !filtersOpen;
    try {
      localStorage.setItem('snoomp_filters_open', String(next));
    } catch {
      // Storage may be unavailable in restricted contexts.
    }
    setFiltersOpen(next);
  };

  // The same function on each render, so that a row draws itself again only when its monitor changes.
  const toggleSelect = useCallback((id: string) => {
    setSelectedMonitorIds(ids => ids.includes(id) ? ids.filter(other => other !== id) : [...ids, id]);
  }, [setSelectedMonitorIds]);

  return (
    <aside
      id="sidebar-nav"
      className={`sidebar ${isOpen ? 'is-open' : ''}`}
      aria-label="Monitors"
    >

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
            onClick={onAdd}
          >
            <Plus size={16} /> Add monitor
          </button>
        </div>
      )}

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

      <div className="sidebar-status-filter-grid" role="group" aria-label="Filter by status">
        <button
          type="button"
          className={`sidebar-status-btn ${!statusFilter ? 'active' : ''}`}
          aria-pressed={!statusFilter}
          onClick={() => setStatusFilter(null)}
        >
          <span className="sidebar-status-count all">{sidebarCounts.all}</span>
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

      <div style={{ padding: '0 var(--sidebar-gutter)', marginBottom: '8px' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '6px', minWidth: 0 }}>
          <button
            type="button"
            className="sidebar-disclosure"
            aria-expanded={filtersOpen}
            aria-controls="sidebar-filter-panel"
            onClick={toggleFilters}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '6px',
              width: 'auto',
              background: 'transparent',
              border: 'none',
              color: 'var(--text)',
              fontSize: '14px',
              fontWeight: 500,
              cursor: 'pointer',
              padding: '4px 0',
              flexShrink: 0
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
              <span style={{ fontSize: '12px', background: 'var(--panel2)', color: 'var(--accent-text)', padding: '0 6px', borderRadius: '12px', fontWeight: 600 }}>
                {activeFilterCount}
              </span>
            )}
          </button>

          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', minWidth: 0, flexShrink: 1 }}>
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
                try {
                  localStorage.setItem('snoomp_group_by', val);
                } catch {
                  // Storage may be unavailable in restricted contexts.
                }
              }}
              style={{
                width: 'auto',
                minWidth: '72px',
                maxWidth: '96px',
                minHeight: '32px',
                padding: '4px 24px 4px 8px',
                fontSize: '12px',
                borderRadius: '8px',
                background: 'var(--panel)',
                border: '1px solid var(--field)',
                color: 'var(--text)'
              }}
            >
              <option value="none">None</option>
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
                    isLight={isLight}
                    tagColorsMap={settings.appearance?.tag_colors}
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
                    isLight={isLight}
                    tagColorsMap={settings.appearance?.tag_colors}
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
                    isLight={isLight}
                    tagColorsMap={settings.appearance?.tag_colors}
                    selected={selectedSiteTag === tag}
                    onClick={() => setSelectedSiteTag(selectedSiteTag === tag ? null : tag)}
                  />
                ))}
              </div>
            </div>
          </div>
        )}
      </div>

      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '0 var(--sidebar-gutter)', minHeight: '28px' }}>
        <span style={{ fontSize: '12px', color: 'var(--muted)' }}>
          {filteredMonitors.length} {filteredMonitors.length === 1 ? 'monitor' : 'monitors'}
        </span>
        {role !== 'viewer' && filteredMonitors.length > 0 && (
          <button
            type="button"
            className="secondary"
            aria-pressed={isBatchMode}
            title={isBatchMode ? 'Stop selecting' : 'Select monitors to edit, pause or delete'}
            onClick={() => { setIsBatchMode(!isBatchMode); setSelectedMonitorIds([]); }}
            style={{ fontSize: '12px', padding: '4px 8px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
          >
            <CheckSquare size={16} aria-hidden="true" /> {isBatchMode ? 'Cancel' : 'Select'}
          </button>
        )}
      </div>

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
                onClick={onEditSelected}
                style={{ fontSize: '12px', padding: '8px 8px', background: 'var(--accent-dim)', color: 'var(--accent-text)', border: '1px solid var(--accent-glow)', borderRadius: '8px', fontWeight: 600, cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '4px' }}
              >
                <PencilSimple size={16} aria-hidden="true" /> Edit
              </button>
              <button
                type="button"
                onClick={toggleSelected}
                style={{ fontSize: '12px', padding: '8px 8px', background: 'var(--surface-raised)', color: 'var(--text-primary)', border: '1px solid var(--border)', borderRadius: '8px', fontWeight: 600, cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '4px' }}
              >
                <Power size={16} aria-hidden="true" /> {selected.every(m => m.enabled) ? 'Pause' : 'Enable'}
              </button>
              <button
                type="button"
                onClick={deleteSelected}
                style={{ fontSize: '12px', padding: '8px 8px', background: 'var(--color-down-glow)', color: 'var(--color-down)', border: '1px solid var(--border)', borderRadius: '8px', fontWeight: 600, cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '4px' }}
              >
                <Trash size={16} aria-hidden="true" /> Delete
              </button>
            </div>
          )}
        </div>
      )}

      <div className="sidebar-list">
        {(() => {
          if (filteredMonitors.length === 0) {
            return (
              <div style={{ padding: '20px', textAlign: 'center', color: 'var(--text-muted)', fontSize: '12px', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '8px' }}>
                <span>No monitors match these filters.</span>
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

          const renderMonitorItem = (m: any) => {
            const isActive = openId === m.id;
            const isSelected = selectedMonitorIds.includes(m.id);
            return (
              <MonitorRow
                key={m.id}
                monitor={m}
                isActive={isActive}
                isBatchMode={isBatchMode}
                isSelected={isSelected}
                slaConfig={settings.sla}
                onSelect={onOpen}
                onToggleSelect={toggleSelect}
              />
            );
          };

          if (groupBy === 'none') {
            return filteredMonitors.map(renderMonitorItem);
          }

          const groups = new Map<string, any[]>();
          filteredMonitors.forEach(m => {
            let groupKey = 'UNGROUPED';
            if (groupBy === 'tags') {
              const norm = normalizeTags(m.tags);
              groupKey = norm.length > 0 ? norm[0] : 'UNGROUPED';
            } else if (groupBy === 'type') {
              groupKey = m.type ? m.type.toUpperCase() : 'UNKNOWN';
            }

            const bucket = groups.get(groupKey);
            if (bucket) {
              bucket.push(m);
            } else {
              groups.set(groupKey, [m]);
            }
          });

          const toggleGroup = (groupName: string) => {
            setCollapsedGroups(prev =>
              prev.includes(groupName)
                ? prev.filter(g => g !== groupName)
                : [...prev, groupName]
            );
          };

          return Array.from(groups.keys()).sort((a, b) => {
            if (a === 'UNGROUPED') return 1;
            if (b === 'UNGROUPED') return -1;
            return a.localeCompare(b);
          }).map(groupName => {
            const isCollapsed = collapsedGroups.includes(groupName);
            const groupMonitors = groups.get(groupName) ?? [];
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

      <div style={{ padding: '12px 16px', borderTop: '1px solid var(--border)', fontSize: '12px', color: 'var(--text-muted)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginTop: 'auto' }}>
        <span>Snoomp</span>
        <button
          type="button"
          onClick={onShowUpdate}
          title={hasUpdate ? `Update available: v${version.latest} (open details)` : 'Check for updates'}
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
          <span>{version.current}</span>
          {hasUpdate && <span style={{ fontSize: '12px', opacity: 0.9 }}>• Update</span>}
        </button>
      </div>
    </aside>
  );
}
