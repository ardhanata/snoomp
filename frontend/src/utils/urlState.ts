import { useSyncExternalStore } from 'react';

/**
 * State kept in the address bar, so that Back, reload and shared links lead to the same place.
 *
 * `history.pushState` does not fire an event, hence the one here.
 */
const CHANGED = 'snoomp:url';

const subscribe = (notify: () => void) => {
  window.addEventListener('popstate', notify);
  window.addEventListener(CHANGED, notify);
  return () => {
    window.removeEventListener('popstate', notify);
    window.removeEventListener(CHANGED, notify);
  };
};

/** The value of a query parameter, or the fallback if it is absent. */
export const useUrlParam = (key: string, fallback: string) =>
  useSyncExternalStore(subscribe, () => new URLSearchParams(window.location.search).get(key) ?? fallback);

/**
 * Change query parameters; null removes one. Each call is a step for the Back button, unless
 * `replace` is set.
 */
export function setUrlParams(changes: Record<string, string | null>, replace = false) {
  const url = new URL(window.location.href);
  for (const [key, value] of Object.entries(changes)) {
    if (value === null) url.searchParams.delete(key);
    else url.searchParams.set(key, value);
  }
  if (url.href === window.location.href) return;
  window.history[replace ? 'replaceState' : 'pushState']({}, '', url);
  window.dispatchEvent(new Event(CHANGED));
}

/** Parameters that only mean something on the Incidents page. */
export const INCIDENT_PARAMS = ['incTab', 'incPeriod', 'incKind', 'incState', 'incCause', 'incMonitor', 'incSearch', 'incPlan'];

/** Parameters that only mean something on the HCP page. */
export const HCP_PARAMS = ['hcp', 'hcpMode', 'hcpList', 'hcpTenant', 'hcpTab', 'hcpHours'];
