import { useState, useEffect } from 'react';
// 2026-07-02: chat product removed — this app is now a dedicated trading
// terminal. The chat shell (rail, composer, personas, openclaw socket)
// lives in the archived samco-chat codebase, not here.
import Login from './components/auth/Login';
import Landing from './components/auth/Landing';
import Legal, { type LegalDoc } from './components/auth/Legal';
import HelpCenter from './components/support/HelpCenter';
import ShareCard from './components/support/ShareCard';
import CoachChat from './components/support/CoachChat';
import Paywall from './components/auth/Paywall';
import { itb, claimReferral } from './lib/itbApi';
import TopBar from './components/shell/TopBar';
import TweaksPanel from './components/shell/TweaksPanel';
import PaperTradeDashboard from './components/paper-trade/PaperTradeDashboard';
import StrategyDetail from './components/paper-trade/StrategyDetail';
import AccountSettingsModal from './components/paper-trade/AccountSettingsModal';
import { getSession, clearSession } from './lib/auth';
import { useLiveTradeNotifications } from './components/paper-trade/useLiveTradeNotifications';
import AdminPortal from './components/admin/AdminPortal';

// Professional accent set — institutional blue is the default; the
// Tweaks panel can still offer alternates.
const ACCENTS: Record<string, string> = {
  green: '#059669',   // Green Book brand default
  teal: '#0D9488',
  blue: '#2563EB',
  violet: '#7C3AED',
  amber: '#D97706',
};

export default function App() {
  const [authed, setAuthed] = useState<boolean>(() => !!getSession());
  // Terminal default is dark — the professional trading look.
  const [theme, setTheme] = useState<string>(() => localStorage.getItem('theme') || 'dark');
  const [accent, setAccent] = useState<string>(() => {
    // One-time migration from the retired chat palette (coral et al).
    const v = localStorage.getItem('accent');
    // Rebrand migration: missing/invalid OR the old default 'blue' → Green Book
    // green; a deliberate teal/violet/amber pick is preserved.
    return (!v || v === 'blue' || !ACCENTS[v]) ? 'green' : v;
  });
  const [tweaksOpen, setTweaksOpen] = useState<boolean>(false);
  const [accountOpen, setAccountOpen] = useState<boolean>(false);
  const [wantsLogin, setWantsLogin] = useState<boolean>(false);
  // Subscription gate: null = not checked yet, true/false = active or not.
  // The whole dashboard is withheld until active (paywall) so no trade
  // data leaks to an unpaid user. Enforcement-off boxes always report
  // active, so this is transparent in dev / the demo.
  const [subActive, setSubActive] = useState<boolean | null>(null);
  const [subInfo, setSubInfo] = useState<{ plan: string | null; expiresAt: string | null }>({ plan: null, expiresAt: null });

  const refetchSub = () => {
    setSubActive(null);
    itb.get<{ active: boolean; plan: string | null; expiresAt: string | null }>('/api/account/subscription')
      .then(r => { setSubActive(!!r.active); setSubInfo({ plan: r.plan, expiresAt: r.expiresAt }); })
      .catch(() => setSubActive(true)); // fail-open: never lock out on a network hiccup
  };
  useEffect(() => {
    if (!authed) { setSubActive(null); return; }
    refetchSub();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authed]);
  // Hash-routed legal pages (#/terms, #/privacy, #/risk) — reachable from any
  // footer link, signed in or out, without pulling in a router.
  const [hash, setHash] = useState<string>(() => window.location.hash);
  useEffect(() => {
    const onHash = () => setHash(window.location.hash);
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  // Referral capture (#10): a #/join/<code> link stashes the code so we can
  // claim it AFTER the visitor signs in (they may need to create an account
  // first). Runs before auth so the code survives the login redirect.
  const [refToast, setRefToast] = useState<string | null>(null);
  useEffect(() => {
    const m = window.location.hash.match(/^#\/join\/([^/?#]+)/);
    if (m) {
      localStorage.setItem('pendingReferral', decodeURIComponent(m[1]));
      window.location.hash = '';   // fall through to landing / login
    }
  }, []);
  // Redeem the stashed code once we're authenticated. Claiming is idempotent
  // server-side (one claim per referee), so a stray re-run is harmless.
  useEffect(() => {
    if (!authed) return;
    const code = localStorage.getItem('pendingReferral');
    if (!code) return;
    localStorage.removeItem('pendingReferral');
    claimReferral(code)
      .then(r => {
        if (r.ok) setRefToast(r.reward || 'Referral applied — enjoy your free month! 🎉');
        else if (r.reason) setRefToast(r.reason);
      })
      .catch(() => {/* silent — a bad/expired link shouldn't block the app */});
  }, [authed]);

  // Paper vs Live VIEW mode (URL-reflected: ?mode=live). Paper shows the
  // practice book; Live shows the REAL Samco account (funds/positions/goal via
  // the isolated live sleeve). Purely a view switch — it never changes what the
  // engine does; arming real orders is the separate live-sleeve kill switch.
  const [liveView, setLiveView] = useState<boolean>(
    () => new URLSearchParams(window.location.search).get('mode') === 'live');
  const toggleLiveView = (on: boolean) => {
    setLiveView(on);
    const u = new URL(window.location.href);
    if (on) u.searchParams.set('mode', 'live'); else u.searchParams.delete('mode');
    window.history.replaceState({}, '', u);
  };

  // Admin portal (?admin=1) — a full page, not a tab. Same URL-reflected
  // pattern as ?mode=live above, since this app has no router. It renders only
  // when signed in: every admin endpoint requires BOTH the normal session and
  // the admin token, so the portal must never appear ahead of the login gate.
  const [adminView, setAdminView] = useState<boolean>(
    () => new URLSearchParams(window.location.search).get('admin') === '1');
  const toggleAdminView = (on: boolean) => {
    setAdminView(on);
    const u = new URL(window.location.href);
    if (on) u.searchParams.set('admin', '1'); else u.searchParams.delete('admin');
    window.history.replaceState({}, '', u);
  };

  // Desktop notifications for REAL trades only (never paper) — always on.
  useLiveTradeNotifications();

  const [showReasoning, setShowReasoning] = useState<boolean>(true);
  const [dockWidth, setDockWidth] = useState<number>(380);
  const [strategyId, setStrategyId] = useState<string | null>(null);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('theme', theme);
  }, [theme]);

  useEffect(() => {
    document.documentElement.style.setProperty('--accent', ACCENTS[accent] || accent);
    localStorage.setItem('accent', accent);
  }, [accent]);


  const toggleTheme = () => setTheme(t => (t === 'dark' ? 'light' : 'dark'));

  const handleLogout = () => {
    clearSession();
    setAuthed(false);
  };

  // Legal pages take precedence over everything (accessible signed in or out).
  const legalDoc: LegalDoc | null =
    hash.startsWith('#/terms') ? 'terms'
    : hash.startsWith('#/privacy') ? 'privacy'
    : hash.startsWith('#/risk') ? 'risk'
    : null;
  if (legalDoc) {
    return <Legal doc={legalDoc} onClose={() => { window.location.hash = ''; }} />;
  }

  // Help / Support Center — reachable signed in or out (like legal).
  if (hash.startsWith('#/help')) {
    return <HelpCenter onClose={() => { window.location.hash = ''; }} />;
  }

  // Public shareable track-record card — viewable with NO account.
  if (hash.startsWith('#/card/')) {
    const token = hash.slice('#/card/'.length);
    return <ShareCard token={token} onClose={() => { window.location.hash = ''; }} />;
  }

  if (!authed) {
    // Landing (the product showcase) first; "Sign in / Get started" flips
    // to the auth page. Returning visitors who signed out land back on
    // the showcase too — it doubles as the "why come back" pitch.
    return wantsLogin
      ? <Login onSuccess={() => setAuthed(true)} onBack={() => setWantsLogin(false)} />
      : <Landing onSignIn={() => setWantsLogin(true)} />;
  }

  // Authenticated but subscription inactive → paywall (no dashboard/data).
  if (subActive === false) {
    return (
      <Paywall
        plan={subInfo.plan}
        expiresAt={subInfo.expiresAt}
        onSignOut={handleLogout}
        onRecheck={refetchSub}
      />
    );
  }

  // Admin portal takes over the whole view. AFTER the !authed gate above, so it
  // can never render for a signed-out visitor.
  if (adminView) {
    return <AdminPortal onExit={() => toggleAdminView(false)} />;
  }

  const session = getSession();
  const userName = (session as any)?.acctId || (session as any)?.userId || 'U';

  const tweaks = { theme, accent, showReasoning, dockHeight: dockWidth };
  const setTweaks = (t: typeof tweaks) => {
    setTheme(t.theme);
    setAccent(t.accent);
    setShowReasoning(t.showReasoning);
    setDockWidth(t.dockHeight);
  };


  return (
    <div
      className="app"
      style={{
        // Single column since the right dock was removed (2026-07-31). It used
        // to reserve dockWidth + a 56px rail even when closed, so the dashboard
        // never had the full viewport for charts.
        gridTemplateColumns: '1fr',
      }}
    >
      <TopBar
        theme={theme}
        onTheme={toggleTheme}
        onTweaks={() => setTweaksOpen(o => !o)}
        tweaksOpen={tweaksOpen}
        userName={userName}
        onSignOut={handleLogout}
        onAccount={() => setAccountOpen(true)}
        sub={{ active: subActive, plan: subInfo.plan, expiresAt: subInfo.expiresAt }}
        liveView={liveView}
        onToggleView={toggleLiveView}
      />
      <main className="main">
        {strategyId ? (
          <StrategyDetail strategyId={strategyId} onBack={() => setStrategyId(null)} />
        ) : (
          <PaperTradeDashboard onOpenStrategy={(id) => setStrategyId(id)}
            liveMode={liveView} onToggleMode={toggleLiveView} />
        )}
      </main>

      {/* Right-hand dock removed (2026-07-31, user): Folio / Orders / Strats /
          Chain duplicated views the dashboard already owns, and Record / Perf /
          Edge moved into the LEFT nav where they read as dashboard assets
          rather than a side utility. Removing the rail also gives the charts
          the full width they need. */}

      {tweaksOpen && (
        <TweaksPanel tweaks={tweaks} setTweaks={setTweaks} onClose={() => setTweaksOpen(false)} onSignOut={handleLogout} />
      )}
      <AccountSettingsModal open={accountOpen} onClose={() => setAccountOpen(false)} />
      <CoachChat />
      {refToast && (
        <div className="ref-toast" role="status" onClick={() => setRefToast(null)}>
          <span>{refToast}</span>
          <button className="ref-toast-x" aria-label="Dismiss" onClick={() => setRefToast(null)}>×</button>
        </div>
      )}
    </div>
  );
}
