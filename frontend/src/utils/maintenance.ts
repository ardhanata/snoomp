export interface MaintenanceTime { id: number; reason: string; starts_at: string; ends_at: string }

/** The planned work on this monitor at this moment. The server sends current and coming work with each monitor. */
export const maintenanceNow = (monitor: any): MaintenanceTime | null => {
  const planned: MaintenanceTime[] = monitor?.maintenance ?? [];
  if (!planned.length || !monitor.enabled) return null;
  const now = Date.now();
  return planned.find(m => new Date(m.starts_at).getTime() <= now && now < new Date(m.ends_at).getTime()) ?? null;
};

/** The same monitor with the status that the pages show: work on it is not a problem. */
export const withMaintenance = (monitor: any) => (maintenanceNow(monitor) ? { ...monitor, status: 'maintenance' } : monitor);
