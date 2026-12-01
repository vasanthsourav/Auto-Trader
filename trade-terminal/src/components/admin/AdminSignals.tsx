/**
 * Admin · Signals — every signal currently in reach, across ALL accounts.
 *
 * The portal could show what each account HOLDS but not what its engine is
 * PROPOSING right now — the pick-list an operator would buy from lived only in
 * each user's own dashboard. This shows the live signal cache per account in
 * one place (user request 2026-08-12: "I need the signals tab so that I can
 * see what are all the signals in reach").
 *
 * Buys by SIGNAL ID via /api/admin/order (user request 2026-08-12: buy button
 * on the signal itself). The id is re-read from the account's live cache
 * server-side, so a card that went stale between render and click is REFUSED,
 * never guessed at — and every RISK gate still runs; only advisory filters
 * (judge, conviction bar) are skipped because the operator is deciding.
 * Signals are fetched PER ACCOUNT because they depend on that user's segment
 * switches and thresholds — merging them into one anonymous list would invite
 * buying account B a contract only account A's engine proposed.
 *
 * Polls every second (user request): the backend live-re-prices each list
 * with a batched quote, so premium and trade cost move tick-by-tick on
 * screen. Interval refreshes are SILENT (no busy flicker); only the manual
 * button shows state.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { itb } from '../../lib/itbApi';

interface SigRow {
  id?: string; optionSymbol?: string | null; symbol?: string;
  side?: string; segment?: string | null; convictionPct?: number | null;
  estPremium?: number | null; lotSize?: number | null; tradeCost?: number | null;
  generator?: string | null; livePriced?: boolean;
}
interface SigResp { success: boolean; uid: string; signals: SigRow[]; error?: string }

// The segments this book actually trades. A signal whose segment the API did
// not set is bucketed by exchange rather than dropped — an unlabelled signal is
// still a real one, and hiding it would misrepresent what is in reach.
const SEGMENTS = ['INDEX', 'STOCK', 'MCX'] as const;

function segOf(sig: SigRow): string {
  const raw = (sig.segment ?? '').toUpperCase();
  if (raw.includes('INDEX') || raw === 'IDX') return 'INDEX';
  if (raw.includes('MCX') || raw.includes('COMMODIT')) return 'MCX';
  if (raw.includes('STOCK') || raw.includes('EQ')) return 'STOCK';
  const sym = (sig.optionSymbol ?? sig.symbol ?? '').toUpperCase();
  if (/^(NIFTY|BANKNIFTY|FINNIFTY|SENSEX|MIDCPNIFTY|BANKEX)/.test(sym)) return 'INDEX';
  if (/_MFO$|^(GOLD|SILVER|CRUDE|NATURAL|COPPER|ZINC|LEAD|NICKEL|ALUMINI)/.test(sym)) return 'MCX';
  return 'STOCK';
}
interface WhyStep { step: string; ok: boolean; detail: string }
interface WhyResp {
  success: boolean; symbol: string; present: boolean;
  steps: WhyStep[];
  signal?: { optionSymbol?: string; side?: string; convictionPct?: number;
             generator?: string; estPremium?: number; tradeCost?: number;
             stale?: boolean; staleReasons?: string[] };
  error?: string;
}

const money = (n?: number | null) =>
  n == null ? '—' : `₹${Math.abs(n).toLocaleString('en-IN', { maximumFractionDigits: 0 })}`;

const POLL_MS = 1000;

/** The "why isn't my stock here?" answer: the generation chain walked step by
 *  step, with the first failing step carrying the explanation. A list that only
 *  shows what DID fire cannot tell an operator what happened to the name they
 *  actually watch, and "not in the list" has half a dozen very different
 *  causes — no listed options, wrong scan tier, too few bars, no reversal
 *  pattern, or simply out-ranked this cycle. */
function WhyPanel({ w }: { w: WhyResp | 'loading' }) {
  if (w === 'loading') {
    return <div style={{ fontSize: 12, color: 'var(--mute)', padding: '6px 0 10px' }}>
      checking the generation chain…</div>;
  }
  if (w.error) {
    return <div style={{ fontSize: 12, color: 'var(--down)', padding: '6px 0 10px' }}>
      {w.error}</div>;
  }
  const s = w.signal;
  return (
    <div style={{
      margin: '2px 0 12px', padding: '10px 12px', borderRadius: 9,
      background: 'var(--paper-2)', border: '1px solid var(--rule, #e3e7ee)',
    }}>
      <div style={{ fontSize: 12.5, fontWeight: 700, marginBottom: 6 }}>
        {w.symbol} — {w.present ? 'is in the list' : 'produced no signal'}
      </div>
      {w.present && s && (
        <div style={{ fontSize: 12, marginBottom: 6 }}>
          {s.optionSymbol} · {s.side} · {s.convictionPct}% · {s.generator}
          {s.stale && <span style={{ color: 'var(--down)', fontWeight: 700 }}> · STALE, will not fire</span>}
          {!!s.staleReasons?.length && (
            <ul style={{ margin: '4px 0 0', paddingLeft: 16 }}>
              {s.staleReasons.map((x, i) => (
                <li key={i} style={{ fontSize: 11.5, color: 'var(--mute)' }}>{x}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      <ol style={{ margin: 0, paddingLeft: 18, display: 'grid', gap: 4 }}>
        {w.steps.map((st, i) => (
          <li key={i} style={{ fontSize: 11.5, lineHeight: 1.5,
                               color: st.ok ? 'var(--ink)' : 'var(--down)' }}>
            <b>{st.ok ? '✓' : '✗'} {st.step}</b> — {st.detail}
          </li>
        ))}
      </ol>
    </div>
  );
}

export default function AdminSignals({ token }: { token: string }) {
  const [accounts, setAccounts] = useState<string[]>([]);
  // ONE ACCOUNT AT A TIME (2026-08-14). Rendering every client's pick-list at
  // once produced a wall of near-identical tables — the engines propose similar
  // contracts — and the Buy button is per-account, so the risk was reading one
  // account's row and buying on another. '' means all, but the default is the
  // first account so the page opens on something specific.
  const [sel, setSel] = useState<string>('');
  // '' = every segment. Signals are grouped by segment below regardless; this
  // narrows which groups render.
  const [seg, setSeg] = useState<string>('');
  const [bySigs, setBySigs] = useState<Record<string, SigResp>>({});
  const [updatedAt, setUpdatedAt] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Per-signal buy state: id -> 'busy' | 'ok' | error text.
  const [buying, setBuying] = useState<Record<string, string>>({});
  // Symbol search (user request 2026-08-12): filter the list, and when a
  // symbol produced NO signal, explain what stopped it — everyone watches
  // their own favourites and "it isn't here" is not an answer.
  const [q, setQ] = useState('');
  const [why, setWhy] = useState<Record<string, WhyResp | 'loading'>>({});
  // One poll in flight at a time — a slow response must not stack requests.
  const inFlight = useRef(false);

  useEffect(() => {
    itb.get<{ accounts: { uid: string }[] }>(
      `/api/admin/accounts?deep=false&adminToken=${encodeURIComponent(token)}`)
      .then(r => {
        const list = (r.accounts ?? []).map(a => a.uid);
        setAccounts(list);
        setSel((cur) => cur || list[0] || '');
      })
      .catch(e => setErr((e as Error).message));
  }, [token]);

  const load = useCallback(async (silent = false) => {
    if (!accounts.length || inFlight.current) return;
    inFlight.current = true;
    if (!silent) setBusy(true);
    const out: Record<string, SigResp> = {};
    await Promise.all(accounts.map(async (uid) => {
      try {
        out[uid] = await itb.get<SigResp>(
          `/api/admin/signals?target=${encodeURIComponent(uid)}&adminToken=${encodeURIComponent(token)}`);
      } catch (e) {
        out[uid] = { success: false, uid, signals: [], error: (e as Error).message };
      }
    }));
    setBySigs(out);
    setUpdatedAt(new Date().toLocaleTimeString('en-IN',
      { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }));
    if (!silent) setBusy(false);
    inFlight.current = false;
  }, [accounts, token]);

  useEffect(() => {
    load();
    const id = setInterval(() => load(true), POLL_MS);
    return () => clearInterval(id);
  }, [load]);

  // Ask the backend to walk the generation chain for one symbol on one
  // account. Only fires on an explicit Enter/click — never on every keystroke:
  // it re-fetches intraday bars server-side.
  const askWhy = useCallback(async (uid: string, sym: string) => {
    const key = `${uid}:${sym}`;
    setWhy((w) => ({ ...w, [key]: 'loading' }));
    try {
      const r = await itb.get<WhyResp>(
        `/api/admin/signal-why?target=${encodeURIComponent(uid)}`
        + `&symbol=${encodeURIComponent(sym)}&adminToken=${encodeURIComponent(token)}`);
      setWhy((w) => ({ ...w, [key]: r }));
    } catch (e) {
      setWhy((w) => ({ ...w, [key]: {
        success: false, symbol: sym, present: false, steps: [],
        error: (e as Error).message } }));
    }
  }, [token]);

  const buy = useCallback(async (uid: string, s: SigRow) => {
    const id = String(s.id ?? '');
    if (!id || buying[id] === 'busy') return;
    const ok = window.confirm(
      `REAL ORDER on ${uid}:\n\nBUY ${s.optionSymbol ?? s.symbol} (${s.side ?? '?'})`
      + `\nEst. premium ₹${s.estPremium ?? '?'} × lot ${s.lotSize ?? '?'}`
      + ` ≈ ₹${(s.tradeCost ?? 0).toLocaleString('en-IN')}\n\nEvery risk gate still runs. Proceed?`);
    if (!ok) return;
    setBuying(b => ({ ...b, [id]: 'busy' }));
    try {
      const r = await itb.post<{ success: boolean; reason?: string }>(
        '/api/admin/order',
        { target: uid, signalId: id, adminToken: token, confirm: true });
      setBuying(b => ({ ...b, [id]: r.success ? 'ok' : (r.reason || 'refused') }));
    } catch (e) {
      setBuying(b => ({ ...b, [id]: (e as Error).message || 'failed' }));
    }
    setTimeout(() => setBuying(b => {
      const { [id]: _drop, ...rest } = b;
      return rest;
    }), 8000);
  }, [buying, token]);

  const card: React.CSSProperties = {
    background: 'var(--paper-2)', border: '1px solid var(--rule, #e3e7ee)',
    borderRadius: 12, padding: '12px 14px',
  };
  const th: React.CSSProperties = {
    textAlign: 'left', fontSize: 10, fontWeight: 700, letterSpacing: '.05em',
    textTransform: 'uppercase', color: 'var(--mute)', padding: '0 8px 6px',
    borderBottom: '1.5px solid var(--rule, #e3e7ee)', whiteSpace: 'nowrap',
  };
  const td: React.CSSProperties = {
    padding: '7px 8px', borderBottom: '1px solid var(--rule, #e3e7ee)',
    fontVariantNumeric: 'tabular-nums', verticalAlign: 'top', fontSize: 12.5,
  };
  const chip = (bg: string, fg: string): React.CSSProperties => ({
    display: 'inline-block', fontSize: 10, fontWeight: 700, letterSpacing: '.04em',
    padding: '2px 8px', borderRadius: 999, color: fg,
    background: `color-mix(in oklab, ${bg} 12%, transparent)`,
    border: `1px solid color-mix(in oklab, ${bg} 30%, transparent)`,
  });
  const sideChip = (side?: string) =>
    side === 'PE' || side === 'SELL'
      ? chip('var(--down, #b8352c)', 'var(--down, #b8352c)')
      : chip('var(--up, #0b7a5e)', 'var(--up, #0b7a5e)');

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
        <div style={{ fontSize: 12.5, color: 'var(--mute)' }}>
          The engine&apos;s current pick-list per account, live-priced every second
          {updatedAt ? ` · updated ${updatedAt} IST` : ''}. Buy places a REAL order
          by signal id — a stale card is refused server-side, and every risk gate runs.
        </div>
        <select value={sel} onChange={(e) => setSel(e.target.value)}
          style={{ font: 'inherit', fontSize: 12.5, padding: '7px 10px', borderRadius: 8,
                   border: '1px solid var(--rule, #e3e7ee)', background: 'var(--card)',
                   color: 'var(--ink)', fontWeight: 600 }}>
          <option value="">All accounts</option>
          {accounts.map((a) => <option key={a} value={a}>{a}</option>)}
        </select>
        <select value={seg} onChange={(e) => setSeg(e.target.value)}
          style={{ font: 'inherit', fontSize: 12.5, padding: '7px 10px', borderRadius: 8,
                   border: '1px solid var(--rule, #e3e7ee)', background: 'var(--card)',
                   color: 'var(--ink)' }}>
          <option value="">All segments</option>
          {SEGMENTS.map((x) => <option key={x} value={x}>{x}</option>)}
        </select>
        <input
          value={q} onChange={(e) => setQ(e.target.value.toUpperCase())}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && q.trim()) accounts.forEach((a) => askWhy(a, q.trim()));
          }}
          placeholder="Search a symbol (e.g. RELIANCE) — Enter to ask why"
          style={{ marginLeft: 'auto', font: 'inherit', fontSize: 12.5, width: 300,
                   padding: '7px 11px', borderRadius: 8, textTransform: 'uppercase',
                   border: '1px solid var(--rule, #e3e7ee)', background: 'var(--paper)',
                   color: 'var(--ink)' }} />
        {q && (
          <button onClick={() => { setQ(''); setWhy({}); }}
            style={{ font: 'inherit', fontSize: 12.5, cursor: 'pointer', padding: '7px 11px',
                     borderRadius: 8, border: '1px solid var(--rule)', background: 'var(--card)',
                     color: 'var(--mute)' }}>clear</button>
        )}
        {/* `load` takes an optional `silent` flag; wiring it straight to onClick
            passed React's MouseEvent as that argument, so a manual refresh ran
            in silent mode. Wrap it so the click means "not silent". */}
        <button onClick={() => void load()} disabled={busy}
          style={{ font: 'inherit', fontSize: 12.5, fontWeight: 600,
                   cursor: busy ? 'wait' : 'pointer', padding: '7px 14px', borderRadius: 8,
                   border: '1px solid var(--rule, #e3e7ee)', background: 'var(--card)',
                   color: 'var(--ink)' }}>
          {busy ? 'Refreshing…' : '⟳ Refresh'}
        </button>
      </div>
      {err && <div style={{ ...card, color: 'var(--down)' }}>{err}</div>}

      {(sel ? [sel] : accounts).map((uid) => {
        const r = bySigs[uid];
        const all = [...(r?.signals ?? [])]
          .sort((a, b) => (b.convictionPct ?? 0) - (a.convictionPct ?? 0));
        const needle = q.trim();
        const matched = needle
          ? all.filter((s) => (s.symbol ?? '').includes(needle)
                           || (s.optionSymbol ?? '').includes(needle))
          : all;
        const sigs = seg ? matched.filter((s) => segOf(s) === seg) : matched;
        // Grouped so an operator scanning for, say, an MCX entry is not reading
        // past thirty stock options to find it. Order is fixed rather than
        // by-count, so a segment does not move between refreshes.
        const groups: [string, SigRow[]][] = SEGMENTS
          .map((g) => [g, sigs.filter((x) => segOf(x) === g)] as [string, SigRow[]])
          .filter(([, rows]) => rows.length > 0);
        const wkey = `${uid}:${needle}`;
        const w = needle ? why[wkey] : undefined;
        return (
          <div key={uid} style={card}>
            <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, marginBottom: 8 }}>
              <div style={{ fontSize: 14, fontWeight: 700, letterSpacing: '-.01em' }}>{uid}</div>
              <div style={{ fontSize: 11.5, color: 'var(--mute)' }}>
                {r == null ? 'loading…'
                  : r.error ? ''
                    : needle ? `${sigs.length} match${sigs.length === 1 ? '' : 'es'} for "${needle}" of ${all.length} in reach`
                      : `${all.length} signal${all.length === 1 ? '' : 's'} in reach`}
              </div>
              {r?.error && (
                <div style={{ fontSize: 11.5, color: 'var(--down)' }}>{r.error}</div>
              )}
              {needle && !sigs.length && !w && (
                <button onClick={() => askWhy(uid, needle)}
                  style={{ font: 'inherit', fontSize: 11, fontWeight: 700, cursor: 'pointer',
                           padding: '3px 10px', borderRadius: 7, marginLeft: 'auto',
                           color: '#fff', background: 'var(--ink)', border: '1px solid var(--ink)' }}>
                  why no {needle} signal?
                </button>
              )}
            </div>
            {w && <WhyPanel w={w} />}
            {groups.map(([gname, grows]) => (
              <div key={gname} style={{ marginTop: 10 }}>
                <div style={{ display: 'flex', alignItems: 'baseline', gap: 8,
                              margin: '0 0 4px' }}>
                  <span style={{ fontSize: 10.5, fontWeight: 800, letterSpacing: '.08em',
                                 textTransform: 'uppercase', color: 'var(--ink)' }}>{gname}</span>
                  <span style={{ fontSize: 11, color: 'var(--mute)' }}>
                    {grows.length} signal{grows.length === 1 ? '' : 's'}
                  </span>
                </div>
              <div style={{ overflowX: 'auto' }}>
                <table style={{ borderCollapse: 'collapse', width: '100%', minWidth: 640 }}>
                  <thead>
                    <tr>
                      <th style={th}>Underlying</th>
                      <th style={th}>Contract</th>
                      <th style={th}>Side</th>
                      <th style={th}>Segment</th>
                      <th style={th}>Generator</th>
                      <th style={{ ...th, textAlign: 'right' }}>Conviction</th>
                      <th style={{ ...th, textAlign: 'right' }}>Premium (live)</th>
                      <th style={{ ...th, textAlign: 'right' }}>Lot</th>
                      <th style={{ ...th, textAlign: 'right' }}>Trade cost</th>
                      <th style={th} />
                    </tr>
                  </thead>
                  <tbody>
                    {grows.map((s, i) => {
                      const bid = String(s.id ?? i);
                      const bstate = buying[bid];
                      return (
                        <tr key={bid}>
                          <td style={{ ...td, fontWeight: 650 }}>{s.symbol ?? '—'}</td>
                          <td style={td}>{s.optionSymbol ?? '—'}</td>
                          <td style={td}><span style={sideChip(s.side)}>{s.side ?? '—'}</span></td>
                          <td style={td}>{s.segment ?? '—'}</td>
                          <td style={td}>{s.generator ?? '—'}</td>
                          <td style={{ ...td, textAlign: 'right', fontWeight: 700 }}>
                            {s.convictionPct == null ? '—' : `${Math.round(s.convictionPct)}%`}
                          </td>
                          <td style={{ ...td, textAlign: 'right',
                                       color: s.livePriced ? 'var(--ink)' : 'var(--mute)' }}
                              title={s.livePriced ? 'live quote' : 'cached price (quote unavailable)'}>
                            {money(s.estPremium)}{s.livePriced ? '' : ' *'}
                          </td>
                          <td style={{ ...td, textAlign: 'right' }}>{s.lotSize ?? '—'}</td>
                          <td style={{ ...td, textAlign: 'right', fontWeight: 650 }}>{money(s.tradeCost)}</td>
                          <td style={{ ...td, textAlign: 'right', whiteSpace: 'nowrap' }}>
                            {bstate && bstate !== 'busy' && bstate !== 'ok' ? (
                              <span style={{ fontSize: 11, color: 'var(--down)' }} title={bstate}>
                                {bstate.length > 34 ? `${bstate.slice(0, 34)}…` : bstate}
                              </span>
                            ) : (
                              <button onClick={() => buy(uid, s)} disabled={bstate === 'busy' || !s.id}
                                style={{ font: 'inherit', fontSize: 11.5, fontWeight: 700,
                                         cursor: bstate === 'busy' ? 'wait' : 'pointer',
                                         padding: '4px 12px', borderRadius: 7,
                                         color: bstate === 'ok' ? 'var(--accent-ink, #fff)' : '#fff',
                                         background: bstate === 'ok' ? 'var(--up, #0b7a5e)' : 'var(--ink)',
                                         border: '1px solid var(--ink)', opacity: s.id ? 1 : .4 }}>
                                {bstate === 'busy' ? '…' : bstate === 'ok' ? '✓ placed' : 'Buy'}
                              </button>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              </div>
            ))}
            {r != null && !r.error && sigs.length === 0 && !needle && (
              <div style={{ fontSize: 12.5, color: 'var(--mute)' }}>
                No signals in reach right now — the cache refreshes with the scan crons
                (every 5 min for tier-1 names, 15 min for the rest).
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
