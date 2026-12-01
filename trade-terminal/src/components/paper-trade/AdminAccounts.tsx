// Multi-account operator board (2026-08-04, restructured).
//
// LAYOUT. The first cut was one table with an expand-one-at-a-time drawer, which
// is backwards for an operator: the accounts that CAN trade are the ones whose
// positions you always want on screen, and the ones that can't are noise you
// want out of the way. So:
//
//   • accounts that CAN trade  -> a card each, positions ALWAYS visible
//   • accounts that CANNOT     -> one collapsed line each, with the reason
//
// With 7 accounts and 2 tradable, that turns a 7-row table plus clicking into
// two cards and a folded list.
//
// POLLING. Two rates, deliberately. Structure (funds, sl, target, qty, caps)
// comes from a 20s poll because it does not move tick to tick. Prices come from
// /api/admin/ticks every second — that endpoint asks the broker for NOTHING
// (rows from our own book, prices from arya in one batched RPC, ~70ms measured),
// so it sustains 1s. Polling /positions at 1s instead would queue requests: it
// costs ~1.6s because it asks Samco for positions and funds, and that is exactly
// what made the live page hang when its poll was once dropped to 1s.
//
// GATES. The status shows the ONE reason an account is not trading, in the order
// the ORDER PATH checks them. It deliberately does not include the broker token:
// real orders go through the broker order API on the market-data session, and an account with
// no token has been observed filling a live order. See admin_accounts.py.

import { Fragment, useCallback, useEffect, useRef, useState } from 'react';
import { itb } from '../../lib/itbApi';
import '../../styles/admin.css';
import { getUserItem, setUserItem } from '../../lib/userStorage';
import { fmtCcy } from '../primitives/format';

interface Caps { pooled?: number | null; index?: number | null; stock?: number | null; mcx?: number | null }
interface Used { INDEX?: number; STOCK?: number; MCX?: number }
interface Row {
  uid: string;
  hasSession?: boolean; sleeveEnabled?: boolean; brokerConnected?: boolean;
  segments?: { index: boolean; stock: boolean; mcx: boolean };
  caps?: Caps; usedToday?: Used | null; openPositions?: number | null;
  dayLossCapInr?: number | null;
  preflight?: { ok?: boolean; reason?: string; funds?: number; dayPnl?: number };
  blocker?: string | null; note?: string | null; error?: string;
}
interface Resp { success: boolean; accounts: Row[]; readyCount: number }

interface Advice {
  verdict: 'HOLD' | 'TRIM' | 'EXIT';
  headline: string; confidence: number;
  reasons: { tone: 'good' | 'bad' | 'neutral'; text: string; source?: string }[];
  sr?: { basis: string; underlying: string; spot: number;
         support: number; resistance: number;
         s1?: number; r1?: number; cprLow?: number; cprHigh?: number } | null;
}
interface Driver { title?: string; source?: string; score?: number; published?: string }
interface Pos {
  sym: string; display?: string; qty?: number; entry?: number; ltp?: number;
  pnl?: number; dayPnl?: number | null; sl?: number; target?: number;
  trailActive?: boolean; trailArmsAt?: number; stopPrice?: number;
  trailPct?: number | null; trailArmSource?: string;
  // "override" = an operator set this on THIS position; "goal envelope" = it is
  // derived from the segment %. Without it the two look identical on screen and
  // an edit that did apply is indistinguishable from one that did not.
  slSource?: string; targetSource?: string;
  advice?: Advice | null;
  // Selection evidence for the ⓘ panel (2026-08-12): thesis + generator +
  // conviction + the full news-driver list persisted at entry.
  why?: string | null; generator?: string | null; convictionPct?: number | null;
  drivers?: Driver[] | null; openedAt?: string | null;
  // The header day P&L is re-derived from these same repriced rows, so rows and
  // header always reconcile. `dayPnlBroker` is retained only for reconciling
  // against the Samco app when the two are compared deliberately.
  dayPnlBroker?: number | null; ltpBroker?: number | null;
  // ANCHOR for between-poll repricing (2026-08-14). See the tick loop: the
  // broker's dayPnl, and the LTP it was true at, captured on the 20s poll.
  anchorPnl?: number | null; anchorLtp?: number | null; side?: string;
}
interface ChartResp {
  success: boolean; sym: string; resolution?: string;
  bars: { t: number; c: number; h: number; l: number }[]; error?: string;
}
interface PosResp { success: boolean; positions: Pos[]; dayPnlInr?: number; error?: string }

// PAPER BOOK (2026-08-14). The portal showed what each account held in REAL
// money but nothing about its paper book — where nearly all the activity is
// (60 closed paper trades on 14-Aug against 7 real ones) and where the strategy
// is actually being measured.
interface PaperPos {
  id: number; uid: string; symbol: string; exchange?: string; side?: string;
  qty: number; lotSize?: number | null; entry: number;
  sl?: number | null; target?: number | null; ltp?: number | null;
  pnl?: number | null; generator?: string | null; convictionPct?: number | null;
  entryTime?: string | null; livePriced?: boolean;
}
interface PaperAcct {
  uid: string; positions: PaperPos[]; openMtm: number; priced: number;
  closedToday: number; realisedToday: number; dayTotal: number;
}
interface PaperResp { success: boolean; accounts: PaperAcct[]; openTotal: number }

interface Sig {
  id: string; optionSymbol?: string; symbol?: string; side?: string;
  segment?: string; convictionPct?: number; estPremium?: number;
  lotSize?: number; tradeCost?: number; generator?: string;
}
interface SigResp { success: boolean; signals: Sig[]; error?: string }
// Mirrors grpc/stream.stats() exactly. The old shape declared `stale` and
// `ageS`, which the endpoint has NEVER sent — so `bad` was always false and the
// badge always read "live", whatever the feed was doing.
interface Stream {
  updatesPerSec?: number | null; connectedForS?: number | null;
  running?: boolean; enabled?: boolean; tokens?: number; cached?: number;
  updates?: number; errors?: number;
  lastUpdateAgeS?: number | null; staleAfterS?: number | null;
}
interface TickResp {
  success: boolean;
  ticks: { sym: string; ltp?: number; pnl?: number; dayPnl?: number | null;
           stopPrice?: number; sl?: number | null; target?: number | null;
           slSource?: string; targetSource?: string; priceSource?: string }[];
  stream?: Stream;
  // Header travels with the rows so the two cannot drift between polls.
  dayPnlInr?: number | null;
  dayRealised?: number | null;
  snapAgeS?: number | null;
}

const TOKEN_KEY = 'tt.admin.token';
const SLOW_MS = 20000;
const FAST_MS = 1000;

const tone = (n?: number | null) =>
  n == null ? 'var(--a-ink)' : n > 0 ? 'var(--a-up)' : n < 0 ? 'var(--a-down)' : 'var(--a-ink)';

export default function AdminAccounts() {
  const [token, setToken] = useState(() => getUserItem(TOKEN_KEY) || '');
  const [rows, setRows] = useState<Row[] | null>(null);
  const [ready, setReady] = useState(0);
  const [err, setErr] = useState<string | null>(null);
  const [at, setAt] = useState('');
  const [pos, setPos] = useState<Record<string, Pos[] | null>>({});
  const [paper, setPaper] = useState<Record<string, PaperAcct>>({});
  const [sigs, setSigs] = useState<Record<string, Sig[] | null>>({});
  const [stream, setStream] = useState<Record<string, Stream | null>>({});
  // Day P&L per account. NOT from preflight: it returns early on the
  // insufficient-funds path (before day P&L is computed), so every fully
  // deployed account showed "—" — exactly the accounts you most want it for.
  // dashboard() is the canonical figure; `realised` is derived once per slow
  // poll so the displayed total can then move with every tick.
  const [day, setDay] = useState<Record<string, { total: number; realised: number } | null>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [showBlocked, setShowBlocked] = useState(false);
  const alive = useRef(true);

  const load = useCallback(async (tok: string) => {
    if (!tok) { setRows(null); setErr(null); return; }
    try {
      const rr = await itb.get<Resp>(
        `/api/admin/accounts?deep=true&adminToken=${encodeURIComponent(tok)}`);
      if (!alive.current) return;
      setRows(rr.accounts || []); setReady(rr.readyCount || 0); setErr(null);
      setAt(new Date().toLocaleTimeString());
    } catch (e: unknown) {
      if (!alive.current) return;
      const m = (e as { message?: string })?.message || String(e);
      setErr(/admin token/i.test(m) ? 'Admin token rejected.' : m);
      setRows(null);
    }
  }, []);

  // ONE call for every account: the paper book runs several times the position
  // count of the live one, so a per-account fetch would be the slowest thing on
  // the page for no benefit — the endpoint already groups by uid.
  const loadPaper = useCallback(async () => {
    try {
      const r = await itb.get<PaperResp>(
        `/api/admin/paper-positions?adminToken=${encodeURIComponent(token)}`);
      const by: Record<string, PaperAcct> = {};
      (r.accounts || []).forEach((a) => { by[a.uid] = a; });
      setPaper(by);
    } catch { /* the real book must render even if the paper call fails */ }
  }, [token]);

  const loadPos = useCallback(async (t: string) => {
    try {
      const rr = await itb.get<PosResp>(
        `/api/admin/positions?target=${encodeURIComponent(t)}&adminToken=${encodeURIComponent(token)}`);
      // Anchor each row to the BROKER figure and the price it was true at, so
      // the 1s tick can reprice from broker truth instead of substituting our
      // own entry-to-LTP number (see the tick loop).
      const ps = (rr.positions || []).map((x) => ({
        ...x, anchorPnl: x.dayPnl ?? x.pnl ?? null, anchorLtp: x.ltp ?? null }));
      setPos((p) => ({ ...p, [t]: ps }));
      // day P&L = realised today + open MTM. Split it here so the realised part
      // (which only changes when something CLOSES) can be held while the open
      // part is recomputed from live ticks.
      if (rr.dayPnlInr != null) {
        const openMtm = ps.reduce((a, x) => a + (x.pnl ?? 0), 0);
        setDay((d) => ({ ...d, [t]: { total: rr.dayPnlInr as number,
                                      realised: (rr.dayPnlInr as number) - openMtm } }));
      }
    } catch { setPos((p) => ({ ...p, [t]: [] })); }
  }, [token]);

  const loadSigs = useCallback(async (t: string) => {
    try {
      const rr = await itb.get<SigResp>(
        `/api/admin/signals?target=${encodeURIComponent(t)}&adminToken=${encodeURIComponent(token)}`);
      setSigs((x) => ({ ...x, [t]: rr.signals || [] }));
    } catch { setSigs((x) => ({ ...x, [t]: [] })); }
  }, [token]);

  // ── actions ──────────────────────────────────────────────────────────
  const exitOne = useCallback(async (t: string, sym: string, label: string) => {
    if (!window.confirm(`Square off ${label} on ${t}?\n\nREAL money — opposite-side market order, now.`)) return;
    setBusy(`${t}:${sym}`); setMsg(null);
    try {
      const rr = await itb.post<{ ok?: boolean; reason?: string }>(
        '/api/admin/position/exit', { adminToken: token, target: t, sym });
      setMsg(`${t} · ${label}: ${rr?.reason || (rr?.ok ? 'exit sent' : 'done')}`);
      await loadPos(t); await load(token);
    } catch (e: unknown) {
      setMsg(`${t} · exit failed: ${(e as { message?: string })?.message || e}`);
    } finally { setBusy(null); }
  }, [token, loadPos, load]);

  const exitAll = useCallback(async (t: string, n: number) => {
    if (!window.confirm(`FLATTEN ALL ${n} position(s) on ${t}?\n\nREAL money and irreversible.`)) return;
    setBusy(`${t}:ALL`); setMsg(null);
    try {
      const rr = await itb.post<{ closed?: number; reason?: string }>(
        '/api/admin/position/exit-all', { adminToken: token, target: t, confirm: true });
      setMsg(`${t}: flattened ${rr?.closed ?? '?'}. ${rr?.reason || ''}`);
      await loadPos(t); await load(token);
    } catch (e: unknown) {
      setMsg(`${t} · exit-all failed: ${(e as { message?: string })?.message || e}`);
    } finally { setBusy(null); }
  }, [token, loadPos, load]);

  const buy = useCallback(async (t: string, sig: Sig, lots: number) => {
    const cost = sig.tradeCost ? ` ≈ ₹${Math.round(sig.tradeCost * lots).toLocaleString('en-IN')}` : '';
    if (!window.confirm(`BUY ${lots} lot(s) ${sig.optionSymbol} on ${t}?${cost}\n\nREAL money.`)) return;
    setBusy(`${t}:buy`); setMsg(null);
    try {
      const rr = await itb.post<{ success?: boolean; reason?: string }>(
        '/api/admin/order', { adminToken: token, target: t, signalId: sig.id, lots, confirm: true });
      setMsg(`${t} · ${sig.optionSymbol}: ${rr?.reason || (rr?.success ? 'order sent' : 'refused')}`);
      await loadPos(t); await load(token);
    } catch (e: unknown) {
      setMsg(`${t} · buy failed: ${(e as { message?: string })?.message || e}`);
    } finally { setBusy(null); }
  }, [token, loadPos, load]);

  // The real-money kill switch. Turning ON confirms (it permits new real
  // exposure); turning OFF does not — stopping should never be the slower path.
  // OFF also stops every AUTOMATIC exit now (2026-08-24), so open positions run
  // with no stop: the server refuses OFF while any are open and the reason it
  // returns spells that out, which is what the confirm below is showing.
  const setSleeve = useCallback(async (t: string, on: boolean, force = false) => {
    if (on && !window.confirm(`Turn LIVE trading ON for ${t}?\n\nReal orders can fire again.`)) return;
    setBusy(`${t}:sleeve`); setMsg(null);
    try {
      const rr = await itb.post<{ success?: boolean; enabled?: boolean; reason?: string; openPositions?: number }>(
        '/api/admin/sleeve', { adminToken: token, target: t, enabled: on, force });
      if (rr?.success === false && rr?.reason) {
        // Refused because positions are open — surface it and let the operator
        // decide, rather than silently forcing.
        if (window.confirm(`${rr.reason}\n\nSwitch LIVE OFF anyway?`)) {
          return setSleeve(t, on, true);
        }
        setMsg(`${t}: ${rr.reason}`);
      } else {
        setMsg(`${t}: live trading ${rr?.enabled ? 'ON' : 'OFF'}`);
      }
      await load(token);
    } catch (e: unknown) {
      setMsg(`${t} · switch failed: ${(e as { message?: string })?.message || e}`);
    } finally { setBusy(null); }
  }, [token, load]);

  // Protective — no confirm dialog. Friction in front of tightening a stop is
  // the wrong trade-off when a position is moving against you.
  const protect = useCallback(async (t: string, sym: string, sl?: number,
                                     tgt?: number, trailArmPrice?: number) => {
    setBusy(`${t}:${sym}:p`); setMsg(null);
    try {
      const rr = await itb.post<{ success?: boolean; reason?: string }>(
        '/api/admin/position/protect',
        { adminToken: token, target: t, sym, sl, target_price: tgt,
          trail_arm_price: trailArmPrice });
      setMsg(`${t} · ${sym}: ${rr?.success ? 'protection updated — live next tick' : (rr?.reason || 'failed')}`);
      await loadPos(t);
    } catch (e: unknown) {
      setMsg(`${t} · protect failed: ${(e as { message?: string })?.message || e}`);
    } finally { setBusy(null); }
  }, [token, loadPos]);

  // ── polls ────────────────────────────────────────────────────────────
  useEffect(() => {
    alive.current = true;
    load(token);
    const t = setInterval(() => load(token), SLOW_MS);
    return () => { alive.current = false; clearInterval(t); };
  }, [token, load]);

  // Joined so the effects below depend on a stable primitive, not a new array
  // identity on every render (which would restart the interval each pass).
  // Anything shown as a card needs its positions + prices, tradable or not.
  const tradable = (rows || [])
    .filter((x) => !x.blocker || (x.openPositions ?? 0) > 0)
    .map((x) => x.uid).join(',');

  useEffect(() => {
    if (!token || !tradable) return;
    tradable.split(',').forEach((t) => { loadPos(t); loadSigs(t); });
    void loadPaper();
    const id = setInterval(() => {
      tradable.split(',').forEach((t) => loadPos(t));
      void loadPaper();
    }, SLOW_MS);
    return () => clearInterval(id);
  }, [token, tradable, loadPos, loadSigs, loadPaper]);

  useEffect(() => {
    if (!token || !tradable) return;
    let on = true;
    const tick = async () => {
      await Promise.all(tradable.split(',').map(async (t) => {
        try {
          const rr = await itb.get<TickResp>(
            `/api/admin/ticks?target=${encodeURIComponent(t)}&adminToken=${encodeURIComponent(token)}`);
          if (!on) return;
          setStream((s) => ({ ...s, [t]: rr.stream || null }));
          // Stamp the header clock on the PRICE poll, not the 20s structure
          // poll — it was showing a 20-second-old time next to 1-second-old
          // prices, which is what "not in sync" looked like from the outside.
          setAt(new Date().toLocaleTimeString());
          const by = new Map((rr.ticks || []).map((x) => [x.sym, x]));
          setPos((prev) => {
            const cur = prev[t];
            if (!cur) return prev;
            const next = cur.map((p0) => {
              const x = by.get(p0.sym);
              // sl / target ride the 1s tick too (2026-08-13). They used to come
              // ONLY from the 20s structure poll, so after an operator edited a
              // stop the table kept showing the old number for up to twenty
              // seconds — indistinguishable from "the edit did not work", which
              // is exactly how it was reported. /ticks already returns the
              // authoritative values (and their source), so use them.
              // REPRICING BETWEEN POLLS REMOVED (2026-08-17).
              //
              // This interpolated the broker's P&L by the tick delta since the
              // last poll — which is only sound if the tick price is right. On
              // 17-Aug the feed reported RELIANCE at 100.00 for a contract
              // trading at 13.90, and the interpolation multiplied that error by
              // the position size: (12.90 - 100.00) x 500 = -Rs 43,550 of P&L
              // that never existed. The card showed -Rs 33,730 while the Samco
              // app showed -Rs 614.
              //
              // The broker's own figure needs no help. It refreshes on the
              // structure poll rather than every second, and that was always the
              // documented trade-off ("broker is truth"); a number that is right
              // at 20s beats one that is wrong at 1s. `ltp` still streams, so
              // the price column stays live.
              // THE P&L COLUMN SITS BETWEEN ENTRY AND LTP, so it owes the
              // reader (ltp - entry) x qty. The broker's `dayPnl` measures from
              // YESTERDAY'S CLOSE instead, and on a carried position the two
              // diverge hard: NIFTY2681824300PE showed entry 39.20, ltp 38.45
              // and dayPnl +240.50 — a position plainly down, displaying a
              // gain. Today's figure is still shown, as a second line, where it
              // cannot be mistaken for the arithmetic of the row.
              return x ? { ...p0, ltp: x.ltp ?? p0.ltp,
                           pnl: x.pnl ?? p0.pnl,
                           dayPnl: x.dayPnl ?? p0.dayPnl,
                           stopPrice: x.stopPrice ?? p0.stopPrice,
                           sl: x.sl ?? p0.sl, target: x.target ?? p0.target,
                           slSource: x.slSource ?? p0.slSource,
                           targetSource: x.targetSource ?? p0.targetSource } : p0;
            });
            // Day P&L moves with the feed: held realised + freshly-summed open
            // MTM. Re-deriving it here rather than waiting 20s means the number
            // an operator watches is as live as the prices it is made of.
            // HEADER FROM THE SAME PAYLOAD AS THE ROWS (2026-08-18).
            //
            // Still never RE-DERIVED from row prices — that is what let a bad
            // feed put -Rs 33,730 on the card on 17-Aug. This is the broker's
            // own daysPnL, shipped in this very response alongside the rows it
            // belongs to, so the card updates every second AND cannot disagree
            // with itself between a 1s row poll and a 20s header poll.
            if (rr.dayPnlInr != null) {
              setDay((d) => ({
                ...d,
                [t]: { total: rr.dayPnlInr as number,
                       realised: rr.dayRealised ?? (d[t]?.realised ?? 0) },
              }));
            }
            return { ...prev, [t]: next };
          });
        } catch { /* a dropped tick must never break the board */ }
      }));
    };
    tick();
    const id = setInterval(tick, FAST_MS);
    return () => { on = false; clearInterval(id); };
  }, [token, tradable]);

  // A card if the account can trade OR is HOLDING something (2026-08-04 fix).
  // Keying this on `!blocker` alone hid the open positions of accounts blocked
  // for "insufficient real funds" — a blocker that stops NEW entries and says
  // nothing about existing exposure. Hiding live positions on a risk screen is
  // the opposite of what this page is for; you most need to see a position when
  // the account can no longer act.
  const holds = (x: Row) => (x.openPositions ?? 0) > 0;
  const live = (rows || []).filter((x) => !x.blocker || holds(x));
  const blocked = (rows || []).filter((x) => x.blocker && !holds(x));

  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 14 }}>
        {rows && (
          <span style={{
            fontSize: 12, fontWeight: 700, padding: '3px 11px', borderRadius: 999,
            color: ready ? 'var(--a-up)' : 'var(--a-down)',
            background: `color-mix(in oklab, ${ready ? 'var(--a-up)' : 'var(--a-down)'} 12%, transparent)`,
            border: `1px solid color-mix(in oklab, ${ready ? 'var(--a-up)' : 'var(--a-down)'} 30%, transparent)`,
          }}>{ready} of {rows.length} can trade</span>
        )}
        {at && <span style={{ fontSize: 11, color: 'var(--a-mute)' }}>updated {at}</span>}
        <input type="password" value={token} placeholder="admin token"
          onChange={(e) => { setToken(e.target.value); setUserItem(TOKEN_KEY, e.target.value); }}
          style={{ marginLeft: 'auto', width: 170, padding: '6px 10px', fontSize: 12,
                   borderRadius: 8, border: '1px solid var(--a-line)',
                   background: 'var(--a-well)', color: 'var(--a-ink)' }} />
        <button onClick={() => load(token)} style={btn}>Refresh</button>
      </div>

      {msg && (
        <div style={{
          fontSize: 12, padding: '9px 12px', borderRadius: 8, marginBottom: 12,
          display: 'flex', alignItems: 'center', gap: 10,
          background: 'color-mix(in oklab, var(--a-accent) 8%, transparent)',
          border: '1px solid color-mix(in oklab, var(--a-accent) 26%, transparent)',
        }}>
          <span style={{ flex: 1 }}>{msg}</span>
          <button onClick={() => setMsg(null)} style={{ ...btn, padding: '2px 8px' }}>✕</button>
        </div>
      )}

      {!token && <Note>Enter the admin token to load every account.</Note>}
      {err && <Note tone="bad">{err}</Note>}
      {token && !rows && !err && <Note>Loading…</Note>}

      {/* Tradable accounts — always open, positions on screen. */}
      <div style={{ display: 'grid', gap: 14 }}>
        {live.map((x) => (
          <AccountCard
            key={x.uid} row={x} positions={pos[x.uid]} signals={sigs[x.uid]}
            stream={stream[x.uid]} busy={busy} dayPnl={day[x.uid]?.total ?? null}
            paper={paper[x.uid]}
            onBuy={(s, l) => buy(x.uid, s, l)}
            onExit={(sym, label) => exitOne(x.uid, sym, label)}
            onExitAll={(n) => exitAll(x.uid, n)}
            onProtect={(sym, sl, tgt, armPx) => protect(x.uid, sym, sl, tgt, armPx)}
            onSleeve={(on) => setSleeve(x.uid, on)}
            onChart={(sym) => itb.get<ChartResp>(
              `/api/admin/chart?target=${encodeURIComponent(x.uid)}&sym=${encodeURIComponent(sym)}&adminToken=${encodeURIComponent(token)}`)} />
        ))}
      </div>

      {/* Everything that cannot trade, folded away with its reason. */}
      {blocked.length > 0 && (
        <div style={{ marginTop: 16 }}>
          <button onClick={() => setShowBlocked((v) => !v)}
            style={{ ...btn, width: '100%', textAlign: 'left', padding: '9px 12px' }}>
            {showBlocked ? '▾' : '▸'} Not trading ({blocked.length})
          </button>
          {showBlocked && (
            <div style={{ display: 'grid', gap: 6, marginTop: 8 }}>
              {blocked.map((x) => (
                <div key={x.uid} style={{
                  display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap',
                  fontSize: 12, padding: '9px 12px', borderRadius: 8,
                  background: 'var(--a-well)', border: '1px solid var(--a-line)',
                }}>
                  <b style={{ minWidth: 88 }}>{x.uid}</b>
                  <span style={{ color: 'var(--a-down)' }}>{x.blocker}</span>
                  {/* A stopped account sits in THIS list, so the switch has to
                      be reachable from here or it can never be turned back on. */}
                  {x.hasSession && (
                    <Switch on={!!x.sleeveEnabled} busy={busy === `${x.uid}:sleeve`}
                            onChange={(v) => setSleeve(x.uid, v)} />
                  )}
                  {x.preflight?.funds != null && (
                    <span style={{ marginLeft: 'auto', color: 'var(--a-mute)' }}>
                      {fmtCcy(x.preflight.funds)}
                    </span>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// ── one tradable account ───────────────────────────────────────────────
function AccountCard({ row, positions, signals, stream, busy, dayPnl, paper, onBuy, onExit, onExitAll, onProtect, onSleeve, onChart }: {
  row: Row; positions?: Pos[] | null; signals?: Sig[] | null; stream?: Stream | null;
  busy: string | null; dayPnl?: number | null; paper?: PaperAcct;
  onSleeve: (on: boolean) => void;
  onBuy: (s: Sig, lots: number) => void;
  onExit: (sym: string, label: string) => void;
  onExitAll: (n: number) => void;
  onProtect: (sym: string, sl?: number, tgt?: number, trailArmPrice?: number) => void;
  onChart: (sym: string) => Promise<ChartResp>;
}) {
  const u = row.usedToday || {};
  const c = row.caps || {};
  // DAY P&L MUST COME FROM THE SAME PAYLOAD AS THE ROWS BELOW IT (2026-08-14).
  //
  // `dayPnl` is /admin/positions' dayPnlInr, which the backend guarantees equals
  // the sum of the row dayPnl values it returned alongside it. `preflight.dayPnl`
  // is a DIFFERENT endpoint on a DIFFERENT poll cycle, so falling back to it put
  // a number in the header that could not be reconciled against the rows on
  // screen — reported as "day p&l is wrong", and it reads as a P&L bug every
  // time regardless of labelling. Positions loaded => the header is theirs.
  const posLoaded = positions !== undefined;
  const day = dayPnl ?? (posLoaded ? undefined : row.preflight?.dayPnl);
  // Shown next to the header so the figure is CHECKABLE rather than asserted:
  // realised (only moves when something closes) + the open rows in view.
  // DECOMPOSE THE HEADER SO IT VISIBLY RECONCILES (2026-08-18).
  //
  // `day` is the broker's daysPnL: realised on trades ALREADY CLOSED today plus
  // the open book. The rows below list only what is still open, so they can
  // never sum to it — on 18-Aug the card read +Rs 5,892 above rows totalling
  // -Rs 240 and looked broken. It was not: Rs 6,132 of that had already been
  // banked on trades that had left the table.
  //
  // The open leg must use each row's DAY figure, not its lifetime one: a
  // carried position's lifetime P&L includes moves from previous sessions,
  // which the day header does not count.
  const openMtm = (positions ?? []).reduce((a, x) => a + (x.dayPnl ?? x.pnl ?? 0), 0);
  const realisedPart = day != null ? day - openMtm : null;
  const n = positions?.length ?? 0;
  return (
    <div className={`a-card ${day == null ? 'a-card--neutral'
                             : day >= 0 ? 'a-card--up' : 'a-card--down'}`}
         style={{ padding: 0, overflow: 'hidden' }}>
      {/* Header, two zones: WHO (identity + state) — NUMBERS (mono cluster) — CONTROLS.
          One crammed baseline row was the old look; hierarchy is the redesign. */}
      <div style={{
        display: 'flex', alignItems: 'center', gap: 18, flexWrap: 'wrap',
        padding: '12px 16px', borderBottom: '1px solid var(--a-line)', textAlign: 'left',
      }}>
        <span style={{ display: 'inline-flex', flexDirection: 'column', gap: 3, minWidth: 108 }}>
          <b style={{ fontSize: 16, letterSpacing: '-.01em' }}>{row.uid}</b>
          {row.blocker
            ? <span style={{ fontSize: 10, fontWeight: 700, color: 'var(--a-down)', textTransform: 'uppercase', letterSpacing: '.04em' }}
                    title="Existing positions are still managed and closable.">● {row.blocker}</span>
            : <span style={{ fontSize: 10, fontWeight: 700, color: 'var(--a-up)', textTransform: 'uppercase', letterSpacing: '.04em' }}>● clear to trade</span>}
        </span>
        <Stat label="funds" value={row.preflight?.funds != null ? fmtCcy(row.preflight.funds) : '—'} />
        <Stat label="day P&L" value={day != null ? fmtCcy(day) : '—'} color={tone(day)}
          title={day == null ? undefined
            : `realised ${fmtCcy(realisedPart ?? 0)} + open ${fmtCcy(openMtm)}`
              + ` = ${fmtCcy(day)} — both from the broker, same poll as the rows below`} />
        {/* Shown, not hidden behind a hover: the sum is the whole question a
            reader asks when the rows below do not add up to the headline. */}
        {day != null && (positions?.length ?? 0) >= 0 && (
          <span style={{ fontSize: 10.5, color: 'var(--a-mute)', whiteSpace: 'nowrap',
                         alignSelf: 'center' }}>
            = booked <b style={{ color: tone(realisedPart ?? 0) }}>
              {fmtCcy(realisedPart ?? 0)}</b>
            {' + open '}
            <b style={{ color: tone(openMtm) }}>{fmtCcy(openMtm)}</b>
          </span>
        )}
        <Stat label="open" value={String(n)} />
        <span style={{ display: 'inline-flex', gap: 5 }}>
          {([['IDX', u.INDEX ?? 0, c.index], ['STK', u.STOCK ?? 0, c.stock], ['MCX', u.MCX ?? 0, c.mcx]] as const).map(([lb, used, cap]) => (
            <span key={lb} title={`${lb} orders used today`} style={{
              fontSize: 10, fontWeight: 650, padding: '2px 7px', borderRadius: 6,
              fontVariantNumeric: 'tabular-nums',
              color: cap != null && used >= Number(cap) ? 'var(--a-warn)' : 'var(--a-mute)',
              background: 'var(--chip)', border: '1px solid var(--a-hair)',
            }}>{lb} {used}/{cap ?? '∞'}</span>
          ))}
        </span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <Switch on={!!row.sleeveEnabled} busy={busy === `${row.uid}:sleeve`}
                  onChange={onSleeve} />
          <Heart stream={stream} />
          {n > 0 && (
            <button onClick={() => onExitAll(n)} disabled={busy === `${row.uid}:ALL`}
              title="Square off every open position on this account"
              style={{ ...btn, color: 'var(--a-down)', background: 'transparent',
                       borderColor: 'color-mix(in oklab, var(--a-down) 45%, transparent)', fontWeight: 700 }}>
              {busy === `${row.uid}:ALL` ? 'Flattening…' : 'Exit all'}
            </button>
          )}
        </span>
      </div>

      {row.blocker
        ? <div style={{
            padding: '9px 16px', fontSize: 11.5, color: 'var(--a-mute)',
            background: 'var(--a-well)', borderBottom: '1px solid var(--a-line)',
          }}>
            New entries blocked — {row.blocker}. Exits and SL/target edits below
            still work: an open position must always be manageable.
          </div>
        : <EntryForm uid={row.uid} signals={signals} busy={busy}
                     funds={row.preflight?.funds ?? null} onBuy={onBuy} />}

      {positions == null
        ? <Pad>Loading positions…</Pad>
        : !positions.length
          ? <Pad>No open positions.</Pad>
          : <PosTable uid={row.uid} rows={positions} busy={busy}
                      onExit={onExit} onProtect={onProtect} onChart={onChart} />}

      {/* PAPER BOOK. Rendered under the real one and visibly separated, because
          the one mistake this panel must not invite is reading a paper row and
          acting on it as if it were real money. No exit button here for the
          same reason — paper exits belong to the monitor. */}
      {paper && (paper.positions.length > 0 || paper.closedToday > 0) && (
        <div style={{ marginTop: 14, paddingTop: 10,
                      borderTop: '1px dashed var(--a-line)' }}>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 10,
                        flexWrap: 'wrap', marginBottom: 6 }}>
            <span style={{ fontSize: 10, fontWeight: 800, letterSpacing: '.08em',
                           textTransform: 'uppercase', color: 'var(--a-mute)',
                           padding: '2px 8px', borderRadius: 999,
                           border: '1px dashed var(--a-line)' }}>paper</span>
            <Stat label="open" value={String(paper.positions.length)} />
            <Stat label="closed today" value={String(paper.closedToday)} />
            <Stat label="realised" value={fmtCcy(paper.realisedToday)}
                  color={tone(paper.realisedToday)} />
            <Stat label="open MTM" value={fmtCcy(paper.openMtm)}
                  color={tone(paper.openMtm)} />
            <Stat label="day" value={fmtCcy(paper.dayTotal)}
                  color={tone(paper.dayTotal)}
                  title="realised today + open MTM, paper book only" />
          </div>
          {paper.positions.length > 0 && (
            <div style={{ overflowX: 'auto' }}>
              <table style={{ borderCollapse: 'collapse', width: '100%', minWidth: 560 }}>
                <thead>
                  <tr>
                    {['Contract', 'Qty', 'Entry', 'LTP', 'P&L', 'Stop', 'Target', 'Generator']
                      .map((h, i) => (
                      <th key={h} style={{
                        textAlign: i === 0 || i === 7 ? 'left' : 'right',
                        padding: '5px 8px', fontSize: 10, fontWeight: 700,
                        letterSpacing: '.05em', textTransform: 'uppercase',
                        color: 'var(--a-mute)', borderBottom: '1px solid var(--a-line)',
                        whiteSpace: 'nowrap' }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {paper.positions.map((p) => (
                    <tr key={p.id}>
                      <td style={{ padding: '5px 8px', fontSize: 12, fontWeight: 500 }}>
                        {p.symbol}
                        {p.exchange && (
                          <span style={{ marginLeft: 6, fontSize: 9.5, color: 'var(--a-mute)' }}>
                            {p.exchange}
                          </span>
                        )}
                      </td>
                      {[String(p.qty), p.entry.toFixed(2),
                        p.ltp != null ? p.ltp.toFixed(2) : '—'].map((v, i) => (
                        <td key={i} style={{ padding: '5px 8px', fontSize: 12,
                                             textAlign: 'right',
                                             fontVariantNumeric: 'tabular-nums' }}>{v}</td>
                      ))}
                      <td style={{ padding: '5px 8px', fontSize: 12, textAlign: 'right',
                                   fontWeight: 700, color: tone(p.pnl ?? null),
                                   fontVariantNumeric: 'tabular-nums' }}>
                        {p.pnl != null ? fmtCcy(p.pnl) : '—'}
                      </td>
                      <td style={{ padding: '5px 8px', fontSize: 12, textAlign: 'right',
                                   color: 'var(--a-down)', fontVariantNumeric: 'tabular-nums' }}>
                        {p.sl != null ? p.sl.toFixed(2) : '—'}
                      </td>
                      <td style={{ padding: '5px 8px', fontSize: 12, textAlign: 'right',
                                   color: 'var(--a-up)', fontVariantNumeric: 'tabular-nums' }}>
                        {p.target != null ? p.target.toFixed(2) : '—'}
                      </td>
                      <td style={{ padding: '5px 8px', fontSize: 11, color: 'var(--a-mute)' }}>
                        {p.generator || '—'}
                        {p.convictionPct != null && (
                          <span style={{ marginLeft: 5 }}>{Math.round(p.convictionPct)}%</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function Stat({ label, value, color, title }: {
  label: string; value: string; color?: string; title?: string;
}) {
  return (
    <span title={title}
      style={{ display: 'inline-flex', alignItems: 'baseline', gap: 5,
               cursor: title ? 'help' : undefined }}>
      <span style={{ fontSize: 9.5, textTransform: 'uppercase', letterSpacing: '.09em', color: 'var(--a-mute)' }}>{label}</span>
      <b style={{ fontSize: 15, color: color || 'var(--a-ink)', fontVariantNumeric: 'tabular-nums', fontFamily: 'var(--font-mono)' }}>{value}</b>
    </span>
  );
}

/** Feed heartbeat. A stale feed behind a page that LOOKS live is the dangerous
 *  state, so this proves the numbers move because the feed moves. */
/** Feed freshness, told honestly (rewritten 2026-08-13).
 *
 *  The old badge read `stream.stale` / `stream.ageS` — fields the API does not
 *  send — so it was permanently green, and printed `updatesPerSec` as a headline
 *  number. That rate is updates ÷ seconds-since-connect, and a resubscribe
 *  resets the clock without resetting the counter, so it displayed things like
 *  "live 34934.31/s": nonsense, on a badge whose entire job is to tell you
 *  whether the prices beside it can be trusted.
 *
 *  Now it answers the actual question — HOW OLD is the last tick — and goes red
 *  when the push stream is down, which is the case where the numbers are coming
 *  from the slower RPC fallback rather than live ticks. */
function Heart({ stream }: { stream?: Stream | null }) {
  const age = stream?.lastUpdateAgeS ?? null;
  const limit = stream?.staleAfterS ?? 5;
  const down = stream?.running === false;
  const stale = down || age == null || age > limit;
  const c = stale ? 'var(--a-down)' : 'var(--a-up)';
  const label = down ? 'feed down · RPC fallback'
    : age == null ? 'no ticks yet'
      : stale ? `stale ${age.toFixed(0)}s` : `live ${age.toFixed(1)}s ago`;
  return (
    <span title={`tokens ${stream?.tokens ?? '?'} · cached ${stream?.cached ?? '?'} · `
                 + `updates ${stream?.updates ?? '?'} · errors ${stream?.errors ?? '?'}`}
      style={{
      fontSize: 10, fontWeight: 700, padding: '2px 8px', borderRadius: 999,
      color: c, background: `color-mix(in oklab, ${c} 12%, transparent)`,
      border: `1px solid color-mix(in oklab, ${c} 28%, transparent)`, whiteSpace: 'nowrap',
    }}>{label}</span>
  );
}

/** A PICK-LIST, never a symbol box: the operator can only send a contract this
 *  account's own engine currently proposes, and the backend re-reads it by id so
 *  a stale card cannot put an old price on the wire. Unaffordable signals are
 *  MARKED rather than hidden — "why did nothing fire" is usually funds, and
 *  hiding them would hide the answer. */
function EntryForm({ uid, signals, busy, funds, onBuy }: {
  uid: string; signals?: Sig[] | null; busy: string | null;
  funds: number | null; onBuy: (s: Sig, lots: number) => void;
}) {
  const [pick, setPick] = useState('');
  const [lots, setLots] = useState('1');
  const list = signals || [];
  const sel = list.find((x) => String(x.id) === pick);
  const n = Math.max(1, Number(lots) || 1);
  const cost = sel?.tradeCost ? sel.tradeCost * n : null;
  const over = cost != null && funds != null && cost > funds;
  const affordable = funds == null ? list.length
    : list.filter((x) => x.tradeCost == null || x.tradeCost <= funds).length;
  return (
    <div style={{
      display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap',
      padding: '10px 16px', background: 'var(--a-well)', borderBottom: '1px solid var(--a-line)',
    }}>
      <b style={{ fontSize: 11, textTransform: 'uppercase', letterSpacing: '.05em', color: 'var(--a-mute)' }}>Enter</b>
      <select value={pick} onChange={(e) => setPick(e.target.value)}
        style={{ font: 'inherit', fontSize: 12, padding: '5px 8px', borderRadius: 7, maxWidth: 360,
                 border: '1px solid var(--a-line)', background: 'var(--a-surface)', color: 'var(--a-ink)' }}>
        <option value="">
          {signals == null ? 'loading signals…'
            : !list.length ? 'no live signals'
              : `${list.length} signals · ${affordable} affordable…`}
        </option>
        {list.map((x) => {
          const no = funds != null && x.tradeCost != null && x.tradeCost > funds;
          return (
            <option key={String(x.id)} value={String(x.id)}>
              {no ? '⚠ ' : ''}{x.optionSymbol} · {x.side} · {x.convictionPct}%
              {x.tradeCost ? ` · ₹${Math.round(x.tradeCost).toLocaleString('en-IN')}/lot` : ''}
            </option>
          );
        })}
      </select>
      <input type="number" min={1} value={lots} onChange={(e) => setLots(e.target.value)}
        style={{ font: 'inherit', fontSize: 12, width: 58, padding: '5px 8px', borderRadius: 7,
                 border: '1px solid var(--a-line)', background: 'var(--a-surface)', color: 'var(--a-ink)' }} />
      <span style={{ fontSize: 11.5, color: over ? 'var(--a-down)' : 'var(--a-mute)' }}>
        lots{cost ? ` · ≈ ₹${Math.round(cost).toLocaleString('en-IN')}` : ''}
        {over ? ' — exceeds funds' : ''}
      </span>
      <button disabled={!sel || busy === `${uid}:buy`} onClick={() => sel && onBuy(sel, n)}
        style={{ ...btn, marginLeft: 'auto', fontWeight: 700, color: '#fff',
                 background: sel ? 'var(--a-up)' : 'var(--a-mute)',
                 borderColor: sel ? 'var(--a-up)' : 'var(--a-mute)',
                 opacity: sel ? 1 : .55, cursor: sel ? 'pointer' : 'not-allowed' }}>
        {busy === `${uid}:buy` ? 'Sending…' : 'BUY'}
      </button>
    </div>
  );
}

function PosTable({ uid, rows, busy, onExit, onProtect, onChart }: {
  uid: string; rows: Pos[]; busy: string | null;
  onExit: (sym: string, label: string) => void;
  onProtect: (sym: string, sl?: number, tgt?: number, trailArmPrice?: number) => void;
  onChart: (sym: string) => Promise<ChartResp>;
}) {
  // Advice reasons expand per position; the verdict strip is always visible
  // (user request 2026-08-11/12: the reason to hold/sell + S/R, on this panel).
  const [openWhy, setOpenWhy] = useState<Record<string, boolean>>({});
  // Chart + selection-evidence panels, per position (user request 2026-08-12:
  // an on-demand chart, and an ⓘ that shows WHY the strategy took the trade).
  const [openChart, setOpenChart] = useState<Record<string, boolean>>({});
  const [openInfo, setOpenInfo] = useState<Record<string, boolean>>({});
  const [charts, setCharts] = useState<Record<string, ChartResp | 'loading'>>({});
  const toggleChart = (sym: string) => {
    const next = !openChart[sym];
    setOpenChart((s) => ({ ...s, [sym]: next }));
    if (next && !charts[sym]) {
      setCharts((s) => ({ ...s, [sym]: 'loading' }));
      onChart(sym)
        .then((r) => setCharts((s) => ({ ...s, [sym]: r })))
        .catch((e) => setCharts((s) => ({
          ...s, [sym]: { success: false, sym, bars: [], error: (e as Error).message } })));
    }
  };
  const H = ['Contract', 'Qty', 'Entry', 'LTP', 'P&L', 'Stop', 'Target', 'Trail', ''];
  return (
    <div style={{ overflowX: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12.5, fontVariantNumeric: 'tabular-nums' }}>
        <thead>
          <tr>{H.map((h, i) => (
            <th key={h + i} style={{
              textAlign: i === 0 || i === H.length - 1 ? 'left' : 'right',
              fontSize: 9.5, fontWeight: 600, letterSpacing: '.05em', textTransform: 'uppercase',
              color: 'var(--a-mute)', padding: '9px 10px 7px', borderBottom: '1px solid var(--a-line)',
              whiteSpace: 'nowrap',
            }}>{h}</th>
          ))}</tr>
        </thead>
        <tbody>
          {rows.map((p) => {
            const label = p.display || p.sym;
            // The stop actually in force — the trailed value wins over the
            // static sl once the trail arms, so showing sl alone would
            // understate how much is protected.
            // AN OPERATOR-SET STOP OUTRANKS THE ENGINE'S (2026-08-18).
            //
            // This read `stopPrice ?? sl`, so the trailing value the engine
            // maintains always won the column. Set a stop by hand and it
            // saved correctly, the exit loop honoured it — and the cell went
            // back to the engine's number on the next poll, which reads
            // exactly like the edit being thrown away. Reported as "the value
            // gets default to old values once there is some streaming".
            //
            // `sl` is the deliberate instruction and must be what is shown.
            // The engine's trailed level still wins when it is HIGHER, because
            // a ratchet above the operator's floor is more protective and is
            // the level that would actually fire.
            const stop = (p.sl != null && p.stopPrice != null)
              ? Math.max(p.sl, p.stopPrice)
              : (p.sl ?? p.stopPrice ?? null);
            return (
              <Fragment key={p.sym}>
              <tr>
                <td style={cell}><b>{label}</b></td>
                <td style={rt}>{p.qty ?? '—'}</td>
                <td style={rt}>{p.entry != null ? p.entry.toFixed(2) : '—'}</td>
                <td style={rt}>{p.ltp != null ? p.ltp.toFixed(2) : '—'}</td>
                <td style={{ ...rt, color: tone(p.pnl), fontWeight: 700 }}>
                  {p.pnl != null ? fmtCcy(p.pnl) : '—'}
                  {/* A carried position's day figure differs from its lifetime
                      one; showing both stops either being read as the other. */}
                  {p.dayPnl != null && p.pnl != null
                    && Math.abs(p.dayPnl - p.pnl) > 1 && (
                    <div style={{ fontSize: 10, fontWeight: 600, color: tone(p.dayPnl) }}
                         title="today only — measured from yesterday's close, which is what the header and the Samco app show">
                      today {fmtCcy(p.dayPnl)}
                    </div>
                  )}
                </td>
                <td style={rt}>
                  <EditNum value={stop} tone="var(--a-down)" busy={busy === `${uid}:${p.sym}:p`}
                           onSave={(v) => onProtect(p.sym, v, undefined)} />
                  {p.slSource === 'override' && (
                    <span title="you set this on this position"
                          style={{ marginLeft: 5, fontSize: 9, fontWeight: 700,
                                   color: 'var(--accent, #9a6b00)' }}>SET</span>
                  )}
                  {stop != null && p.ltp ? <Dist pct={((p.ltp - stop) / p.ltp) * 100} /> : null}
                </td>
                <td style={rt}>
                  <EditNum value={p.target ?? null} tone="var(--a-up)" busy={busy === `${uid}:${p.sym}:p`}
                           onSave={(v) => onProtect(p.sym, undefined, v)} />
                  {p.targetSource === 'override' && (
                    <span title="you set this on this position"
                          style={{ marginLeft: 5, fontSize: 9, fontWeight: 700,
                                   color: 'var(--accent, #9a6b00)' }}>SET</span>
                  )}
                  {p.target != null && p.ltp ? <Dist pct={((p.target - p.ltp) / p.ltp) * 100} /> : null}
                </td>
                {/* Trail is editable like SL and target (2026-08-14). It governs
                    where a WINNER exits, so an operator able to move the stop but
                    not the trail can only cut losses, never protect a run — the
                    side of this book that needs it (avg win Rs 338 vs loss Rs 1,743).
                    The number is a PERCENT, which is why it is suffixed. */}
                {/* TRAIL IS EDITED AS A PRICE, like SL and target (2026-08-14).
                    It previously edited the trailing DISTANCE (%) while the line
                    beneath showed the ARM price from a different knob, so typing
                    80 left "arms 70.03" underneath and the edit looked broken.
                    One number now, in the same unit as every other price on the
                    row; the percentage is derived from entry, in code. */}
                <td style={{ ...rt, fontSize: 11 }}>
                  <EditNum value={p.trailArmsAt ?? null} tone="var(--a-ink)"
                           busy={busy === `${uid}:${p.sym}:p`}
                           onSave={(v) => onProtect(p.sym, undefined, undefined, v)} />
                  {p.trailArmSource === 'override' && (
                    <span title="you set this arm price on this position"
                          style={{ marginLeft: 5, fontSize: 9, fontWeight: 700,
                                   color: 'var(--accent, #9a6b00)' }}>SET</span>
                  )}
                  <div style={{ fontSize: 10, marginTop: 1 }}>
                    {p.trailActive
                      ? <span style={{ color: 'var(--a-up)', fontWeight: 700 }}>ARMED</span>
                      : p.trailArmsAt != null && p.entry
                        ? <span style={{ color: 'var(--a-mute)' }}>
                            +{(((p.trailArmsAt - p.entry) / p.entry) * 100).toFixed(1)}% to arm
                          </span>
                        : null}
                  </div>
                </td>
                <td style={{ ...cell, textAlign: 'right' }}>
                  <button disabled={busy === `${uid}:${p.sym}`}
                    onClick={() => onExit(p.sym, label)}
                    style={{ ...btn, color: 'var(--a-down)',
                             borderColor: 'color-mix(in oklab, var(--a-down) 40%, transparent)' }}>
                    {busy === `${uid}:${p.sym}` ? '…' : 'Exit'}
                  </button>
                </td>
              </tr>
              {(() => {
            const a = p.advice;
            const vColor = a?.verdict === 'EXIT' ? 'var(--a-down)'
              : a?.verdict === 'TRIM' ? 'var(--accent, #9a6b00)' : 'var(--a-up)';
            const open = !!openWhy[p.sym];
            const chartOn = !!openChart[p.sym];
            const infoOn = !!openInfo[p.sym];
            return (
              <tr>
                <td colSpan={9} style={{
                  padding: '4px 10px 9px', borderBottom: '1px solid var(--a-line)',
                  background: 'color-mix(in oklab, var(--a-well) 60%, transparent)',
                }}>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'baseline', flexWrap: 'wrap' }}>
                    {a && (
                      <>
                        <span style={{
                          fontSize: 10, fontWeight: 800, letterSpacing: '.05em', padding: '2px 9px',
                          borderRadius: 999, color: vColor,
                          background: `color-mix(in oklab, ${vColor} 12%, transparent)`,
                          border: `1px solid color-mix(in oklab, ${vColor} 30%, transparent)`,
                        }}>{a.verdict}</span>
                        <span style={{ fontSize: 12, fontWeight: 650 }}>{a.headline}</span>
                        {a.sr && (
                          <span style={{ fontSize: 11.5, color: 'var(--a-mute)' }}>
                            {a.sr.underlying} {a.sr.spot.toLocaleString('en-IN')} ·
                            {' '}S <b style={{ color: 'var(--a-up)' }}>{a.sr.support.toLocaleString('en-IN')}</b>
                            {' '}/ R <b style={{ color: 'var(--a-down)' }}>{a.sr.resistance.toLocaleString('en-IN')}</b>
                            {' '}({a.sr.basis})
                          </span>
                        )}
                      </>
                    )}
                    <span style={{ marginLeft: 'auto', display: 'inline-flex', gap: 6 }}>
                      <button onClick={() => setOpenInfo((s) => ({ ...s, [p.sym]: !infoOn }))}
                        title="How the strategy selected this trade — thesis, conviction and every news driver recorded at entry"
                        style={{ ...btn, fontSize: 10.5, padding: '2px 9px',
                                 fontWeight: infoOn ? 800 : 600 }}>
                        ⓘ why this trade
                      </button>
                      <button onClick={() => toggleChart(p.sym)}
                        style={{ ...btn, fontSize: 10.5, padding: '2px 9px',
                                 fontWeight: chartOn ? 800 : 600 }}>
                        {chartOn ? 'hide chart' : 'chart'}
                      </button>
                      {a && (
                        <button onClick={() => setOpenWhy((s) => ({ ...s, [p.sym]: !open }))}
                          style={{ ...btn, fontSize: 10.5, padding: '2px 9px' }}>
                          {open ? 'hide verdict detail' : `verdict detail (${a.reasons.length})`}
                        </button>
                      )}
                    </span>
                  </div>
                  {open && a && (
                    <ul style={{ margin: '7px 0 0', paddingLeft: 18, display: 'grid', gap: 3 }}>
                      {a.reasons.map((r, i) => (
                        <li key={i} style={{
                          fontSize: 11.5, lineHeight: 1.45,
                          color: r.tone === 'good' ? 'var(--a-up)'
                            : r.tone === 'bad' ? 'var(--a-down)' : 'var(--a-ink)',
                        }}>{r.text}</li>
                      ))}
                    </ul>
                  )}
                  {infoOn && <WhyTrade p={p} />}
                  {chartOn && (
                    charts[p.sym] === 'loading' || !charts[p.sym]
                      ? <div style={{ fontSize: 11.5, color: 'var(--a-mute)', padding: '8px 0 2px' }}>loading chart…</div>
                      : <PosChart data={charts[p.sym] as ChartResp} entry={p.entry ?? null}
                                  stop={p.stopPrice ?? p.sl ?? null} target={p.target ?? null} />
                  )}
                </td>
              </tr>
            );
              })()}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Today's premium curve for one open position, with the levels that decide its
 *  fate drawn on the same axis: entry (grey), the stop in force (red), target
 *  (green). Same dependency-free SVG idiom as IntradaySparkline — a chart that
 *  needs a library is a chart that breaks with one. */
function PosChart({ data, entry, stop, target }: {
  data: ChartResp; entry: number | null; stop: number | null; target: number | null;
}) {
  if (!data.success || !data.bars.length) {
    return <div style={{ fontSize: 11.5, color: 'var(--a-mute)', padding: '8px 0 2px' }}>
      chart unavailable{data.error ? ` — ${data.error}` : ''}</div>;
  }
  const W = 680, H = 130, pad = 6, padR = 54;
  const closes = data.bars.map((b) => b.c);
  const levels = [entry, stop, target].filter((v): v is number => v != null && v > 0);
  const lo = Math.min(...closes, ...levels);
  const hi = Math.max(...closes, ...levels);
  const span = hi - lo || 1;
  const x = (i: number) => pad + (i / Math.max(1, closes.length - 1)) * (W - pad - padR);
  const y = (v: number) => pad + (1 - (v - lo) / span) * (H - pad * 2);
  const line = closes.map((v, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
  const last = closes[closes.length - 1];
  const up = last >= closes[0];
  const lvl = (v: number | null, color: string, label: string) => (v == null || v <= 0 ? null : (
    <g key={label}>
      <line x1={pad} x2={W - padR} y1={y(v)} y2={y(v)} stroke={color} strokeWidth={1}
            strokeDasharray="5 4" opacity={0.75} />
      <text x={W - padR + 4} y={y(v) + 3.5} fontSize={9.5} fill={color} fontWeight={700}>
        {label} {v.toFixed(2)}
      </text>
    </g>
  ));
  const t0 = new Date(data.bars[0].t); const t1 = new Date(data.bars[data.bars.length - 1].t);
  const hhmm = (d: Date) => d.toLocaleTimeString('en-IN',
    { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' });
  return (
    <div style={{ marginTop: 8 }}>
      <svg viewBox={`0 0 ${W} ${H}`} style={{ width: '100%', maxWidth: 680, display: 'block' }}>
        <path d={line} fill="none" stroke={up ? 'var(--a-up)' : 'var(--a-down)'} strokeWidth={1.6} />
        {lvl(entry, 'var(--a-mute)', 'entry')}
        {lvl(stop, 'var(--a-down)', 'stop')}
        {lvl(target, 'var(--a-up)', 'target')}
        <circle cx={x(closes.length - 1)} cy={y(last)} r={2.6}
                fill={up ? 'var(--a-up)' : 'var(--a-down)'} />
      </svg>
      <div style={{ fontSize: 10, color: 'var(--a-mute)', display: 'flex', justifyContent: 'space-between', maxWidth: 680 }}>
        <span>{hhmm(t0)} IST · {data.resolution ?? '1MIN'}</span>
        <span>{hhmm(t1)} IST · last {last.toFixed(2)}</span>
      </div>
    </div>
  );
}

/** The ⓘ panel: how the strategy selected this trade — generator, conviction,
 *  entry time, thesis, and EVERY news driver recorded at entry (headline,
 *  source, score, publish time). This evidence is persisted precisely so the
 *  operator can decide whether to trust an open position without grepping the
 *  database; adopted manual rows say so instead of inventing a story. */
function WhyTrade({ p }: { p: Pos }) {
  const genLabel: Record<string, string> = {
    'bounce-news': 'Agentic Bounce + News', 'index-intel': 'Index Intelligence',
    'index-trend': 'Index Trend', 'mcx-momentum': 'Commodity Momentum',
  };
  const opened = p.openedAt
    ? new Date(/(?:Z|[+-]\d{2}:?\d{2})$/.test(p.openedAt) ? p.openedAt : `${p.openedAt}Z`)
        .toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' })
    : null;
  const manual = !p.generator && /manually opened/i.test(p.why || '');
  const a = p.advice;
  // A manual position has no engine thesis, and saying so was the ENTIRE panel
  // — which told the operator something they already knew and nothing they
  // could act on (user, 2026-08-13). For these rows the useful question is not
  // "why was it opened" but "should I still be in it", so the panel now leads
  // with the assessment: the verdict, what is helping, what is hurting, and the
  // levels that decide it. The engine-thesis view is unchanged for engine trades.
  const tone = (t: string) => t === 'good' ? 'var(--up, #0b7a5e)'
    : t === 'bad' ? 'var(--down, #b8352c)' : 'var(--a-ink)';
  const helping = (a?.reasons || []).filter((r) => r.tone === 'good');
  const hurting = (a?.reasons || []).filter((r) => r.tone === 'bad');
  const context = (a?.reasons || []).filter(
    (r) => r.tone === 'neutral' && r.source !== 'entry');
  // Drop the adoption placeholder — "Opened manually outside Green Book" is not
  // a news driver, it is the absence of one.
  const drivers = (p.drivers || []).filter(
    (d) => !/manually opened|adoption/i.test(d.title || ''));

  return (
    <div style={{
      marginTop: 8, padding: '9px 12px', borderRadius: 9,
      background: 'var(--a-surface)', border: '1px solid var(--a-line)', maxWidth: 680,
    }}>
      <div style={{ fontSize: 11, fontWeight: 700, letterSpacing: '.05em',
                    textTransform: 'uppercase', color: 'var(--a-mute)', marginBottom: 5 }}>
        {manual ? 'Hold or sell — assessment' : 'How this trade was selected'}
      </div>

      {manual ? (
        <>
          {a ? (
            <div style={{ fontSize: 12.5, lineHeight: 1.55, marginBottom: 6 }}>
              <b style={{ color: a.verdict === 'EXIT' ? 'var(--a-down)'
                : a.verdict === 'TRIM' ? 'var(--accent, #9a6b00)' : 'var(--a-up)' }}>
                {a.verdict}
              </b> — {a.headline}
              {opened && <span style={{ color: 'var(--a-mute)' }}> · your entry {opened} IST</span>}
            </div>
          ) : (
            <div style={{ fontSize: 12.5, marginBottom: 6, color: 'var(--a-mute)' }}>
              Reading the current setup…
            </div>
          )}
          {!!hurting.length && (
            <div style={{ marginTop: 4 }}>
              <div style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--a-down)' }}>Against holding</div>
              <ul style={{ margin: '3px 0 0', paddingLeft: 16, display: 'grid', gap: 2 }}>
                {hurting.map((r, i) => (
                  <li key={i} style={{ fontSize: 11.5, lineHeight: 1.45, color: tone(r.tone) }}>{r.text}</li>
                ))}
              </ul>
            </div>
          )}
          {!!helping.length && (
            <div style={{ marginTop: 6 }}>
              <div style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--a-up)' }}>In favour of holding</div>
              <ul style={{ margin: '3px 0 0', paddingLeft: 16, display: 'grid', gap: 2 }}>
                {helping.map((r, i) => (
                  <li key={i} style={{ fontSize: 11.5, lineHeight: 1.45, color: tone(r.tone) }}>{r.text}</li>
                ))}
              </ul>
            </div>
          )}
          {!!context.length && (
            <div style={{ marginTop: 6 }}>
              <div style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--a-mute)' }}>Where it stands</div>
              <ul style={{ margin: '3px 0 0', paddingLeft: 16, display: 'grid', gap: 2 }}>
                {context.map((r, i) => (
                  <li key={i} style={{ fontSize: 11.5, lineHeight: 1.45, color: 'var(--a-ink)' }}>{r.text}</li>
                ))}
              </ul>
            </div>
          )}
        </>
      ) : (
        <div style={{ fontSize: 12, lineHeight: 1.55 }}>
          <b>{genLabel[p.generator || ''] || p.generator || 'Auto-trader signal'}</b>
          {p.convictionPct != null && <> at <b>{Math.round(p.convictionPct)}%</b> conviction</>}
          {opened && <> · entered {opened} IST</>}
          {p.why && <> — {p.why}</>}
        </div>
      )}

      {!!drivers.length && (
        <div style={{ marginTop: 7 }}>
          <div style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--a-mute)', marginBottom: 4 }}>
            News drivers at entry ({drivers.length})
          </div>
          <ul style={{ margin: 0, paddingLeft: 16, display: 'grid', gap: 3 }}>
            {drivers.map((d, i) => (
              <li key={i} style={{ fontSize: 11.5, lineHeight: 1.45 }}>
                {d.title || '(untitled)'}
                <span style={{ color: 'var(--a-mute)' }}>
                  {d.source ? ` — ${d.source}` : ''}
                  {d.score != null ? ` · score ${d.score > 0 ? '+' : ''}${d.score}` : ''}
                  {d.published ? ` · ${new Date(d.published).toLocaleTimeString('en-IN',
                    { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' })} IST` : ''}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/** Distance to a stop/target. "46.88" means nothing at a glance; "18% away"
 *  means everything. Turns red inside 5% so a position about to trip stands out
 *  without reading numbers. */
function Dist({ pct }: { pct: number }) {
  const near = Math.abs(pct) < 5;
  return (
    <span style={{ marginLeft: 6, fontSize: 10, fontWeight: 600, color: near ? 'var(--a-down)' : 'var(--a-mute)' }}>
      {pct >= 0 ? '' : '-'}{Math.abs(pct).toFixed(1)}%
    </span>
  );
}

/** Click-to-edit price. Only the edited field is sent, so changing a stop cannot
 *  silently clear a target. Stays out of edit mode while saving so the 1s tick
 *  poll cannot overwrite what is being typed. */
function EditNum({ value, tone: c, busy, onSave, suffix = '' }: {
  value: number | null; tone: string; busy: boolean; onSave: (v: number) => void;
  suffix?: string;
}) {
  const [editing, setEditing] = useState(false);
  const [txt, setTxt] = useState('');
  if (!editing) {
    return (
      <button title="Click to edit"
        onClick={() => { setTxt(value != null ? String(value) : ''); setEditing(true); }}
        style={{ font: 'inherit', fontSize: 12, fontWeight: 600, cursor: 'pointer', color: c,
                 background: 'transparent', border: 'none', padding: 0,
                 borderBottom: '1px dashed color-mix(in oklab, currentColor 45%, transparent)',
                 fontVariantNumeric: 'tabular-nums' }}>
        {busy ? '…' : value != null ? `${value.toFixed(2)}${suffix}` : 'set'}
      </button>
    );
  }
  const commit = () => {
    const n = Number(txt);
    setEditing(false);
    if (Number.isFinite(n) && n > 0 && n !== value) onSave(n);
  };
  return (
    <input autoFocus type="number" step="0.05" value={txt}
      onChange={(e) => setTxt(e.target.value)} onBlur={commit}
      onKeyDown={(e) => { if (e.key === 'Enter') commit(); if (e.key === 'Escape') setEditing(false); }}
      style={{ font: 'inherit', fontSize: 12, width: 78, textAlign: 'right', padding: '2px 6px',
               borderRadius: 6, color: c, border: `1px solid ${c}`,
               background: 'var(--a-surface)', fontVariantNumeric: 'tabular-nums' }} />
  );
}

// Hairline rules + tabular figures, matching the shared dense-table spec in
// styles/admin.css. Kept as objects because this table also carries inline
// per-cell colour (direction), which a class cannot express row by row.
const cell: React.CSSProperties = {
  padding: '8px 10px', borderBottom: '1px solid var(--a-hair)',
  fontSize: 12.5, color: 'var(--a-ink-2)',
};
const rt: React.CSSProperties = {
  ...cell, textAlign: 'right', fontVariantNumeric: 'tabular-nums',
};
const btn: React.CSSProperties = {
  font: 'inherit', fontSize: 11.5, fontWeight: 600, cursor: 'pointer',
  padding: '5px 12px', borderRadius: 8, border: '1px solid var(--a-line)',
  background: 'var(--a-surface)', color: 'var(--a-ink)',
};

function Pad({ children }: { children: React.ReactNode }) {
  return <div style={{ padding: '14px 16px', fontSize: 12.5, color: 'var(--a-mute)' }}>{children}</div>;
}

function Note({ children, tone: t }: { children: React.ReactNode; tone?: 'bad' }) {
  return (
    <div style={{
      fontSize: 12.5, lineHeight: 1.6, padding: '13px 15px', borderRadius: 10,
      color: t === 'bad' ? 'var(--a-down)' : 'var(--a-mute)', background: 'var(--a-well)',
      border: `1px solid ${t === 'bad' ? 'color-mix(in oklab, var(--a-down) 30%, transparent)' : 'var(--a-line)'}`,
    }}>{children}</div>
  );
}


/** LIVE trading on/off — the real-money kill switch, per account.
 *  Reads live_settings.enabled, the flag the ORDER PATH actually checks (not
 *  live_trade_toggle, which only feeds the UI and routinely disagrees). Red when
 *  armed, because "real orders can fire" is the state worth noticing. */
function Switch({ on, busy, onChange }: {
  on: boolean; busy: boolean; onChange: (on: boolean) => void;
}) {
  const c = on ? 'var(--a-down)' : 'var(--a-mute)';
  return (
    <button
      onClick={() => onChange(!on)} disabled={busy}
      title={on ? 'Live trading ARMED — click to stop' : 'Live trading OFF — click to arm'}
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 6,
        font: 'inherit', fontSize: 10, fontWeight: 700, letterSpacing: '.04em',
        cursor: busy ? 'wait' : 'pointer', padding: '3px 10px', borderRadius: 999,
        color: c, background: `color-mix(in oklab, ${c} 12%, transparent)`,
        border: `1px solid color-mix(in oklab, ${c} 32%, transparent)`,
        whiteSpace: 'nowrap',
      }}>
      <span style={{
        width: 7, height: 7, borderRadius: '50%', background: c,
        boxShadow: on ? `0 0 0 3px color-mix(in oklab, ${c} 22%, transparent)` : 'none',
      }} />
      {busy ? '…' : on ? 'LIVE ON' : 'LIVE OFF'}
    </button>
  );
}
