import { formatDateTime, formatMoment, formatTime, formatTimeWithSeconds } from '../utils/time';
import React, { useMemo } from 'react';
import { ResponsiveContainer, AreaChart, Area, XAxis, YAxis, Tooltip, CartesianGrid } from 'recharts';

// Keep all recharts imports in lazy-loaded chart modules so the ~110KB gzipped
// library stays out of the initial entry chunk.

const CHART_HEIGHT = 190;

const TOOLTIP_STYLE = {
  background: 'var(--bg-elevated)',
  border: '1px solid var(--border)',
  borderRadius: '8px',
  color: 'var(--text-primary)',
  fontSize: '12px',
};

const AXIS_TICK = { fill: 'var(--text-muted)' };

interface ResourceHistoryChartProps {
  metricsHistory: any[];
  resourceHours: number;
}

function ResourceHistoryChartImpl({ metricsHistory, resourceHours }: ResourceHistoryChartProps) {
  const data = useMemo(
    () => metricsHistory.map((m: any) => ({
      timestamp: new Date(m.checked_at).getTime(),
      cpu: m.cpu_percent != null ? Math.max(0, m.cpu_percent) : null,
      mem: m.mem_percent != null ? Math.max(0, m.mem_percent) : null,
      disk: m.disk_percent != null ? Math.max(0, m.disk_percent) : null,
    })),
    [metricsHistory]
  );

  // Recompute on each render so the window tracks now; clamp to lastTs for clock drift.
  const lastTs = data.length > 0 ? data[data.length - 1].timestamp : 0;
  const now = Math.max(Date.now(), lastTs);

  return (
    <ResponsiveContainer width="100%" height={CHART_HEIGHT}>
      <AreaChart data={data}>
        <defs>
          <linearGradient id="gCpu" x1="0" y1="0" x2="0" y2="1"><stop offset="5%" stopColor="var(--c1)" stopOpacity={0.25} /><stop offset="95%" stopColor="var(--c1)" stopOpacity={0} /></linearGradient>
          <linearGradient id="gMem" x1="0" y1="0" x2="0" y2="1"><stop offset="5%" stopColor="var(--c2)" stopOpacity={0.25} /><stop offset="95%" stopColor="var(--c2)" stopOpacity={0} /></linearGradient>
          <linearGradient id="gDisk" x1="0" y1="0" x2="0" y2="1"><stop offset="5%" stopColor="var(--c3)" stopOpacity={0.25} /><stop offset="95%" stopColor="var(--c3)" stopOpacity={0} /></linearGradient>
        </defs>
        <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
        <XAxis
          dataKey="timestamp"
          type="number"
          domain={[now - resourceHours * 3600 * 1000, now]}
          stroke="var(--text-muted)"
          fontSize={10}
          tick={AXIS_TICK}
          interval="preserveStartEnd"
          minTickGap={45}
          tickFormatter={(ts: number) => {
            const d = new Date(ts);
            return resourceHours > 24
              ? formatMoment(d)
              : formatTime(d);
          }}
        />
        <YAxis stroke="var(--text-muted)" fontSize={10} unit="%" domain={[0, 100]} tick={AXIS_TICK} />
        <Tooltip
          labelFormatter={(ts: any) => formatDateTime(Number(ts))}
          contentStyle={TOOLTIP_STYLE}
        />
        <Area type="monotone" dataKey="cpu" name="CPU" stroke="var(--c1)" fill="url(#gCpu)" strokeWidth={1.5} dot={false} isAnimationActive={false} />
        <Area type="monotone" dataKey="mem" name="Memory" stroke="var(--c2)" fill="url(#gMem)" strokeWidth={1.5} dot={false} isAnimationActive={false} />
        <Area type="monotone" dataKey="disk" name="Disk" stroke="var(--c3)" fill="url(#gDisk)" strokeWidth={1.5} dot={false} isAnimationActive={false} />
      </AreaChart>
    </ResponsiveContainer>
  );
}

export const ResourceHistoryChart = React.memo(ResourceHistoryChartImpl);

// Variants render in mutually exclusive branches, but SVG gradient IDs are
// document-global so each keeps a distinct ID.
const LATENCY_VARIANTS = {
  database: { gradientId: 'gLatency', stopOpacity: 0.25, strokeWidth: 1.5, withSeconds: false, clampZero: true },
  standard: { gradientId: 'gLat', stopOpacity: 0.3, strokeWidth: 2, withSeconds: true, clampZero: false },
};

interface LatencyChartProps {
  heartbeats: any[];
  variant: keyof typeof LATENCY_VARIANTS;
}

function LatencyChartImpl({ heartbeats, variant }: LatencyChartProps) {
  const v = LATENCY_VARIANTS[variant];

  const data = useMemo(
    () => heartbeats.map((h: any) => ({
      time: (v.withSeconds ? formatTimeWithSeconds : formatTime)(h.checked_at),
      latency: v.clampZero ? (h.response_time_ms || 0) : h.response_time_ms,
    })),
    [heartbeats, v]
  );

  return (
    <ResponsiveContainer width="100%" height={CHART_HEIGHT}>
      <AreaChart data={data}>
        <defs>
          <linearGradient id={v.gradientId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%" stopColor="var(--accent)" stopOpacity={v.stopOpacity} />
            <stop offset="95%" stopColor="var(--accent)" stopOpacity={0} />
          </linearGradient>
        </defs>
        <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
        <XAxis dataKey="time" stroke="var(--text-muted)" fontSize={10} tick={AXIS_TICK} interval="preserveStartEnd" minTickGap={40} />
        <YAxis
          stroke="var(--text-muted)"
          fontSize={10}
          unit="ms"
          tick={AXIS_TICK}
          {...(v.clampZero ? { domain: [0, 'auto'] as [number, string] } : {})}
        />
        <Tooltip contentStyle={TOOLTIP_STYLE} />
        <Area
          type="monotone"
          dataKey="latency"
          name="Latency"
          stroke="var(--accent)"
          fill={`url(#${v.gradientId})`}
          strokeWidth={v.strokeWidth}
          dot={false}
          isAnimationActive={false}
        />
      </AreaChart>
    </ResponsiveContainer>
  );
}

export const LatencyChart = React.memo(LatencyChartImpl);
