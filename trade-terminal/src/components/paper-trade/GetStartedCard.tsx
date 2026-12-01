// GetStartedCard — first-run guide. The product's core promise: paper
import { userKey } from '../../lib/userStorage';
// trading works with ZERO setup (no broker, no AI key, no config). So
// this card LEADS with "you're already trading" and presents broker /
// AI / limits as OPTIONAL level-ups — never blockers, never nags.
// (Reframed 2026-07-03 after "users without a trading account should still
// be able to paper trade".)

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import AccountSettingsModal from './AccountSettingsModal';

// A FUNCTION, not a const (2026-08-03): userKey() must be evaluated at CALL
// time. As a module-level constant it resolved once at import, so switching
// accounts without a full page reload would keep writing the old account's key.
const DISMISS_KEY = () => userKey('tt.getstarted.dismissed');

interface Props {
  hasTrades: boolean;
  onOpenGoalSettings: () => void;
  goalConfigured: boolean;
}

export default function GetStartedCard({ hasTrades, onOpenGoalSettings, goalConfigured }: Props) {
  const [dismissed, setDismissed] = useState(() => localStorage.getItem(DISMISS_KEY()) === '1');
  const [brokerOk, setBrokerOk] = useState(false);
  const [aiOk, setAiOk] = useState(false);
  const [accountOpen, setAccountOpen] = useState(false);

  useEffect(() => {
    if (dismissed) return;
    Promise.all([
      itb.get<{ connected: boolean }>('/api/account/broker').catch(() => null),
      itb.get<{ connected: boolean; managedActive?: boolean }>('/api/account/llm').catch(() => null),
    ]).then(([b, l]) => {
      setBrokerOk(!!b?.connected);
      setAiOk(!!(l?.connected || l?.managedActive));
    });
  }, [dismissed, accountOpen]);

  if (dismissed) return null;

  // Optional level-ups — none of these block paper trading.
  const options = [
    { done: brokerOk, label: 'Connect a broker',
      hint: "Optional. Use your own account's live prices, and get ready for live trading later. No broker? You don't need one to paper trade.",
      action: () => setAccountOpen(true), cta: brokerOk ? 'Connected' : 'Connect' },
    { done: aiOk, label: 'Add your AI',
      hint: 'Optional. Plug in your own AI key (or Managed AI) for sharper trade reviews and a nightly journal. Works on the built-in model otherwise.',
      action: () => setAccountOpen(true), cta: aiOk ? 'Added' : 'Set up' },
    { done: goalConfigured, label: 'Set your limits',
      hint: 'Recommended. "Bank the day at ₹X. Stop me at −₹Y." The engine enforces both every few seconds — no emotions.',
      action: onOpenGoalSettings, cta: goalConfigured ? 'Set' : 'Set limits' },
  ];

  return (
    <>
      <div style={{
        margin: '0 0 16px', padding: '16px 18px', borderRadius: 14,
        border: '1px solid color-mix(in oklab, var(--accent) 30%, var(--line))',
        background: 'linear-gradient(160deg, color-mix(in oklab, var(--accent) 8%, var(--card)), var(--card))',
        boxShadow: 'var(--shadow-float)',
      }}>
        <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12, marginBottom: 12 }}>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--ink)' }}>
              {hasTrades ? '✓ You’re paper trading — no broker or setup needed' : 'You’re all set — paper trading is on'}
            </div>
            <div style={{ fontSize: 12, color: 'var(--ink-2)', marginTop: 4, lineHeight: 1.5 }}>
              {hasTrades
                ? 'The engine is running on practice money with live market prices. Everything below is optional — add it whenever you like.'
                : 'When markets open, strategies fire automatically on practice money with live prices. You don’t need a trading account. The steps below are optional extras.'}
            </div>
          </div>
          <button onClick={() => { localStorage.setItem(DISMISS_KEY(), '1'); setDismissed(true); }}
            title="Hide this guide"
            style={{ fontSize: 11, color: 'var(--mute)', background: 'none', border: 'none', cursor: 'pointer' }}>
            Hide
          </button>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 10 }}>
          {options.map((s, i) => (
            <div key={i} style={{
              padding: '11px 13px', borderRadius: 10,
              border: '1px solid var(--line)',
              background: s.done ? 'color-mix(in oklab, var(--up) 6%, var(--card))' : 'var(--card)',
            }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 12.5, fontWeight: 600,
                            color: s.done ? 'var(--up)' : 'var(--ink)' }}>
                <span style={{
                  display: 'inline-grid', placeItems: 'center', width: 16, height: 16,
                  borderRadius: '50%', fontSize: 10, fontWeight: 700, flex: '0 0 auto',
                  background: s.done ? 'var(--up)' : 'var(--paper-3)',
                  color: s.done ? 'var(--paper-2)' : 'var(--ink-2)',
                }}>{s.done ? '✓' : '+'}</span>
                {s.label}
              </div>
              <div style={{ fontSize: 10.5, color: 'var(--mute)', marginTop: 5, lineHeight: 1.45 }}>{s.hint}</div>
              {!s.done && (
                <button onClick={s.action} style={{
                  marginTop: 8, padding: '4px 12px', fontSize: 11, fontWeight: 600,
                  border: '1px solid var(--accent)', borderRadius: 99,
                  background: 'transparent', color: 'var(--accent-text)', cursor: 'pointer',
                }}>{s.cta} →</button>
              )}
            </div>
          ))}
        </div>
      </div>
      <AccountSettingsModal open={accountOpen} onClose={() => setAccountOpen(false)} />
    </>
  );
}
