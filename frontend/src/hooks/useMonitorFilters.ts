import { useCallback, useMemo, useState } from 'react';
import { isSiteTag, normalizeTags, tagEquals, tagIncludes } from '../utils/tags';

export const STATUS_FILTERS = ['up', 'down', 'warn'] as const;
export type StatusFilter = typeof STATUS_FILTERS[number] | null;
export type GroupBy = 'none' | 'tags' | 'type';

const ENVIRONMENTS = ['prod', 'production', 'staging', 'stag', 'dev', 'development', 'test', 'uat'];
const SAME_ENVIRONMENT = [['staging', 'stag'], ['prod', 'production'], ['dev', 'development']];

const isEnvironment = (tag: string) => ENVIRONMENTS.includes(tag.toLowerCase());

function matchesEnvironment(tag: string, wanted: string): boolean {
  const [a, b] = [tag.toLowerCase(), wanted.toLowerCase()];
  return a === b || SAME_ENVIRONMENT.some(names => names.includes(a) && names.includes(b));
}

/** The button of the status strip that a monitor belongs to. */
function statusBucket(monitor: any): StatusFilter {
  switch (monitor.enabled ? (monitor.status || '').toLowerCase() : '') {
    case 'up': return 'up';
    case 'warning':
    case 'degraded':
    case 'critical': return 'warn';
    case 'down': return 'down';
    default: return null;
  }
}

/** Search, filters and grouping of the list of monitors. They start from the address of the page. */
export function useMonitorFilters(monitors: any[]) {
  const [first] = useState(() => new URLSearchParams(window.location.search));
  const [searchTerm, setSearchTerm] = useState(first.get('q') || '');
  const [selectedGroupTag, setSelectedGroupTag] = useState<string | null>(first.get('group'));
  const [selectedEnvTag, setSelectedEnvTag] = useState<string | null>(first.get('env'));
  const [selectedSiteTag, setSelectedSiteTag] = useState<string | null>(first.get('site'));
  const [statusFilter, setStatusFilter] = useState<StatusFilter>(() => STATUS_FILTERS.find(s => s === first.get('status')) ?? null);
  const [groupBy, setGroupBy] = useState<GroupBy>(
    (first.get('groupBy') as GroupBy) || (localStorage.getItem('snoomp_group_by') as GroupBy) || 'none');

  const { allTags, groupTags, envTags, filteredMonitors, sidebarCounts } = useMemo(() => {
    const all = normalizeTags(monitors.map(m => normalizeTags(m?.tags)).flat());
    const search = searchTerm.toLowerCase();
    const tagFiltered = monitors.filter(m => {
      const tags = normalizeTags(m.tags);
      return (m.name?.toLowerCase().includes(search) || m.host?.toLowerCase().includes(search))
        && (!selectedGroupTag || tags.some((t: string) => tagEquals(t, selectedGroupTag)))
        && (!selectedEnvTag || tags.some((t: string) => matchesEnvironment(t, selectedEnvTag)))
        && (!selectedSiteTag || tagIncludes(tags, selectedSiteTag));
    });
    const counts = { all: tagFiltered.length, up: 0, down: 0, warn: 0 };
    for (const m of tagFiltered) {
      const bucket = statusBucket(m);
      if (bucket) counts[bucket]++;
    }
    return {
      allTags: all,
      groupTags: all.filter(t => !isEnvironment(t) && !isSiteTag(t)),
      envTags: normalizeTags(['prod', 'staging', 'dev', ...all.filter(isEnvironment)]),
      filteredMonitors: statusFilter ? tagFiltered.filter(m => statusBucket(m) === statusFilter) : tagFiltered,
      sidebarCounts: counts,
    };
  }, [monitors, searchTerm, selectedGroupTag, selectedEnvTag, selectedSiteTag, statusFilter]);

  const activeFilterCount = [selectedGroupTag, selectedEnvTag, selectedSiteTag, statusFilter].filter(Boolean).length;

  const clearAllFilters = useCallback(() => {
    setSearchTerm('');
    setSelectedGroupTag(null);
    setSelectedEnvTag(null);
    setSelectedSiteTag(null);
    setStatusFilter(null);
  }, []);

  const syncFromUrl = useCallback((params: URLSearchParams) => {
    setSearchTerm(params.get('q') || '');
    setSelectedGroupTag(params.get('group'));
    setSelectedEnvTag(params.get('env'));
    setSelectedSiteTag(params.get('site'));
    setStatusFilter(STATUS_FILTERS.find(s => s === params.get('status')) ?? null);
    setGroupBy((params.get('groupBy') as GroupBy) || (localStorage.getItem('snoomp_group_by') as GroupBy) || 'none');
  }, []);

  return {
    searchTerm, setSearchTerm, selectedGroupTag, setSelectedGroupTag, selectedEnvTag, setSelectedEnvTag,
    selectedSiteTag, setSelectedSiteTag, statusFilter, setStatusFilter, groupBy, setGroupBy,
    allTags, groupTags, envTags, filteredMonitors, sidebarCounts,
    activeFilterCount, isListFiltered: Boolean(searchTerm || activeFilterCount), clearAllFilters, syncFromUrl,
  };
}

export type MonitorFilters = ReturnType<typeof useMonitorFilters>;
