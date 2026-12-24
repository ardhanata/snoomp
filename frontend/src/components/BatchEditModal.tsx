import React, { useEffect, useState } from 'react';
import { X, Stack, Tag, Clock, Power, ArrowsClockwise } from '@phosphor-icons/react';
import Dialog from './Dialog';
import IconButton from './IconButton';

interface BatchEditModalProps {
  isOpen: boolean;
  onClose: () => void;
  selectedCount: number;
  selectedMonitors?: any[];
  existingTags: string[];
  onApplyBatch: (data: {
    tagAction: 'add' | 'replace' | 'remove' | 'keep';
    tagsStr: string;
    checkInterval: number | null;
    enabledState: 'enable' | 'disable' | 'keep';
  }) => void | Promise<void>;
}

import { normalizeTags, normalizeTag, tagEquals, tagIncludes } from '../utils/tags';

const ENV_KEYWORDS = ['prod', 'production', 'staging', 'stag', 'dev', 'development', 'test', 'uat'];
const isEnvTag = (t: string) => ENV_KEYWORDS.includes(t.toLowerCase());

export const BatchEditModal: React.FC<BatchEditModalProps> = ({
  isOpen,
  onClose,
  selectedCount,
  selectedMonitors = [],
  existingTags = [],
  onApplyBatch,
}) => {
  const [tagAction, setTagAction] = useState<'add' | 'replace' | 'remove' | 'keep'>('keep');
  const [tagsStr, setTagsStr] = useState('');
  const [checkInterval, setCheckInterval] = useState<number | ''>('');
  const [enabledState, setEnabledState] = useState<'enable' | 'disable' | 'keep'>('keep');

  const assignedTagsList = React.useMemo(() => {
    const map = new Map<string, number>();
    selectedMonitors.forEach(m => {
      const tags = normalizeTags(m.tags);
      tags.forEach(t => map.set(t, (map.get(t) || 0) + 1));
    });
    return Array.from(map.entries()).map(([name, count]) => ({ name, count }));
  }, [selectedMonitors]);

  const envTagOptions = ['prod', 'staging', 'dev'];
  const groupTagOptions = normalizeTags(existingTags.filter(t => !isEnvTag(t)));

  const toggleTagInInput = (tag: string) => {
    if (tagAction === 'keep') setTagAction('add');
    const norm = normalizeTag(tag);
    const currentTags = normalizeTags(tagsStr);
    const exists = currentTags.some(t => tagEquals(t, norm));
    let nextTags: string[];
    if (exists) {
      nextTags = currentTags.filter(t => !tagEquals(t, norm));
    } else {
      nextTags = [...currentTags, norm];
    }
    setTagsStr(nextTags.join(', '));
  };

  const toggleRemoveTag = (tagName: string) => {
    const norm = normalizeTag(tagName);
    if (tagAction !== 'remove') {
      setTagAction('remove');
      setTagsStr(norm);
    } else {
      const currentTags = normalizeTags(tagsStr);
      const exists = currentTags.some(t => tagEquals(t, norm));
      let nextTags: string[];
      if (exists) {
        nextTags = currentTags.filter(t => !tagEquals(t, norm));
        if (nextTags.length === 0) setTagAction('keep');
      } else {
        nextTags = [...currentTags, norm];
      }
      setTagsStr(nextTags.join(', '));
    }
  };

  const [isSubmitting, setIsSubmitting] = useState(false);

  // The dialog stays mounted, so the last batch would otherwise be filled in for the next one.
  useEffect(() => {
    if (!isOpen) return;
    setTagAction('keep');
    setTagsStr('');
    setCheckInterval('');
    setEnabledState('keep');
  }, [isOpen]);

  // "Replace all" without tags would strip every tag from the selected monitors.
  const hasChanges = (tagAction !== 'keep' && normalizeTags(tagsStr).length > 0)
    || checkInterval !== '' || enabledState !== 'keep';

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsSubmitting(true);
    try {
      await onApplyBatch({
        tagAction,
        tagsStr,
        checkInterval: checkInterval === '' ? null : Number(checkInterval),
        enabledState,
      });
    } finally {
      setIsSubmitting(false);
      onClose();
    }
  };

  return (
    <Dialog
      guardInput
      isOpen={isOpen}
      onClose={onClose}
      aria-labelledby="batch-modal-title"
      className="batch-edit-modal-dialog"
      style={{
        padding: 0,
        margin: 'auto',
        background: 'transparent',
        border: 'none',
        maxWidth: '540px',
        width: '100%',
      }}
    >
      <div style={{ width: '100%', padding: '24px', background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: 'var(--radius-md)' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '20px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
            <div style={{ padding: '8px', borderRadius: 'var(--radius-md)', background: 'var(--accent-dim)', color: 'var(--accent-text)' }}>
              <Stack size={20} />
            </div>
            <div>
              <h3 id="batch-modal-title" style={{ margin: 0, fontSize: '20px', fontWeight: 700, color: 'var(--text-primary)' }}>
                Batch Edit ({selectedCount} Monitors)
              </h3>
              <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
                Apply bulk modifications to {selectedCount} selected targets
              </span>
            </div>
          </div>
          <IconButton 
            icon={<X size={16} />}
            variant="neutral"
            size="sm"
            onClick={onClose} 
            title="Close batch edit modal"
            aria-label="Close batch edit modal"
          />
        </div>

          <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            
            {assignedTagsList.length > 0 && (
              <div style={{ background: 'rgba(var(--overlay-rgb), 0.03)', padding: '12px 12px', borderRadius: '8px', border: '1px solid var(--border)' }}>
                <div style={{ fontSize: '12px', fontWeight: 700, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '8px' }}>
                  Currently Assigned Tags across {selectedCount} Monitors
                </div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
                  {assignedTagsList.map(({ name, count }) => {
                    const isMarkedForRemove = tagAction === 'remove' && tagIncludes(normalizeTags(tagsStr), name);
                    return (
                      <span
                        key={name}
                        style={{
                          fontSize: '12px',
                          padding: '4px 8px 4px 12px',
                          borderRadius: '8px',
                          background: isMarkedForRemove ? 'rgba(var(--down-rgb), 0.15)' : 'var(--bg-elevated)',
                          border: `1px solid ${isMarkedForRemove ? 'rgba(var(--down-rgb), 0.4)' : 'var(--border)'}`,
                          color: isMarkedForRemove ? 'var(--color-down)' : 'var(--text-primary)',
                          display: 'inline-flex',
                          alignItems: 'center',
                          gap: '8px',
                          textDecoration: isMarkedForRemove ? 'line-through' : 'none'
                        }}
                      >
                        <span>{name}</span>
                        <span style={{ opacity: 0.6, fontSize: '12px', fontFamily: 'var(--font-mono)' }}>({count})</span>
                        <button
                          type="button"
                          onClick={() => toggleRemoveTag(name)}
                          title={`Remove tag "${name}" from selected monitors`}
                          style={{
                            background: 'transparent',
                            border: 'none',
                            color: isMarkedForRemove ? 'var(--color-down)' : 'var(--text-muted)',
                            cursor: 'pointer',
                            padding: '4px',
                            borderRadius: '4px',
                            display: 'inline-flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                            lineHeight: 1
                          }}
                        >
                          <X size={12} />
                        </button>
                      </span>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Tag Modification */}
            <div role="group" aria-labelledby="batch-tag-mod" style={{ background: 'var(--bg-void)', padding: '16px', borderRadius: '12px', border: '1px solid var(--border)' }}>
              <div id="batch-tag-mod" style={{ fontSize: '12px', fontWeight: 700, color: 'var(--text-primary)', display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '8px' }}>
                <Tag size={16} color="var(--accent-text)" /> Tags Modification
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: '8px', marginBottom: '12px' }}>
                <button
                  type="button"
                  onClick={() => { setTagAction('keep'); setTagsStr(''); }}
                  style={{ fontSize: '12px', padding: '8px 4px', borderRadius: '8px', background: tagAction === 'keep' ? 'var(--accent-dim)' : 'transparent', border: `1px solid ${tagAction === 'keep' ? 'var(--accent)' : 'var(--border)'}`, color: tagAction === 'keep' ? 'var(--accent-text)' : 'var(--text-muted)', cursor: 'pointer', textAlign: 'center' }}
                >
                  Unchanged
                </button>
                <button
                  type="button"
                  onClick={() => setTagAction('add')}
                  style={{ fontSize: '12px', padding: '8px 4px', borderRadius: '8px', background: tagAction === 'add' ? 'var(--accent-dim)' : 'transparent', border: `1px solid ${tagAction === 'add' ? 'var(--accent)' : 'var(--border)'}`, color: tagAction === 'add' ? 'var(--accent-text)' : 'var(--text-muted)', cursor: 'pointer', textAlign: 'center' }}
                >
                  + Append
                </button>
                <button
                  type="button"
                  onClick={() => setTagAction('replace')}
                  style={{ fontSize: '12px', padding: '8px 4px', borderRadius: '8px', background: tagAction === 'replace' ? 'var(--accent-dim)' : 'transparent', border: `1px solid ${tagAction === 'replace' ? 'var(--accent)' : 'var(--border)'}`, color: tagAction === 'replace' ? 'var(--accent-text)' : 'var(--text-muted)', cursor: 'pointer', textAlign: 'center' }}
                >
                  Replace All
                </button>
                <button
                  type="button"
                  onClick={() => setTagAction('remove')}
                  style={{ fontSize: '12px', padding: '8px 4px', borderRadius: '8px', background: tagAction === 'remove' ? 'rgba(var(--down-rgb), 0.15)' : 'transparent', border: `1px solid ${tagAction === 'remove' ? 'rgba(var(--down-rgb), 0.4)' : 'var(--border)'}`, color: tagAction === 'remove' ? 'var(--color-down)' : 'var(--text-muted)', cursor: 'pointer', textAlign: 'center' }}
                >
                  - Remove
                </button>
              </div>

              {tagAction !== 'keep' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '12px', marginTop: '12px' }}>
                  {/* Section 1: Environment Tags */}
                  <div>
                    <div style={{ fontSize: '12px', fontWeight: 700, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '4px' }}>
                      Section 1: Environment Tags
                    </div>
                    <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
                      {envTagOptions.map(env => {
                        const isSelected = tagIncludes(normalizeTags(tagsStr), env);
                        return (
                          <button
                            key={env}
                            type="button"
                            onClick={() => toggleTagInInput(env)}
                            style={{
                              fontSize: '12px',
                              fontWeight: 600,
                              padding: '4px 12px',
                              borderRadius: '8px',
                              border: `1px solid ${isSelected ? 'var(--accent)' : 'var(--border)'}`,
                              background: isSelected ? 'var(--accent-dim)' : 'var(--bg-elevated)',
                              color: isSelected ? 'var(--accent-text)' : 'var(--text-secondary)',
                              cursor: 'pointer'
                            }}
                          >
                            {isSelected ? `✓ ${env}` : `+ ${env}`}
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  {/* Section 2: System / Application Group Tags */}
                  {groupTagOptions.length > 0 && (
                    <div>
                      <div style={{ fontSize: '12px', fontWeight: 700, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '4px' }}>
                        Section 2: System / Application Group Tags
                      </div>
                      <div style={{ display: 'flex', gap: '4px', flexWrap: 'wrap', maxHeight: '80px', overflowY: 'auto' }}>
                        {groupTagOptions.map(grp => {
                          const isSelected = tagIncludes(normalizeTags(tagsStr), grp);
                          return (
                            <button
                              key={grp}
                              type="button"
                              onClick={() => toggleTagInInput(grp)}
                              style={{
                                fontSize: '12px',
                                padding: '4px 8px',
                                borderRadius: '4px',
                                border: `1px solid ${isSelected ? 'var(--accent)' : 'var(--border)'}`,
                                background: isSelected ? 'var(--accent-dim)' : 'rgba(var(--overlay-rgb), 0.04)',
                                color: isSelected ? 'var(--accent-text)' : 'var(--text-muted)',
                                cursor: 'pointer'
                              }}
                            >
                              {isSelected ? `✓ ${grp}` : grp}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )}

                  {/* Modifiable Tag Input */}
                  <div>
                    <label htmlFor="batch-tags-input" style={{ display: 'block', fontSize: '12px', fontWeight: 700, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: '4px' }}>
                      Modifiable Tag Input
                    </label>
                    <input
                      id="batch-tags-input"
                      type="text"
                      placeholder={tagAction === 'add' ? 'Tags to append (e.g. prod, SOA)' : tagAction === 'remove' ? 'Tags to remove (e.g. stag, dev)' : 'New tag list (e.g. prod, Server)'}
                      value={tagsStr}
                      onChange={e => setTagsStr(e.target.value)}
                      style={{ width: '100%', padding: '8px 12px', background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '8px', color: 'var(--text-primary)', fontSize: '12px' }}
                    />
                  </div>
                </div>
              )}
            </div>

            {/* Check Interval */}
            <div style={{ background: 'var(--bg-void)', padding: '16px', borderRadius: '12px', border: '1px solid var(--border)' }}>
              <label htmlFor="batch-interval-input" style={{ fontSize: '12px', fontWeight: 700, color: 'var(--text-primary)', display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '8px' }}>
                <Clock size={16} color="var(--accent-text)" /> Check Interval (seconds)
              </label>
              <input
                id="batch-interval-input"
                type="number"
                min="10"
                max="86400"
                placeholder="Leave blank to keep unchanged"
                value={checkInterval}
                onChange={e => setCheckInterval(e.target.value === '' ? '' : Number(e.target.value))}
                style={{ width: '100%', padding: '8px 12px', background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: '8px', color: 'var(--text-primary)', fontSize: '12px' }}
              />
            </div>

            {/* Enabled / Disabled State */}
            <div role="group" aria-labelledby="batch-active-status" style={{ background: 'var(--bg-void)', padding: '16px', borderRadius: '12px', border: '1px solid var(--border)' }}>
              <div id="batch-active-status" style={{ fontSize: '12px', fontWeight: 700, color: 'var(--text-primary)', display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '8px' }}>
                <Power size={16} color="var(--accent-text)" /> Active Status
              </div>
              <div style={{ display: 'flex', gap: '8px' }}>
                <button
                  type="button"
                  onClick={() => setEnabledState('keep')}
                  style={{ flex: 1, fontSize: '12px', padding: '8px', borderRadius: '8px', background: enabledState === 'keep' ? 'var(--accent-dim)' : 'transparent', border: `1px solid ${enabledState === 'keep' ? 'var(--accent)' : 'var(--border)'}`, color: enabledState === 'keep' ? 'var(--accent-text)' : 'var(--text-muted)', cursor: 'pointer' }}
                >
                  Keep State
                </button>
                <button
                  type="button"
                  onClick={() => setEnabledState('enable')}
                  style={{ flex: 1, fontSize: '12px', padding: '8px', borderRadius: '8px', background: enabledState === 'enable' ? 'rgba(var(--up-rgb), 0.15)' : 'transparent', border: `1px solid ${enabledState === 'enable' ? 'var(--color-up)' : 'var(--border)'}`, color: enabledState === 'enable' ? 'var(--color-up)' : 'var(--text-muted)', cursor: 'pointer' }}
                >
                  Enable All
                </button>
                <button
                  type="button"
                  onClick={() => setEnabledState('disable')}
                  style={{ flex: 1, fontSize: '12px', padding: '8px', borderRadius: '8px', background: enabledState === 'disable' ? 'rgba(var(--down-rgb), 0.15)' : 'transparent', border: `1px solid ${enabledState === 'disable' ? 'var(--color-down)' : 'var(--border)'}`, color: enabledState === 'disable' ? 'var(--color-down)' : 'var(--text-muted)', cursor: 'pointer' }}
                >
                  Disable All
                </button>
              </div>
            </div>

            {/* Modal Actions */}
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '12px', marginTop: '12px' }}>
              <button type="button" className="secondary" onClick={onClose} style={{ padding: '8px 16px', fontSize: '12px' }}>
                Cancel
              </button>
              <button type="submit" disabled={isSubmitting || !hasChanges} style={{ padding: '8px 16px', fontSize: '12px', fontWeight: 700, background: 'var(--accent)', color: '#fff', border: 'none', borderRadius: '8px', cursor: isSubmitting || !hasChanges ? 'not-allowed' : 'pointer', opacity: isSubmitting || !hasChanges ? 0.6 : 1 }}>
                {isSubmitting ? (
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                    <ArrowsClockwise size={16} className="spin" /> Applying…
                  </span>
                ) : (
                  'Apply Batch Updates'
                )}
              </button>
            </div>

          </form>

        </div>
    </Dialog>
  );
};

export default BatchEditModal;
