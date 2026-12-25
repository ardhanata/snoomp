import React, { useState } from 'react';
import {
  Pulse,
  Globe,
  Lock,
  ShieldCheck,
  HardDrives,
  DownloadSimple,
  CaretDown,
  CaretUp,
  Info,
  Radio
} from '@phosphor-icons/react';
import { plural } from '../utils/plural';
import { formatDate } from '../utils/time';

interface HttpTimingData {
  dns_ms: number;
  tcp_ms: number;
  tls_ms: number;
  ttfb_ms: number;
  transfer_ms: number;
  total_ms: number;
  bottleneck: string;
  bottleneck_pct?: number;
}

interface Certificate {
  subject: string;
  issuer: string;
  expires_at: string;
}

interface HttpLatencyProfilerProps {
  monitor: {
    type?: string;
    response_time_ms?: number | null;
    status?: string;
    host?: string;
    port?: number | null;
    path?: string | null;
    config_json?: any;
    metrics?: any;
  };
}

export const HttpLatencyProfiler: React.FC<HttpLatencyProfilerProps> = ({ monitor }) => {
  const [showAnatomy, setShowAnatomy] = useState(false);
  const [hoveredPhase, setHoveredPhase] = useState<string | null>(null);

  const totalTime = monitor.response_time_ms && monitor.response_time_ms > 0 ? monitor.response_time_ms : 0;
  const timing: HttpTimingData | undefined = monitor.metrics?.timing;
  const certificate: Certificate | undefined = monitor.metrics?.certificate;
  const scheme = (monitor.config_json?.scheme || 'http').toLowerCase();
  const redirectedTo: string | undefined = monitor.metrics?.redirected_to;
  const sslDays: number | undefined = monitor.metrics?.ssl_expiry_days;
  const statusCode: number | undefined = monitor.metrics?.status_code;
  if (!timing || timing.dns_ms === undefined) return null;

  const phases = [
    {
      id: 'dns',
      name: 'DNS Lookup',
      ms: timing.dns_ms,
      color: '#38bdf8',
      icon: Globe,
      desc: 'Find the IP address'
    },
    {
      id: 'tcp',
      name: 'TCP Connect',
      ms: timing.tcp_ms,
      color: '#818cf8',
      icon: Radio,
      desc: 'Connect to the server'
    },
    ...(timing.tls_ms > 0 ? [{
      id: 'tls',
      name: 'TLS Handshake',
      ms: timing.tls_ms,
      color: '#a855f7',
      icon: Lock,
      desc: 'Start the encryption'
    }] : []),
    {
      id: 'ttfb',
      name: 'Server',
      ms: timing.ttfb_ms,
      color: '#f59e0b',
      icon: HardDrives,
      desc: 'Wait for the server'
    },
    {
      id: 'transfer',
      name: 'Download',
      ms: timing.transfer_ms,
      color: 'var(--up)',
      icon: DownloadSimple,
      desc: 'Get the content'
    }
  ];

  const sumMs = phases.reduce((acc, p) => acc + p.ms, 0) || 1;
  const slowest = phases.reduce((a, b) => (b.ms > a.ms ? b : a));

  return (
    <div
      style={{
        marginTop: '16px',
        background: 'var(--bg-elevated)',
        border: `1px solid ${totalTime >= 1000 ? 'var(--color-warning)' : 'var(--border)'}`,
        borderRadius: 'var(--radius-md)',
        padding: '16px 16px',
        boxShadow: 'var(--shadow-sm)',
        transition: 'border-color 0.2s ease'
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px', marginBottom: '12px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <div
            style={{
              width: '28px',
              height: '28px',
              borderRadius: '8px',
              background: 'var(--accent-dim)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              color: 'var(--accent-text)'
            }}
          >
            <Pulse size={16} />
          </div>
          <div>
            <div style={{ fontSize: '14px', fontWeight: 700, color: 'var(--text-primary)', letterSpacing: '0.02em', display: 'flex', alignItems: 'center', gap: '8px' }}>
              Time of each step
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <span
            style={{
              fontSize: '14px',
              fontWeight: 700,
              fontFamily: 'var(--font-mono)',
              color: totalTime >= 1000 ? 'var(--color-warning)' : 'var(--text-primary)'
            }}
          >
            {totalTime.toFixed(1)} ms
          </span>
        </div>
      </div>

      <div style={{ marginBottom: '12px' }}>
        <div
          style={{
            height: '16px',
            width: '100%',
            borderRadius: '4px',
            overflow: 'hidden',
            display: 'flex',
            background: 'var(--bg-void)',
            border: '1px solid var(--border)'
          }}
        >
          {phases.map((p) => {
            const pct = Math.max(2, (p.ms / sumMs) * 100);
            const isHovered = hoveredPhase === p.id;
            return (
              <div
                key={p.id}
                onMouseEnter={() => setHoveredPhase(p.id)}
                onMouseLeave={() => setHoveredPhase(null)}
                style={{
                  width: `${pct}%`,
                  height: '100%',
                  background: p.color,
                  opacity: hoveredPhase ? (isHovered ? 1 : 0.4) : 0.9,
                  transition: 'opacity 0.2s, transform 0.2s',
                  }}
                title={`${p.name}: ${p.ms.toFixed(1)} ms (${pct.toFixed(1)}%)`}
              />
            );
          })}
        </div>

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '12px', marginTop: '8px' }}>
          {phases.map((p) => (
            <div
              key={p.id}
              onMouseEnter={() => setHoveredPhase(p.id)}
              onMouseLeave={() => setHoveredPhase(null)}
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: '4px',
                fontSize: '12px',
                cursor: 'pointer',
                opacity: hoveredPhase ? (hoveredPhase === p.id ? 1 : 0.5) : 1
              }}
            >
              <div style={{ width: '8px', height: '8px', borderRadius: '2px', background: p.color }} />
              <span style={{ color: 'var(--text-muted)' }}>{p.name}:</span>
              <span style={{ fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--text-primary)' }}>
                {p.ms.toFixed(1)}ms
              </span>
            </div>
          ))}
        </div>
      </div>

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: `repeat(auto-fit, minmax(130px, 1fr))`,
          gap: '8px',
          marginBottom: '12px'
        }}
      >
        {phases.map((p) => {
          const pct = Math.round((p.ms / sumMs) * 100);
          const isHighest = p.id === slowest.id;
          const isHovered = hoveredPhase === p.id;

          return (
            <div
              key={p.id}
              onMouseEnter={() => setHoveredPhase(p.id)}
              onMouseLeave={() => setHoveredPhase(null)}
              style={{
                background: isHovered ? 'var(--bg-elevated)' : 'var(--bg-secondary)',
                border: `1px solid ${isHighest ? p.color : (isHovered ? 'var(--border-focus)' : 'var(--border)')}`,
                borderRadius: '8px',
                padding: '8px 12px',
                position: 'relative',
                transition: 'all 0.15s ease',
                cursor: 'pointer'
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '4px' }}>
                <span style={{ fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: '4px' }}>
                  <p.icon size={12} style={{ color: p.color }} />
                  {p.name}
                </span>
                <span style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--text-primary)', fontWeight: 700 }}>
                  {pct}%
                </span>
              </div>

              <div style={{ fontSize: '14px', fontWeight: 700, fontFamily: 'var(--font-mono)', color: 'var(--text-primary)' }}>
                {p.ms.toFixed(1)} <span style={{ fontSize: '12px', fontWeight: 400, color: 'var(--text-muted)' }}>ms</span>
              </div>

              <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                {p.desc}
              </div>
            </div>
          );
        })}
      </div>

      <div style={{ borderTop: '1px solid var(--border)', paddingTop: '8px' }}>
        <button
          type="button"
          onClick={() => setShowAnatomy(!showAnatomy)}
          style={{
            width: '100%',
            background: 'transparent',
            border: 'none',
            padding: '8px 4px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            cursor: 'pointer',
            color: 'var(--accent-text)',
            fontSize: '12px',
            fontWeight: 600
          }}
        >
          <span style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Info size={16} />
            {showAnatomy ? 'Hide details' : 'Show details'}
          </span>
          {showAnatomy ? <CaretUp size={16} /> : <CaretDown size={16} />}
        </button>

        {showAnatomy && (
          <div
            style={{
              marginTop: '8px',
              padding: '16px',
              background: 'var(--bg-void)',
              borderRadius: '8px',
              border: '1px solid var(--border)'
            }}
          >
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '12px' }}>
              <div className="http-fact">
                <h3><ShieldCheck size={16} aria-hidden="true" />Certificate</h3>
                {certificate ? (
                  <>
                    <p>{certificate.subject}</p>
                    <p className={sslDays !== undefined && sslDays <= 30 ? 'tone-warn' : undefined}>
                      Expires {formatDate(certificate.expires_at)}{sslDays !== undefined ? ` (${plural(sslDays, 'day')} left)` : ''}
                    </p>
                    <p>Issued by {certificate.issuer}</p>
                    {monitor.config_json?.ignore_tls ? <p>This monitor ignores certificate errors, so Snoomp does not warn before the certificate expires.</p> : null}
                  </>
                ) : monitor.metrics?.valid_ssl === false ? <p className="tone-down">Not valid</p>
                  : scheme === 'https' ? <p>No data yet.</p>
                    : <p>This monitor uses http. To check the certificate, set the scheme to https.</p>}
              </div>
              <div className="http-fact">
                <h3>Response</h3>
                {statusCode ? <p>Status code {statusCode}</p> : <p>No response</p>}
                {redirectedTo ? <p>Redirected to {redirectedTo}</p> : null}
              </div>
            </div>

          </div>
        )}
      </div>
    </div>
  );
};
