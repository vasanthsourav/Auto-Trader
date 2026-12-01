// Admin portal — a full page, not a tab (2026-08-04).
//
// AUTH, deliberately. There is NO separate admin username/password here, and
// that is a security decision rather than a shortcut. Every admin endpoint runs
// `require_profile` (your normal signed-in session) AND checks ITB_ADMIN_TOKEN.
// Building a second credential store to guard real-money control across accounts
// would add a parallel, weaker path to the same power. So the portal requires
// BOTH: be signed in as yourself, then unlock with the admin token.
//
// The token is verified against the API before the portal opens — an unlock
// screen that accepts anything and fails later is worse than no gate at all.
// It is remembered per-account via userStorage (namespaced, see lib/userStorage).

import { useCallback, useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import { getUserItem, setUserItem, removeUserItem } from '../../lib/userStorage';
import AdminAccounts from '../paper-trade/AdminAccounts';
import ActivityFeed from '../paper-trade/ActivityFeed';
import AdminOverview from './AdminOverview';
import AdminLearning from './AdminLearning';
import ReadinessBoard from './ReadinessBoard';
import AdminSettings from './AdminSettings';
import AdminSignals from './AdminSignals';
import AdminDay from './AdminDay';
import AdminStanding from './AdminStanding';
import AdminPaper from './AdminPaper';
import AdminPnl from './AdminPnl';
import '../../styles/admin.css';

const TOKEN_KEY = 'tt.admin.token';

export default function AdminPortal({ onExit }: { onExit: () => void }) {
  const [token, setToken] = useState(() => getUserItem(TOKEN_KEY) || '');
  const [unlocked, setUnlocked] = useState(false);
  // Server-read freeze state for the lock screen. null = not yet known.
  const [frozen, setFrozen] = useState<boolean | null>(null);
  const [checking, setChecking] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<'overview' | 'accounts' | 'paper' | 'pnl' | 'signals' | 'activity' | 'learning' | 'day' | 'standing' | 'settings'>('accounts');
  // One-click session rescue (2026-08-11): the 08:45 auto-login cron has failed
  // on DNS before, and sessions die intraday. Same script, one button.
  const [relogin, setRelogin] = useState<'idle' | 'busy' | 'ok' | 'fail'>('idle');
  // FLEET HALT — the panic button. State from the server so it survives
  // reloads and API restarts (it is a marker file, not memory).
  const [halted, setHalted] = useState<boolean | null>(null);
  useEffect(() => {
    let on = true;
    const poll = async () => {
      try {
        const r = await itb.get<{ halted: boolean }>(
          `/api/admin/halt?adminToken=${encodeURIComponent(token)}`);
        if (on) setHalted(r.halted);
      } catch { /* leave last known */ }
    };
    poll();
    const id = setInterval(poll, 10000);
    return () => { on = false; clearInterval(id); };
  }, [token]);
  const toggleHalt = async () => {
    const want = !halted;
    if (want && !window.confirm(
      'HALT the fleet? No NEW real entries on ANY account until resumed. Open positions stay managed.')) return;
    try {
      const r = await itb.post<{ halted: boolean }>(
        `/api/admin/halt?adminToken=${encodeURIComponent(token)}`, { on: want });
      setHalted(r.halted);
    } catch { /* state poll will correct */ }
  };

  const doRelogin = async () => {
    if (relogin === 'busy') return;
    setRelogin('busy');
    try {
      const r = await itb.post<{ ok: boolean; lines?: string[] }>(
        `/api/admin/relogin?adminToken=${encodeURIComponent(token)}`, {});
      setRelogin(r.ok ? 'ok' : 'fail');
    } catch { setRelogin('fail'); }
    setTimeout(() => setRelogin('idle'), 6000);
  };

  // Verify against the API rather than trusting a stored string.
  const verify = useCallback(async (t: string) => {
    if (!t) return false;
    setChecking(true); setErr(null);
    try {
      await itb.get(`/api/admin/accounts?deep=false&adminToken=${encodeURIComponent(t)}`);
      setUserItem(TOKEN_KEY, t);
      setUnlocked(true);
      // UNLOCKING RESUMES REAL TRADING (operator's choice, 2026-08-21) — lock
      // and unlock are one switch. Only after the token is VERIFIED, so a bad
      // token cannot unfreeze the book.
      try {
        await itb.post(`/api/admin/real-freeze?adminToken=${encodeURIComponent(t)}`, { on: false });
      } catch { /* the portal must still open; the banner below shows the state */ }
      return true;
    } catch (e: unknown) {
      const m = (e as { message?: string })?.message || String(e);
      setErr(/admin token/i.test(m) ? 'That admin token was rejected.' : m);
      setUnlocked(false);
      return false;
    } finally { setChecking(false); }
  }, []);

  // The lock screen reads the freeze state back from the server, so "locked"
  // is a fact rather than an assumption. Unauthenticated on purpose: this is
  // the screen shown BEFORE the token is entered, and it reveals only whether
  // the engine is trading, which the operator standing here already knows.
  useEffect(() => {
    if (unlocked) return;
    let live = true;
    const read = () => itb.get<{ frozen: boolean }>('/api/admin/real-freeze-public')
      .then((r) => { if (live) setFrozen(!!r.frozen); })
      .catch(() => { if (live) setFrozen(null); });
    read();
    const t = setInterval(read, 5000);
    return () => { live = false; clearInterval(t); };
  }, [unlocked]);

  // Try the remembered token once on open, silently.
  useEffect(() => {
    const saved = getUserItem(TOKEN_KEY);
    if (saved) verify(saved);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (!unlocked) {
    return (
      <div style={{
        minHeight: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center',
        padding: 24, background: 'var(--paper)',
      }}>
        <div style={{
          width: '100%', maxWidth: 380, padding: '28px 26px', borderRadius: 16,
          background: 'var(--card)', border: '1px solid var(--line)',
          boxShadow: '0 1px 2px rgba(16,24,40,.06), 0 18px 44px -28px rgba(16,24,40,.35)',
        }}>
          <div style={{ fontSize: 11, fontWeight: 700, letterSpacing: '.08em',
                        textTransform: 'uppercase', color: 'var(--down)', marginBottom: 6 }}>
            Restricted
          </div>
          <h2 style={{ margin: '0 0 6px', fontSize: 20, letterSpacing: '-.02em' }}>Admin portal</h2>
          <p style={{ margin: '0 0 14px', fontSize: 12.5, lineHeight: 1.6, color: 'var(--mute)' }}>
            Monitor and control every real-money account. Requires your signed-in
            session <b>and</b> the admin token.
          </p>
          {/* CONFIRM THE FREEZE TOOK. Locking is meant to stop the engine, and
              "the screen locked" is not evidence of that — the call can fail.
              Reading the state back from the server is. It also states the cost
              plainly: no exits means no stop on anything already open. */}
          {frozen === true && (
            <div style={{ margin: '0 0 16px', padding: '10px 12px', borderRadius: 9,
                          background: 'var(--down-tint, rgba(220,38,38,.08))',
                          border: '1px solid var(--down)', fontSize: 12, lineHeight: 1.55 }}>
              <b style={{ color: 'var(--down)' }}>Real money is frozen.</b> No entries
              and no exits — anything already open has <b>no stop</b> until you unlock.
              Paper is still trading. Unlocking resumes both.
            </div>
          )}
          {frozen === false && (
            <div style={{ margin: '0 0 16px', fontSize: 12, color: 'var(--mute)' }}>
              Real money is <b>live</b> — the engine is trading and managing exits.
            </div>
          )}
          <form onSubmit={(e) => { e.preventDefault(); verify(token.trim()); }}>
            <input
              autoFocus type="password" value={token} placeholder="Admin token"
              onChange={(e) => setToken(e.target.value)}
              style={{
                width: '100%', padding: '10px 12px', fontSize: 13, borderRadius: 9,
                border: `1px solid ${err ? 'var(--down)' : 'var(--line)'}`,
                background: 'var(--paper-2)', color: 'var(--ink)', marginBottom: 10,
              }} />
            {err && (
              <div style={{ fontSize: 12, color: 'var(--down)', marginBottom: 10 }}>{err}</div>
            )}
            <button type="submit" disabled={checking || !token.trim()}
              style={{
                width: '100%', font: 'inherit', fontSize: 13, fontWeight: 700,
                padding: '10px 14px', borderRadius: 9, cursor: checking ? 'wait' : 'pointer',
                color: '#fff', background: 'var(--ink)', border: '1px solid var(--ink)',
                opacity: token.trim() ? 1 : .5,
              }}>
              {checking ? 'Checking…' : 'Unlock'}
            </button>
          </form>
          <button onClick={onExit}
            style={{ marginTop: 12, width: '100%', font: 'inherit', fontSize: 12,
                     padding: '8px', borderRadius: 9, cursor: 'pointer',
                     color: 'var(--mute)', background: 'transparent', border: '1px solid var(--line)' }}>
            Back to dashboard
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="admin-root"
         style={{ padding: '20px 24px 60px', overflowY: 'auto', height: '100%' }}>
      {/* The tab strip is sticky: on a page this tall, losing the way back to
          another account while scrolling a trade list is the main navigation
          complaint a dense dashboard gets. */}
      <div className="a-topbar">
        <h2 className="a-title">Admin portal</h2>
        <span className="a-chip a-chip--live">real money</span>
        <nav className="a-tabs" style={{ marginLeft: 6 }}>
          {(['accounts', 'paper', 'pnl', 'signals', 'overview', 'activity', 'learning', 'day', 'standing', 'settings'] as const).map((t) => (
            <button key={t} onClick={() => setTab(t)} className="a-tab"
              aria-current={tab === t ? 'page' : undefined}>
              {t === 'overview' ? 'Overview' : t === 'accounts' ? 'Accounts & trades' : t === 'signals' ? 'Signals' : t === 'activity' ? 'Activity' : t === 'learning' ? 'Learning' : t === 'day' ? 'Day' : t === 'standing' ? 'Standing' : t === 'paper' ? 'Paper' : t === 'pnl' ? 'P&L performance' : 'Goal & risk settings'}
            </button>
          ))}
        </nav>
        <button onClick={toggleHalt}
          title="Stop NEW real entries on every account, every path. Open positions stay managed. Survives restarts; also removable by hand: rm ops/HALT_ALL"
          style={{ marginLeft: 'auto', font: 'inherit', fontSize: 12, cursor: 'pointer',
                   padding: '6px 14px', borderRadius: 8, fontWeight: 800, letterSpacing: '.03em',
                   color: halted ? '#fff' : 'var(--down)',
                   background: halted ? 'var(--down)' : 'transparent',
                   border: '1.5px solid var(--down)',
                   animation: halted ? 'pulse 1.6s ease-in-out infinite' : undefined }}>
          {halted == null ? '…' : halted ? '■ FLEET HALTED — resume' : 'HALT ALL ENTRIES'}
        </button>
        <button onClick={doRelogin} disabled={relogin === 'busy'}
          title="Force a fresh Samco login for every account — use when the auto-login cron failed or sessions died intraday (401s)"
          style={{ font: 'inherit', fontSize: 12, cursor: 'pointer',
                   padding: '6px 12px', borderRadius: 8, fontWeight: 650,
                   color: relogin === 'ok' ? 'var(--accent-ink)' : relogin === 'fail' ? '#fff' : 'var(--accent)',
                   background: relogin === 'ok' ? 'var(--accent)' : relogin === 'fail' ? 'var(--down)' : 'var(--accent-tint)',
                   border: '1px solid var(--accent)' }}>
          {relogin === 'busy' ? 'Re-logging in…' : relogin === 'ok' ? '✓ Sessions fresh' : relogin === 'fail' ? 'Re-login FAILED' : '⟳ Re-login sessions'}
        </button>
        <button
          title="Locks the screen AND freezes real money — no entries and no
exits, so open positions have NO stop until you unlock. Paper keeps trading."
          onClick={async () => {
            // FREEZE FIRST, THEN LOCK (2026-08-21, operator directive: "once i
            // have locked it no orders should be taken care by the system for
            // the real trade alone... paper trade should happen as it is").
            //
            // Order matters: the freeze call is authenticated with the admin
            // token, and locking removes it. Lock first and the freeze would
            // silently 401 — the screen would look locked while the engine
            // kept trading, which is the worst of both.
            //
            // Best-effort by design: if the call fails we still lock the
            // screen, but we say so rather than implying a freeze that is not
            // in force.
            try {
              await itb.post(`/api/admin/real-freeze?adminToken=${encodeURIComponent(token)}`, { on: true });
            } catch (e) {
              const m = (e as { message?: string })?.message || String(e);
              alert(`Screen locked, but REAL MONEY WAS NOT FROZEN: ${m}\n\n`
                    + `The engine may still place real orders. Re-open the portal `
                    + `and use HALT ALL ENTRIES, or run: touch ops/REAL_FROZEN`);
            }
            removeUserItem(TOKEN_KEY); setUnlocked(false); setToken('');
          }}
          style={{ font: 'inherit', fontSize: 12, cursor: 'pointer',
                   padding: '6px 12px', borderRadius: 8, color: 'var(--mute)',
                   background: 'var(--card)', border: '1px solid var(--line)' }}>
          Lock
        </button>
        <button onClick={onExit}
          style={{ font: 'inherit', fontSize: 12, cursor: 'pointer', padding: '6px 12px',
                   borderRadius: 8, color: 'var(--ink)', background: 'var(--card)',
                   border: '1px solid var(--line)' }}>
          ← Dashboard
        </button>
      </div>

      <ReadinessBoard token={token} />
      {tab === 'overview' ? <AdminOverview />
        : tab === 'accounts' ? <AdminAccounts />
        : tab === 'signals' ? <AdminSignals token={token} />
        : tab === 'activity' ? <ActivityFeed />
        : tab === 'learning' ? <AdminLearning token={token} />
        : tab === 'day' ? <AdminDay token={token} />
        : tab === 'standing' ? <AdminStanding token={token} />
        : tab === 'paper' ? <AdminPaper token={token} />
        : tab === 'pnl' ? <AdminPnl token={token} />
        : <AdminSettings token={token} />}
    </div>
  );
}
