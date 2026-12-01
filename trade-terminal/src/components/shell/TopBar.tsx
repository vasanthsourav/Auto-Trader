import { useEffect, useRef, useState } from 'react';
import Icon from '../primitives/Icon';
import { fmtPct } from '../primitives/format';
import { useLiveIndices } from '../../customhooks/useLiveIndices';
import { useMarketStatus } from '../../customhooks/useMarketStatus';
import LiveTradeControl from './LiveTradeControl';

interface Props {
  theme: string;
  onTheme: () => void;
  onTweaks: () => void;
  tweaksOpen: boolean;
  userName?: string;
  onSignOut?: () => void;
  onAccount?: () => void;
  sub?: { active: boolean | null; plan: string | null; expiresAt: string | null };
  liveView?: boolean;
  onToggleView?: (on: boolean) => void;
}

export default function TopBar({ theme, onTheme, onTweaks, tweaksOpen, userName, onSignOut, onAccount, sub, liveView = false, onToggleView }: Props) {
  // Light subscription note — plan + days-left, always visible in the header.
  // Click opens the Account panel for full detail. Turns amber ≤7 days out.
  const daysLeft = sub?.expiresAt
    ? Math.max(0, Math.ceil((new Date(sub.expiresAt).getTime() - Date.now()) / 86_400_000))
    : null;
  const expiringSoon = daysLeft != null && daysLeft <= 7;
  const indices = useLiveIndices();
  const markets = useMarketStatus();
  const tape = indices.length ? [...indices, ...indices] : [];
  const initial = (userName || 'U').slice(0, 1).toUpperCase();

  // Profile dropdown — opens on click of the avatar pill, closes on
  // outside click or Escape. Sign-out lives here now so it's
  // discoverable from the place users actually look for it (their
  // own name in the top-right), not buried inside the settings pane.
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!menuOpen) return;
    const onDoc = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setMenuOpen(false); };
    document.addEventListener('mousedown', onDoc);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDoc);
      document.removeEventListener('keydown', onKey);
    };
  }, [menuOpen]);

  return (
    <header className="topbar">
      <div className="brand">
        <div className="logo" style={{
          display: 'grid', placeItems: 'center', width: 28, height: 28, borderRadius: 8,
          fontWeight: 800, fontSize: 15, color: 'var(--paper-2)', fontFamily: 'var(--font-display)',
          background: 'linear-gradient(145deg, #10B981, #059669 55%, #0D9488 130%)',
          boxShadow: 'inset 0 1px 0 rgba(255,255,255,0.35), 0 4px 12px -4px color-mix(in srgb, var(--accent) 60%, transparent)',
        }}>G</div>
        <div className="wordmark">Green Book</div>
      </div>

      <div style={{ flex: 1 }} />
      <div className="ticker-tape">
        <div className="tape-track">
          {tape.map((t, i) => {
            const n = parseFloat(t.chgp || '0');
            return (
              <span className="tk" key={`${t.sym}-${i}`}>
                <span className="sym">{t.sn}</span>
                <span className="mono">{t.ltp}</span>
                <span className={`mono pc ${n >= 0 ? 'up' : 'down'}`}>{fmtPct(n, 2)}</span>
              </span>
            );
          })}
        </div>
      </div>
      <div className="market-clock">
        {markets.map(m => (
          <span key={m.name}>
            <span className={`dot ${m.state === 'open' ? '' : 'off'}`} />
            {m.label}
          </span>
        ))}
      </div>
      {sub?.active && (
        <button
          onClick={onAccount}
          title="Subscription — click to manage"
          style={{
            display: 'flex', alignItems: 'center', gap: 6,
            padding: '4px 11px', borderRadius: 99, cursor: 'pointer',
            fontSize: 11.5, fontWeight: 600, whiteSpace: 'nowrap',
            border: `1px solid ${expiringSoon ? 'color-mix(in srgb, var(--warn) 45%, transparent)' : 'var(--accent-border)'}`,
            background: expiringSoon ? 'color-mix(in srgb, var(--warn) 12%, transparent)' : 'var(--accent-tint)',
            color: expiringSoon ? 'var(--warn)' : 'var(--accent)',
          }}
        >
          <span style={{ width: 6, height: 6, borderRadius: '50%', background: 'currentColor', opacity: 0.9 }} />
          <span style={{ textTransform: 'capitalize' }}>{sub.plan || 'Free'}</span>
          <span style={{ opacity: 0.85, fontWeight: 500 }}>
            {daysLeft != null ? `· ${daysLeft}d left` : '· active'}
          </span>
        </button>
      )}
      <LiveTradeControl liveView={liveView} onToggleView={onToggleView ?? (() => {})} />
      <button className="iconbtn" onClick={onTheme} title="Toggle theme">
        <Icon name={theme === 'dark' ? 'sun' : 'moon'} size={16} />
      </button>
      <button className="iconbtn" onClick={onTweaks} title="Settings"
        style={{ color: tweaksOpen ? 'var(--ink)' : undefined, background: tweaksOpen ? 'var(--paper-2)' : undefined }}>
        <Icon name="sliders" size={16} />
      </button>
      <div ref={menuRef} style={{ position: 'relative' }}>
        <button
          className="profile-btn"
          title={userName || 'Account'}
          aria-label="Account menu"
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          onClick={() => setMenuOpen(o => !o)}
        >
          {initial}
        </button>
        {menuOpen && (
          <div
            role="menu"
            style={{
              position: 'absolute', top: 'calc(100% + 6px)', right: 0,
              minWidth: 180, padding: 4,
              background: 'var(--paper)', border: '1px solid var(--line)',
              borderRadius: 8,
              boxShadow: '0 4px 14px rgba(20,17,13,0.12), 0 1px 2px rgba(20,17,13,0.06)',
              zIndex: 100,
            }}
          >
            {userName && (
              <div style={{
                padding: '8px 10px',
                fontSize: 11, color: 'var(--ink-2)',
                borderBottom: '1px solid var(--line)',
                fontFamily: 'var(--font-mono)',
              }}>
                <div style={{ fontSize: 9, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--mute)', marginBottom: 2 }}>Signed in as</div>
                {userName}
              </div>
            )}
            {onAccount && (
              <button
                role="menuitem"
                onClick={() => { setMenuOpen(false); onAccount(); }}
                style={{
                  width: '100%', textAlign: 'left',
                  padding: '8px 10px', marginTop: 2,
                  background: 'transparent', border: 'none', borderRadius: 4,
                  fontSize: 13, color: 'var(--ink)', cursor: 'pointer',
                  fontFamily: 'inherit',
                }}
                onMouseEnter={e => { (e.currentTarget as HTMLButtonElement).style.background = 'var(--paper-2)'; }}
                onMouseLeave={e => { (e.currentTarget as HTMLButtonElement).style.background = 'transparent'; }}
              >Account &amp; connections</button>
            )}
            <button
              role="menuitem"
              onClick={() => { setMenuOpen(false); onSignOut?.(); }}
              disabled={!onSignOut}
              style={{
                width: '100%', textAlign: 'left',
                padding: '8px 10px', marginTop: 2,
                background: 'transparent', border: 'none', borderRadius: 4,
                fontSize: 13, color: 'var(--down)', cursor: onSignOut ? 'pointer' : 'default',
                fontFamily: 'inherit',
              }}
              onMouseEnter={e => { (e.currentTarget as HTMLButtonElement).style.background = 'var(--paper-2)'; }}
              onMouseLeave={e => { (e.currentTarget as HTMLButtonElement).style.background = 'transparent'; }}
            >Sign out</button>
          </div>
        )}
      </div>
    </header>
  );
}
