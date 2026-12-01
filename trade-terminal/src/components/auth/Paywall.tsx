// Paywall — shown to an authenticated user whose subscription is NOT
// active (trial ended, cancelled, or never subscribed). Replaces the
// whole dashboard: no data leaks through until they pay. (2026-07-03)
// Only appears when the backend enforces subscriptions; on dev/founder
// boxes (enforcement off) status.active is always true, so this never
// shows and the demo keeps working.

import { useState } from 'react';
import { itb } from '../../lib/itbApi';
import './landing.css';

interface Props {
  plan: string | null;
  expiresAt: string | null;
  onSignOut: () => void;
  onRecheck: () => void;
}

const PLANS = [
  { id: 'monthly', name: 'Monthly', price: '₹199', per: '/month',
    lines: ['Full trading engine + risk locks', 'Strategy Studio', 'AI analyst & nightly journal', 'Any broker, or none (paper)'] },
  { id: 'yearly', name: 'Yearly', price: '₹1,999', per: '/year', hot: true, badge: '2 MONTHS FREE',
    lines: ['Everything in Monthly', 'Priority support', 'Price locked for a year'] },
];

export default function Paywall({ plan, expiresAt, onSignOut, onRecheck }: Props) {
  const [busy, setBusy] = useState('');
  const [msg, setMsg] = useState<string | null>(null);

  const subscribe = async (planId: string) => {
    setBusy(planId); setMsg(null);
    try {
      const r = await itb.post<{ configured?: boolean; shortUrl?: string; message?: string }>(
        '/api/billing/checkout', { plan: planId });
      if (r.shortUrl) {
        window.open(r.shortUrl, '_blank');
        setMsg('Complete payment in the new tab, then click “I’ve paid”.');
      } else {
        setMsg(r.message || 'Online payments aren’t enabled yet — contact support to activate your plan.');
      }
    } catch (e: any) {
      setMsg(e?.message ?? 'Something went wrong — try again.');
    } finally { setBusy(''); }
  };

  const lapsed = plan === 'trial'
    ? 'Your free trial has ended.'
    : plan ? 'Your membership has lapsed.' : 'Choose a plan to get started.';

  return (
    <div className="landing" style={{ display: 'grid', placeItems: 'center' }}>
      <div className="ld-final" style={{ maxWidth: 720, width: '100%', borderRadius: 20, padding: '48px 40px' }}>
        <div style={{ fontSize: 11, letterSpacing: '0.2em', textTransform: 'uppercase', color: '#60A5FA', fontWeight: 700, marginBottom: 12 }}>
          {lapsed}
        </div>
        <h2 style={{ fontStyle: 'normal', fontSize: 30 }}>Unlock Green Book</h2>
        <p style={{ marginBottom: 8 }}>
          Your account and history are safe. Subscribe to switch the engine
          back on — trading, strategies, AI analyst, everything.
        </p>
        {expiresAt && plan && plan !== 'trial' && (
          <p style={{ fontSize: 12, opacity: 0.7 }}>Last active until {new Date(expiresAt).toLocaleDateString()}.</p>
        )}

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16, margin: '28px 0 18px', textAlign: 'left' }}>
          {PLANS.map(p => (
            <div key={p.id} style={{
              position: 'relative', borderRadius: 16, padding: 22,
              background: 'rgba(255,255,255,0.04)',
              border: `1px solid ${p.hot ? '#3B82F6' : 'rgba(148,163,184,0.25)'}`,
            }}>
              {p.badge && (
                <div style={{ position: 'absolute', top: -10, left: 20, fontSize: 9, fontWeight: 800,
                  letterSpacing: '0.06em', color: '#fff', background: 'linear-gradient(135deg,#2563EB,#7C3AED)',
                  borderRadius: 99, padding: '3px 10px' }}>{p.badge}</div>
              )}
              <div style={{ fontSize: 13, fontWeight: 700, color: '#94A3B8' }}>{p.name}</div>
              <div style={{ fontSize: 34, fontWeight: 750, margin: '4px 0 10px' }}>
                {p.price}<span style={{ fontSize: 14, fontWeight: 500, color: '#94A3B8' }}>{p.per}</span>
              </div>
              <ul style={{ margin: '0 0 16px', paddingLeft: 18, fontSize: 12.5, color: '#CBD5E1', display: 'grid', gap: 5 }}>
                {p.lines.map(l => <li key={l}>{l}</li>)}
              </ul>
              <button className="ld-cta" style={{ width: '100%' }}
                disabled={!!busy} onClick={() => subscribe(p.id)}>
                {busy === p.id ? 'Opening…' : `Subscribe ${p.price}`}
              </button>
            </div>
          ))}
        </div>

        <div style={{
          display: 'flex', alignItems: 'flex-start', gap: 10, textAlign: 'left',
          padding: '12px 14px', borderRadius: 12, margin: '2px 0 16px',
          background: 'rgba(16,185,129,0.08)', border: '1px solid rgba(16,185,129,0.25)',
        }}>
          <span style={{ fontSize: 16 }}>🔒</span>
          <div style={{ fontSize: 12, color: '#CBD5E1', lineHeight: 1.55 }}>
            <b style={{ color: '#6EE7B7' }}>Auto-renewing subscription.</b> Payment sets up a secure
            UPI AutoPay / card mandate (via Razorpay) that renews your plan automatically — so the
            engine never switches off and you never lose your history mid-strategy. <b>Cancel anytime</b> from
            Settings; you keep access until the period ends.
          </div>
        </div>

        {msg && <div style={{ fontSize: 12.5, color: '#93C5FD', marginBottom: 12 }}>{msg}</div>}

        <div style={{ display: 'flex', gap: 16, justifyContent: 'center', fontSize: 12 }}>
          <button onClick={onRecheck} style={{ background: 'none', border: 'none', color: '#60A5FA', fontWeight: 600, cursor: 'pointer' }}>
            I’ve paid — refresh
          </button>
          <button onClick={onSignOut} style={{ background: 'none', border: 'none', color: '#94A3B8', cursor: 'pointer' }}>
            Sign out
          </button>
        </div>
      </div>
    </div>
  );
}
