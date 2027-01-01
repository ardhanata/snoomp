import React, { useState } from 'react';
import {
  ShieldCheck,
  CaretDown,
  CaretUp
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
      name: 'DNS lookup',
      ms: timing.dns_ms,
      desc: 'Find the IP address'
    },
    {
      id: 'tcp',
      name: 'TCP connect',
      ms: timing.tcp_ms,
      desc: 'Connect to the server'
    },
    ...(timing.tls_ms > 0 ? [{
      id: 'tls',
      name: 'TLS handshake',
      ms: timing.tls_ms,
      desc: 'Start the encryption'
    }] : []),
    {
      id: 'ttfb',
      name: 'Server',
      ms: timing.ttfb_ms,
      desc: 'Wait for the server'
    },
    {
      id: 'transfer',
      name: 'Download',
      ms: timing.transfer_ms,
      desc: 'Get the content'
    }
  ];

  const slowest = phases.reduce((a, b) => (b.ms > a.ms ? b : a));

  return (
    <div style={{ marginTop: '24px' }}>
      <div className="section-title" style={{ alignItems: 'baseline' }}>
        <h2 style={{ fontSize: 'inherit', margin: 0, fontWeight: 'inherit' }}>Time of each step</h2>
        <span style={{ color: totalTime >= 1000 ? 'var(--color-warning)' : 'var(--text-primary)', fontVariantNumeric: 'tabular-nums' }}>{totalTime.toFixed(0)} ms in total</span>
      </div>
      <dl className="http-steps">
        {phases.map(p => (
          <div key={p.id} className={p.id === slowest.id ? 'is-slowest' : undefined} title={p.desc}>
            <dt>{p.name}</dt>
            <dd className="http-step-bar" aria-hidden="true"><i style={{ width: `${Math.max(1, (slowest.ms > 0 ? p.ms / slowest.ms : 0) * 100)}%` }} /></dd>
            <dd>{p.ms < 10 ? p.ms.toFixed(1) : p.ms.toFixed(0)} ms</dd>
          </div>
        ))}
      </dl>

      <div>
        <button
          type="button"
          onClick={() => setShowAnatomy(!showAnatomy)}
          style={{
            width: '100%',
            background: 'transparent',
            border: 'none',
            padding: '8px 0',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'flex-start',
            gap: '4px',
            cursor: 'pointer',
            color: 'var(--accent-text)',
            fontSize: '12px',
            fontWeight: 600
          }}
        >
          <span style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            {showAnatomy ? 'Hide details' : 'Show details'}
          </span>
          {showAnatomy ? <CaretUp size={16} /> : <CaretDown size={16} />}
        </button>

        {showAnatomy && (
          <div
            style={{
              marginTop: '8px'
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
