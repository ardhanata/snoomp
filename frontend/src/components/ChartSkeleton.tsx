import { SnoompLoader } from './SnoompLogo';

/* Reserves the chart's height so the detail pane doesn't jump while the chunk loads. */
export const ChartSkeleton = ({ height = 190 }: { height?: number }) => (
  <div style={{ height, display: 'grid', placeItems: 'center' }}>
    <SnoompLoader label="Loading chart…" />
  </div>
);
