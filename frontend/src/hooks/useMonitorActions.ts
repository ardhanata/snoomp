import { useRef, useState } from 'react';
import { confirmAction } from '../components/ConfirmDialog';
import { API_URL, authHeaders, jsonHeaders, reportRefusal } from '../lib/session';
import type { Session } from '../lib/session';
import { plural } from '../utils/plural';
import { mergeTags, normalizeTag, normalizeTags, removeTags, tagEquals, tagIncludes } from '../utils/tags';

export interface BatchEdit {
  tagAction: 'add' | 'replace' | 'remove' | 'keep';
  tagsStr: string;
  checkInterval: number | null;
  enabledState: 'enable' | 'disable' | 'keep';
}

interface Data {
  monitors: any[];
  setMonitors: (change: (list: any[]) => any[]) => void;
  refresh: () => Promise<void>;
  refreshStats: () => void;
  refreshStatusPages: () => void;
  /** Names of the status pages that show any of these monitors. */
  pagesWith: (ids: string[]) => string[];
}

const targetUrl = (id: string) => `${API_URL}/api/targets/${encodeURIComponent(id)}`;

/** Everything that changes monitors: one at a time, several selected ones, or all with a tag. */
export function useMonitorActions(session: Session, { monitors, setMonitors, refresh, refreshStats, refreshStatusPages, pagesWith }: Data) {
  const { token, signOut, toast } = session;
  const [isBatchMode, setIsBatchMode] = useState(false);
  const [selectedMonitorIds, setSelectedMonitorIds] = useState<string[]>([]);

  /** Monitors with a pause or resume that the server did not answer yet. */
  const toggling = useRef(new Set<string>());

  const put = (m: any) => fetch(targetUrl(m.id), { method: 'PUT', headers: jsonHeaders(token), body: JSON.stringify(m) });

  const onPagesText = (ids: string[]) => {
    const names = pagesWith(ids);
    return names.length ? ` It also goes away from ${plural(names.length, 'status page')}: ${names.join(', ')}.` : '';
  };

  /** True when the server accepted it. */
  const save = async (data: any, editing: any): Promise<boolean> => {
    try {
      const res = await fetch(editing ? targetUrl(editing.id) : `${API_URL}/api/targets`, {
        method: editing ? 'PUT' : 'POST', headers: jsonHeaders(token), body: JSON.stringify(data),
      });
      if (res.ok) { refresh(); refreshStats(); return true; }
      await reportRefusal(res, 'The monitor is not saved.', session);
    } catch { toast('The monitor is not saved.', 'error'); }
    return false;
  };

  // The page changes before the server answers, so a failed request must undo it.
  const toggle = async (m: any) => {
    // A second click before the answer would send the opposite request, and the two can arrive in any order.
    if (toggling.current.has(m.id)) return;
    toggling.current.add(m.id);
    const { name, type, host, port, path, check_interval, enabled, tags, config_json } = m;
    const show = (value: boolean) => setMonitors(list => list.map(x => x.id === m.id ? { ...x, enabled: value } : x));
    show(!enabled);
    try {
      const res = await put({ id: m.id, name, type, host, port, path, check_interval, enabled: !enabled, tags, config_json });
      if (res.ok) { refresh(); refreshStats(); return; }
      show(enabled);
      await reportRefusal(res, 'The monitor is not saved.', session);
    } catch {
      show(enabled);
      toast('The monitor is not saved.', 'error');
      // The server can have the change although its answer did not arrive.
      refresh();
    } finally {
      toggling.current.delete(m.id);
    }
  };

  const checkNow = async (id: string) => {
    try {
      const res = await fetch(`${targetUrl(id)}/refresh`, { method: 'POST', headers: authHeaders(token) });
      if (res.ok) toast('The check starts soon.');
      else toast('The check did not start. Try again.', 'error');
    } catch { toast('Snoomp cannot connect to the server. Try again.', 'error'); }
  };

  /** True when the monitor is deleted. */
  const remove = async (id: string): Promise<boolean> => {
    const name = monitors.find(m => m.id === id)?.name ?? 'this monitor';
    if (!(await confirmAction({
      title: `Delete "${name}"?`,
      body: `Snoomp stops the checks. You cannot open the history again.${onPagesText([id])}`,
      action: 'Delete monitor',
    }))) return false;
    try {
      const res = await fetch(targetUrl(id), { method: 'DELETE', headers: authHeaders(token) });
      if (res.ok) {
        setMonitors(list => list.filter(m => m.id !== id));
        refreshStats();
        refreshStatusPages();
        return true;
      }
      await reportRefusal(res, 'The monitor is not deleted.', session);
    } catch { toast('The monitor is not deleted.', 'error'); }
    return false;
  };

  // The list is changed before the server answers, so a refused request must undo it.
  const finishBatch = async (requests: Promise<Response>[], action: string) => {
    const results = await Promise.allSettled(requests);
    if (results.some(r => r.status === 'fulfilled' && r.value.status === 401)) { signOut(); return; }
    const failed = results.filter(r => r.status === 'rejected' || !r.value.ok).length;
    if (failed > 0) {
      toast(`Could not ${action} ${failed} of ${plural(results.length, 'monitor')}.`, 'error');
      await refresh();
    }
  };

  const changeAll = async (affected: any[], change: (m: any) => any) => {
    const changed = new Map(affected.map(m => [m.id, change(m)]));
    setMonitors(list => list.map(m => changed.has(m.id) ? { ...m, ...changed.get(m.id) } : m));
    await finishBatch(affected.map(m => put({ ...m, ...changed.get(m.id) })), 'update');
  };

  const renameTag = async (oldTag: string, newTag: string) => {
    if (!oldTag || !newTag || tagEquals(oldTag, newTag)) return;
    const renamed = normalizeTag(newTag);
    await changeAll(monitors.filter(m => tagIncludes(m.tags, normalizeTag(oldTag))), m => ({
      tags: normalizeTags(normalizeTags(m.tags).map((t: string) => tagEquals(t, oldTag) ? renamed : t)),
    }));
  };

  const deleteTag = async (tag: string) => {
    const target = normalizeTag(tag);
    await changeAll(monitors.filter(m => tagIncludes(m.tags, target)), m => ({ tags: removeTags(m.tags, [target]) }));
  };

  const selected = monitors.filter(m => selectedMonitorIds.includes(m.id));

  const editSelected = async (edit: BatchEdit) => {
    if (!selected.length) return;
    const entered = normalizeTags(edit.tagsStr);
    await changeAll(selected, m => {
      const tags = normalizeTags(m.tags);
      return {
        tags: edit.tagAction === 'add' ? mergeTags(tags, entered) : edit.tagAction === 'replace' ? entered
          : edit.tagAction === 'remove' ? removeTags(tags, entered) : tags,
        check_interval: edit.checkInterval ?? m.check_interval,
        enabled: edit.enabledState === 'keep' ? m.enabled : edit.enabledState === 'enable',
      };
    });
    setSelectedMonitorIds([]);
    setIsBatchMode(false);
  };

  const toggleSelected = async () => {
    const enabled = !selected.every(m => m.enabled);
    await changeAll(selected, () => ({ enabled }));
  };

  const deleteSelected = async () => {
    if (!selected.length) return;
    const ids = selected.map(m => m.id);
    const names = selected.map(m => m.name);
    if (!(await confirmAction({
      title: `Delete ${plural(ids.length, 'monitor')}?`,
      body: `${names.slice(0, 5).join(', ')}${names.length > 5 ? ` and ${names.length - 5} more` : ''}. You cannot open their history again.${onPagesText(ids)}`,
      action: `Delete ${plural(ids.length, 'monitor')}`,
    }))) return;
    setMonitors(list => list.filter(m => !ids.includes(m.id)));
    setSelectedMonitorIds([]);
    await finishBatch(ids.map(id => fetch(targetUrl(id), { method: 'DELETE', headers: authHeaders(token) })), 'delete');
    refreshStatusPages();
  };

  return {
    save, toggle, checkNow, remove, renameTag, deleteTag, editSelected, toggleSelected, deleteSelected,
    selected, selectedMonitorIds, setSelectedMonitorIds, isBatchMode, setIsBatchMode,
  };
}

export type MonitorActions = ReturnType<typeof useMonitorActions>;
