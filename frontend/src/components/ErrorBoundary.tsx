import React from 'react';

interface Props {
  children: React.ReactNode;
  resetKey?: string;
  inline?: boolean;
}

interface State {
  error: Error | null;
  info: React.ErrorInfo | null;
  copied: boolean;
}

/**
 * Catches render-phase errors so a crash shows something actionable instead of
 * a black page.
 *
 * This exists because a stale deployed bundle threw `flatMap is not a function`
 * during render, React unmounted the whole tree, and the only evidence was a
 * console stack trace behind a blank screen. Any future render crash should
 * name itself and say what to do next.
 */
export default class ErrorBoundary extends React.Component<Props, State> {
  state: State = { error: null, info: null, copied: false };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo) {
    this.setState({ info });
    console.error('Snoomp crashed during render:', error, info.componentStack);
  }

  componentDidUpdate(prevProps: Props) {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ error: null, info: null, copied: false });
    }
  }

  private reset = () => {
    this.setState({ error: null, info: null, copied: false });
  };

  private details(): string {
    const { error, info } = this.state;
    return [
      `Snoomp ${__APP_BUILD__ ?? 'unknown build'}`,
      `${new Date().toISOString()}  ${navigator.userAgent}`,
      `${location.href}`,
      '',
      `${error?.name}: ${error?.message}`,
      error?.stack ?? '',
      info?.componentStack ?? '',
    ].join('\n');
  }

  private copy = async () => {
    const text = this.details();
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const el = document.createElement('textarea');
        el.value = text;
        el.style.position = 'fixed';
        el.style.top = '-9999px';
        document.body.appendChild(el);
        el.select();
        document.execCommand('copy');
        document.body.removeChild(el);
      }
      this.setState({ copied: true });
      setTimeout(() => this.setState({ copied: false }), 2500);
    } catch {
      /* clipboard unavailable — the details are on screen to copy by hand */
    }
  };

  render() {
    const { error, copied } = this.state;
    const { inline } = this.props;
    if (!error) return this.props.children;

    return (
      <div
        role="alert"
        style={{
          minHeight: inline ? '360px' : '100vh',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          padding: '24px',
          background: inline ? 'transparent' : 'var(--bg-void, #0c0d12)',
          color: 'var(--text-primary, #f4f5fb)',
          fontFamily: "'Plus Jakarta Sans', system-ui, sans-serif",
        }}
      >
        <div
          style={{
            maxWidth: '640px',
            width: '100%',
            background: 'var(--bg-elevated, #181a24)',
            border: '1px solid var(--border, rgba(var(--overlay-rgb), 0.12))',
            borderRadius: '16px',
            padding: '28px 32px',
          }}
        >
          <h1 style={{ margin: 0, fontSize: '20px', fontWeight: 700 }}>
            {inline ? 'This view stopped rendering' : 'Snoomp stopped rendering'}
          </h1>

          <p style={{ margin: '8px 0 0', fontSize: '14px', color: 'var(--text-secondary, #8b92aa)' }}>
            The page has an error. The checks on the server continue.
          </p>

          <p style={{ margin: '12px 0 0', fontSize: '14px', color: 'var(--text-secondary, #8b92aa)' }}>
            Try again or reload the page. If the error stays, copy the details and send them to your Snoomp administrator.
          </p>

          <div style={{ display: 'flex', gap: '12px', marginTop: '20px', flexWrap: 'wrap' }}>
            <button type="button" className="btn-primary" onClick={this.reset}>
              Try again
            </button>
            <button type="button" className="secondary" onClick={() => window.location.reload()}>
              Reload Snoomp
            </button>
            <button type="button" className="secondary" onClick={this.copy}>
              {copied ? 'Details copied' : 'Copy details'}
            </button>
          </div>

          <details style={{ marginTop: '16px' }}>
            <summary style={{ cursor: 'pointer', fontSize: '12px', color: 'var(--text-secondary, #8b92aa)' }}>
              Technical details
            </summary>
            <pre
              style={{
                margin: '8px 0 0',
                padding: '12px 16px',
                maxHeight: '220px',
                overflow: 'auto',
                background: 'var(--bg-void, #08090d)',
                border: '1px solid var(--border, rgba(var(--overlay-rgb), 0.12))',
                borderRadius: '8px',
                fontFamily: 'var(--font-mono, monospace)',
                fontSize: '12px',
                color: 'var(--color-down, #f85149)',
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-word',
              }}
            >
              {this.details()}
            </pre>
          </details>

          <span role="status" aria-live="polite" className="sr-only">
            {copied ? 'Error details copied' : ''}
          </span>
        </div>
      </div>
    );
  }
}
