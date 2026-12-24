import React from 'react';

/** A percentage with a bar. A value that was not reported reads "No data", not 0%. */
export const Meter: React.FC<{ label: string; value: number | null | undefined; children?: React.ReactNode }> = ({ label, value, children }) => {
  const known = value !== null && value !== undefined;
  const pct = known ? Math.min(100, Math.max(0, value)) : 0;
  return (
    <>
      {children}
      <div
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={known ? Math.round(pct) : undefined}
        aria-valuetext={known ? undefined : 'No data'}
        style={{ flex: 1, height: '8px', background: 'var(--track)', borderRadius: '4px', overflow: 'hidden' }}
      >
        <div style={{ width: `${pct}%`, height: '100%', backgroundColor: pct >= 90 ? 'var(--down)' : pct >= 80 ? 'var(--warn)' : 'var(--bar)', transition: 'width 0.2s ease' }} />
      </div>
    </>
  );
};

export const percentText = (value: number | null | undefined) => (value === null || value === undefined ? 'No data' : `${Math.round(value)}%`);

export const ResourceMeter: React.FC<{ name: string; note?: string | null; value: number | null | undefined }> = ({ name, note, value }) => (
  <div>
    <Meter label={`${name} usage`} value={value}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: '8px' }}>
        <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px' }}>
          <span style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text)' }}>{name}</span>
          {note ? <span style={{ fontSize: '12px', color: 'var(--muted)' }}>{note}</span> : null}
        </div>
        <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 600, color: value === null || value === undefined ? 'var(--muted)' : 'var(--text)', fontVariantNumeric: 'tabular-nums' }}>
          {percentText(value)}
        </span>
      </div>
    </Meter>
  </div>
);
