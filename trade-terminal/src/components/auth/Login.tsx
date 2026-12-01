import { useState } from 'react';
import { emailLogin, emailRegister } from '../../lib/auth';
import './login.css';


interface LoginProps { onSuccess: () => void; onBack?: () => void; }

export default function Login({ onSuccess, onBack }: LoginProps) {
  // Marketing links live on the Landing page; from the auth view they route
  // back to it (with a hash so the section scrolls into view).
  const goLanding = (hash?: string) => {
    if (hash) window.location.hash = hash;
    onBack?.();
  };
  const [email, setEmail] = useState('');
  const [emailPwd, setEmailPwd] = useState('');
  const [isRegister, setIsRegister] = useState(false);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [risk, setRisk] = useState(false);

  const submit = async () => {
    if (!risk) return;
    setError(''); setLoading(true);
    try {
      if (!email.trim() || !emailPwd) { setError('Enter your email and password'); return; }
      const r = isRegister
        ? await emailRegister(email.trim(), emailPwd)
        : await emailLogin(email.trim(), emailPwd);
      if (r.ok) onSuccess(); else setError(r.msg || 'Failed');
    } finally { setLoading(false); }
  };

  return (
    <div className="login-stage">
      <div className="login-page">
        {/* LEFT: hero */}
        <section className="hero">
          <div className="hero-head">
            <div className="brand">
              <div className="mark" style={{
                display: 'flex', alignItems: 'center', justifyContent: 'center',
                fontWeight: 800, fontSize: 18, color: '#fff',
                background: 'linear-gradient(145deg, #10B981, #059669 55%, #0D9488 130%)', borderRadius: 10,
                width: 36, height: 36,
              }}>G</div>
              <div>
                <div className="name">Green&nbsp;Book</div>
                <div className="sub">Automated trading · any broker</div>
              </div>
            </div>
          </div>

          <div style={{ marginTop: 22 }}>
            <h1 className="headline">Trading on <em>autopilot.</em></h1>
            <p className="dek">A disciplined engine that banks green days, caps red ones, and learns from every trade.</p>
            <ul className="hero-usps">
              <li><span className="u-ic">🛡️</span> Auto-banks green days, caps red — no round-trips</li>
              <li><span className="u-ic">🎓</span> Strategies prove on paper before real money</li>
              <li><span className="u-ic">🤖</span> An AI that journals &amp; tunes itself nightly</li>
            </ul>
          </div>

          <div style={{ flex: 1 }} />

          <div className="hero-foot">
            <div className="pull"><b>"A green day banked beats a bigger maybe."</b></div>
          </div>
        </section>

        {/* RIGHT: auth */}
        <section className="auth">
          <div className="auth-top">
            <a className="help" href="#" style={{ marginLeft: 'auto' }}>
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>
              Need help?
            </a>
          </div>

          <div className="auth-card">
            <div className="welcome-eyebrow">Welcome back</div>
            <h2 className="welcome">Sign in to <em>Green Book.</em></h2>
            <p className="welcome-sub">Self-hosted. Paper first. Your own Samco Trade API key.</p>

            <div className="methods">
              <button className="method-tab active">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-10 6L2 7"/></svg>
                Email
              </button>
              </div>


            {(
              <div className="pane active">
                <div className="field">
                  <label>Email</label>
                  <div className="input-wrap">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-10 6L2 7"/></svg>
                    <input type="email" placeholder="you@example.com" value={email} onChange={e => setEmail(e.target.value)} autoFocus />
                  </div>
                </div>
                <div className="field">
                  <label>Password{isRegister ? ' (8+ characters)' : ''}</label>
                  <div className="input-wrap">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
                    <input type="password" placeholder="••••••••" value={emailPwd} onChange={e => setEmailPwd(e.target.value)} />
                  </div>
                </div>
                {isRegister && (
                  <div style={{ fontSize: 11, color: 'var(--mute)', marginTop: 4 }}>
                    Starts in paper mode — practice money, live prices.
                  </div>
                )}
                <button type="button"
                  onClick={() => { setIsRegister(v => !v); setError(''); }}
                  style={{
                    marginTop: 8, padding: '7px 14px', fontSize: 12, fontWeight: 600,
                    border: '1px solid var(--accent, #DC4D2A)', borderRadius: 99,
                    background: 'transparent', color: 'var(--accent, #DC4D2A)',
                    cursor: 'pointer',
                  }}>
                  {isRegister ? '← Have an account? Sign in' : 'New here? Create an account →'}
                </button>
              </div>
            )}

            {error && <div className="login-error" style={{ marginTop: 8 }}>{error}</div>}

            <label className="risk">
              <input type="checkbox" checked={risk} onChange={e => setRisk(e.target.checked)}/>
              <span>I understand the <a href="#/risk">trading risks</a>. Paper trading by default; real orders need an explicit opt-in.</span>
            </label>

            {(
              <button className={`cta ${loading ? 'loading' : ''}`} onClick={submit} disabled={loading || !risk}>
                {loading && <span className="spinner"/>}
                <span className="label">{loading ? 'Authenticating' : isRegister ? 'Create my account' : 'Sign in'}</span>
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><line x1="5" y1="12" x2="19" y2="12"/><polyline points="12 5 19 12 12 19"/></svg>
              </button>
            )}

            <div className="or-row">Or</div>
            <div className="signup-row">
              Needs a Samco account with Trade API access — see the README for setup.
            </div>
          </div>

          <div className="foot">
            <div className="links">
              <button type="button" className="foot-link" onClick={() => goLanding('how')}>How it works</button>
              <button type="button" className="foot-link" onClick={() => goLanding('brokers')}>Supported brokers</button>
              <a href="#/terms">Terms</a>
              <a href="#/privacy">Privacy</a>
              <a href="#/risk">Risk disclosure</a>
            </div>
            <div className="legal">
              Trade Terminal · Paper-first automated trading software. Not investment
              advice. You trade through your own broker on your own account — broker
              regulatory disclosures apply to your broker. Investments in securities
              markets are subject to market risks; read all documents carefully.
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
