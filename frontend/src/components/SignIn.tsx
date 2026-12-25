import type React from 'react';
import { useState, useEffect } from 'react';
import { Eye, EyeSlash, Moon, Sun } from '@phosphor-icons/react';
import { SnoompLogo } from './SnoompLogo';
import { request } from '../lib/api';
import { API_URL } from '../lib/session';

interface Props {
  theme: string;
  onTheme: (theme: string) => void;
  onSignedIn: (token: string, role: string) => void;
}

/** Sign in, forgot password, and a new password after a reset link or a temporary password. */
export default function SignIn({ theme, onTheme, onSignedIn }: Props) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [authError, setAuthError] = useState('');

  const [authMode, setAuthMode] = useState<'login' | 'forgot' | 'reset'>('login');
  const [loginStatus, setLoginStatus] = useState<'idle' | 'signing-in' | 'failed' | 'success'>('idle');
  const [stripFillIndex, setStripFillIndex] = useState(0);
  const [showPassword, setShowPassword] = useState(false);
  const [showNewPassword, setShowNewPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [capsLockOn, setCapsLockOn] = useState(false);

  const [forgotIdentifier, setForgotIdentifier] = useState('');
  const [forgotSubmitting, setForgotSubmitting] = useState(false);
  const [forgotNotice, setForgotNotice] = useState('');
  const [forgotError, setForgotError] = useState('');

  /** Signed in with a temporary password: the token works only to replace it. */
  const [firstSignIn, setFirstSignIn] = useState<{ token: string; role: string; password: string } | null>(null);
  const [resetToken, setResetToken] = useState('');
  const [resetTokenValid, setResetTokenValid] = useState<boolean | null>(null);
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [resetSubmitting, setResetSubmitting] = useState(false);
  const [resetNotice, setResetNotice] = useState('');
  const [resetError, setResetError] = useState('');

  useEffect(() => {
    if (loginStatus !== 'signing-in') {
      setStripFillIndex(0);
      return;
    }
    const prefersReducedMotion = typeof window !== 'undefined' && window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (prefersReducedMotion) {
      setStripFillIndex(60);
      return;
    }
    const timer = setInterval(() => {
      setStripFillIndex(prev => (prev < 59 ? prev + 1 : prev));
    }, 20);
    return () => clearInterval(timer);
  }, [loginStatus]);

  // Opened from the link in a reset email.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const tokenParam = params.get('token') || params.get('reset_token');
    const isResetPath = window.location.pathname === '/reset-password';
    if (tokenParam || isResetPath) {
      if (tokenParam) {
        setResetToken(tokenParam);
        setAuthMode('reset');
        fetch(`${API_URL}/api/auth/verify-reset-token?token=${encodeURIComponent(tokenParam)}`)
          .then(res => {
            if (!res.ok) {
              setResetError('The reset link is not valid. Request a new link.');
              setResetTokenValid(false);
            } else {
              setResetTokenValid(true);
            }
          })
          .catch(() => {
            setResetTokenValid(true);
          });
      } else {
        setAuthMode('reset');
        setResetError('The reset link is not valid. Request a new link.');
        setResetTokenValid(false);
      }
    }
  }, []);
  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError('');
    setLoginStatus('signing-in');
    try {
      const fd = new URLSearchParams();
      fd.append('username', username);
      fd.append('password', password);
      const res = await fetch(`${API_URL}/api/auth/login`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: fd,
      });
      if (res.ok) {
        const d = await res.json();
        if (d.password_temporary) {
          setFirstSignIn({ token: d.access_token, role: d.role, password });
          setPassword(''); setNewPassword(''); setConfirmPassword(''); setResetError(''); setResetNotice('');
          setLoginStatus('idle');
          setAuthMode('reset');
          return;
        }
        setLoginStatus('success');
        setTimeout(() => {
          onSignedIn(d.access_token, d.role);
        }, 250);
      } else {
        setLoginStatus('failed');
        if (res.status === 429) {
          setAuthError('Too many attempts. Wait 5 minutes, then try again.');
        } else if (res.status === 401) {
          setAuthError('The username or password is not correct. Try again.');
        } else if (res.status === 400) {
          setAuthError('This account is disabled. Speak to an administrator.');
        } else {
          setAuthError('Snoomp cannot connect to the server. Try again.');
        }
      }
    } catch {
      setLoginStatus('failed');
      setAuthError('Snoomp cannot connect to the server. Try again.');
    }
  };

  const handleForgotPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!forgotIdentifier.trim()) return;
    setForgotSubmitting(true);
    setForgotError('');
    setForgotNotice('');
    try {
      const res = await fetch(`${API_URL}/api/auth/forgot-password`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ identifier: forgotIdentifier.trim() }),
      });
      if (res.ok) {
        setForgotNotice('If the account exists, Snoomp sends a reset link to its email address.');
      } else {
        const err = await res.json().catch(() => ({}));
        setForgotError(err.detail || 'The reset link is not sent. Try again.');
      }
    } catch {
      setForgotError('Snoomp cannot connect to the server. Try again.');
    } finally {
      setForgotSubmitting(false);
    }
  };

  const handleResetPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setResetError('');
    setResetNotice('');
    if (!firstSignIn && !resetToken.trim()) {
      setResetError('The reset link is not valid. Request a new link.');
      return;
    }
    if (newPassword.length < 8 || !/[A-Za-z]/.test(newPassword) || !/[0-9]/.test(newPassword)) {
      setResetError('Use 8 or more characters. Include a letter and a number.');
      return;
    }
    if (newPassword !== confirmPassword) {
      setResetError('The two passwords are different.');
      return;
    }
    setResetSubmitting(true);
    if (firstSignIn) {
      try {
        const account = await request({ apiUrl: API_URL, token: firstSignIn.token }, 'PUT', '/auth/me', { password: newPassword, current_password: firstSignIn.password });
        onSignedIn(account.access_token, firstSignIn.role);
      } catch (err: any) {
        setResetError(err.message);
      }
      setResetSubmitting(false);
      return;
    }
    try {
      const res = await fetch(`${API_URL}/api/auth/reset-password`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: resetToken.trim(), new_password: newPassword }),
      });
      if (res.ok) {
        setResetNotice('Password updated');
        window.history.replaceState({}, document.title, window.location.pathname.startsWith('/reset-password') ? '/' : window.location.pathname);
      } else {
        const err = await res.json().catch(() => ({}));
        setResetError(err.detail || 'The password is not changed. Try again.');
      }
    } catch {
      setResetError('Snoomp cannot connect to the server. Try again.');
    } finally {
      setResetSubmitting(false);
    }
  };

  const getStripBlockClass = (idx: number) => {
    // Signed in, or the password is changed: all green
    if (loginStatus === 'success' || (authMode === 'reset' && resetNotice)) {
      return 'signin-strip-block success';
    }
    // Refused: only the last block is red
    if (loginStatus === 'failed' || (authMode === 'reset' && resetTokenValid === false)) {
      if (idx === 59) return 'signin-strip-block failure';
      return 'signin-strip-block';
    }
    if (loginStatus === 'signing-in') {
      if (idx < stripFillIndex) return 'signin-strip-block filling';
      return 'signin-strip-block';
    }
    return 'signin-strip-block';
  };

  return (
    <div className="signin-screen">
      <div className="signin-panel">
      <header className="signin-header">
        <SnoompLogo variant="full" width={200} />
      </header>

      <main className="signin-body">
        <div className="signin-form-col">
          {authMode === 'login' && (
            <>
              <h1 className="signin-heading">Sign in to Snoomp</h1>
              {authError && <div className="signin-alert" role="alert">{authError}</div>}

              <form onSubmit={handleLogin} aria-busy={loginStatus === 'signing-in'}>
                <div className="signin-field-group">
                  <label htmlFor="login-username" className="signin-label">Username</label>
                  <input
                    id="login-username"
                    name="username"
                    autoComplete="username"
                    spellCheck={false}
                    type="text"
                    required
                    className="signin-input"
                    value={username}
                    onChange={e => setUsername(e.target.value)}
                    disabled={loginStatus === 'signing-in'}
                  />
                </div>

                <div className="signin-field-group">
                  <div className="signin-field-header">
                    <label htmlFor="login-password" className="signin-label">Password</label>
                    <button
                      type="button"
                      className="signin-link"
                      onClick={() => {
                        setAuthMode('forgot');
                        setAuthError('');
                        setForgotError('');
                        setForgotNotice('');
                        setLoginStatus('idle');
                      }}
                    >
                      Forgot password?
                    </button>
                  </div>
                  <div className="signin-input-wrapper">
                    <input
                      id="login-password"
                      name="password"
                      autoComplete="current-password"
                      type={showPassword ? 'text' : 'password'}
                      required
                      className="signin-input"
                      value={password}
                      onChange={e => setPassword(e.target.value)}
                      onKeyDown={e => setCapsLockOn(Boolean(e.getModifierState && e.getModifierState('CapsLock')))}
                      onKeyUp={e => setCapsLockOn(Boolean(e.getModifierState && e.getModifierState('CapsLock')))}
                      disabled={loginStatus === 'signing-in'}
                    />
                    <button
                      type="button"
                      className="signin-input-toggle"
                      aria-label={showPassword ? 'Hide password' : 'Show password'}
                      onClick={() => setShowPassword(p => !p)}
                      tabIndex={-1}
                    >
                      {showPassword ? <EyeSlash size={16} /> : <Eye size={16} />}
                    </button>
                  </div>
                  {capsLockOn && <div className="signin-caps-warn">Caps Lock is on</div>}
                </div>

                <button
                  type="submit"
                  className="signin-btn-primary"
                  disabled={loginStatus === 'signing-in'}
                >
                  {loginStatus === 'signing-in' ? 'Signing in…' : 'Sign in'}
                </button>
              </form>
            </>
          )}

          {authMode === 'forgot' && (
            <>
              {forgotNotice ? (
                <>
                  <h1 className="signin-heading">Check your email</h1>
                  <p className="signin-subtext">
                    If the account exists, Snoomp sends a reset link to its email address.
                  </p>
                  <button
                    type="button"
                    className="signin-link"
                    onClick={() => {
                      setAuthMode('login');
                      setForgotNotice('');
                      setForgotError('');
                    }}
                  >
                    Back to sign in
                  </button>
                </>
              ) : (
                <>
                  <h1 className="signin-heading">Reset your password</h1>
                  <p className="signin-subtext">
                    Enter your username or email address.
                  </p>
                  {forgotError && <div className="signin-alert" role="alert">{forgotError}</div>}

                  <form onSubmit={handleForgotPassword}>
                    <div className="signin-field-group">
                      <label htmlFor="forgot-identifier" className="signin-label">Username or email</label>
                      <input
                        id="forgot-identifier"
                        name="identifier"
                        type="text"
                        required
                        className="signin-input"
                        value={forgotIdentifier}
                        onChange={e => setForgotIdentifier(e.target.value)}
                        disabled={forgotSubmitting}
                        autoComplete="username email"
                      />
                    </div>

                    <button
                      type="submit"
                      className="signin-btn-primary"
                      disabled={forgotSubmitting}
                    >
                      {forgotSubmitting ? 'Sending…' : 'Send reset link'}
                    </button>

                    <div style={{ marginTop: '16px', textAlign: 'center' }}>
                      <button
                        type="button"
                        className="signin-link"
                        onClick={() => {
                          setAuthMode('login');
                          setForgotError('');
                          setForgotNotice('');
                        }}
                      >
                        Back to sign in
                      </button>
                    </div>
                  </form>
                </>
              )}
            </>
          )}

          {authMode === 'reset' && (
            <>
              {resetTokenValid === false ? (
                <>
                  <h1 className="signin-heading">This link is not valid</h1>
                  <div className="signin-alert" role="alert">
                    The reset link is not valid. Request a new link.
                  </div>
                  <button
                    type="button"
                    className="signin-btn-primary"
                    onClick={() => {
                      setAuthMode('forgot');
                      setResetError('');
                      setResetTokenValid(null);
                    }}
                  >
                    Request a new link
                  </button>
                  <div style={{ marginTop: '16px', textAlign: 'center' }}>
                    <button
                      type="button"
                      className="signin-link"
                      onClick={() => {
                        setAuthMode('login');
                        setResetError('');
                        setResetTokenValid(null);
                      }}
                    >
                      Back to sign in
                    </button>
                  </div>
                </>
              ) : resetNotice ? (
                <>
                  <h1 className="signin-heading">Password updated</h1>
                  <p className="signin-subtext">Use your new password.</p>
                  <button
                    type="button"
                    className="signin-btn-primary"
                    onClick={() => {
                      setAuthMode('login');
                      setResetNotice('');
                      setResetError('');
                      setNewPassword('');
                      setConfirmPassword('');
                      setResetTokenValid(null);
                    }}
                  >
                    Sign in
                  </button>
                </>
              ) : (
                <>
                  <h1 className="signin-heading">Choose a new password</h1>
                  <p className="signin-subtext">Use 8 or more characters. Include a letter and a number.</p>
                  {resetError && <div className="signin-alert" role="alert">{resetError}</div>}

                  <form onSubmit={handleResetPassword}>
                    <div className="signin-field-group">
                      <label htmlFor="reset-new-password" className="signin-label">New password</label>
                      <div className="signin-input-wrapper">
                        <input
                          id="reset-new-password"
                          name="newPassword"
                          type={showNewPassword ? 'text' : 'password'}
                          required
                          minLength={8}
                          className="signin-input"
                          value={newPassword}
                          onChange={e => setNewPassword(e.target.value)}
                          disabled={resetSubmitting}
                          autoComplete="new-password"
                        />
                        <button
                          type="button"
                          className="signin-input-toggle"
                          aria-label={showNewPassword ? 'Hide password' : 'Show password'}
                          onClick={() => setShowNewPassword(p => !p)}
                          tabIndex={-1}
                        >
                          {showNewPassword ? <EyeSlash size={16} /> : <Eye size={16} />}
                        </button>
                      </div>
                    </div>

                    <div className="signin-field-group">
                      <label htmlFor="reset-confirm-password" className="signin-label">Confirm new password</label>
                      <div className="signin-input-wrapper">
                        <input
                          id="reset-confirm-password"
                          name="confirmPassword"
                          type={showConfirmPassword ? 'text' : 'password'}
                          required
                          minLength={8}
                          className="signin-input"
                          value={confirmPassword}
                          onChange={e => setConfirmPassword(e.target.value)}
                          disabled={resetSubmitting}
                          autoComplete="new-password"
                        />
                        <button
                          type="button"
                          className="signin-input-toggle"
                          aria-label={showConfirmPassword ? 'Hide password' : 'Show password'}
                          onClick={() => setShowConfirmPassword(p => !p)}
                          tabIndex={-1}
                        >
                          {showConfirmPassword ? <EyeSlash size={16} /> : <Eye size={16} />}
                        </button>
                      </div>
                    </div>

                    <button
                      type="submit"
                      className="signin-btn-primary"
                      disabled={resetSubmitting}
                    >
                      {resetSubmitting ? 'Saving…' : 'Save new password'}
                    </button>

                    <div style={{ marginTop: '16px', textAlign: 'center' }}>
                      <button
                        type="button"
                        className="signin-link"
                        onClick={() => {
                          setAuthMode('login');
                          setResetError('');
                          setResetNotice('');
                          setFirstSignIn(null);
                        }}
                      >
                        Cancel
                      </button>
                    </div>
                  </form>
                </>
              )}
            </>
          )}
        </div>
      </main>

      <div className="signin-strip" aria-hidden="true">
        {Array.from({ length: 60 }).map((_, idx) => (
          <div key={idx} className={getStripBlockClass(idx)} />
        ))}
      </div>

      <footer className="signin-footer">
        <span className="signin-version">snoomp v{__APP_VERSION__}</span>
        <button
          type="button"
          className="signin-theme-toggle"
          aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
          onClick={() => onTheme(theme === 'dark' ? 'light' : 'dark')}
        >
          {theme === 'dark' ? <Sun size={20} /> : <Moon size={20} />}
        </button>
      </footer>
      </div>

      {/* data-theme keeps the logo in its dark-background colours */}
      <div className="signin-art" data-theme="dark" aria-hidden="true">
        <SnoompLogo width={1000} />
      </div>
    </div>
  );
}
