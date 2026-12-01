import { Fragment, useEffect, useMemo, useState } from 'react';
import { itbFetch } from '../../lib/itbApi';
import { fmtPct } from '../primitives/format';

// Symbol IDs (same as useLiveIndices) — `getMultiQuote` returns the exact sn/exc/inst the
// derivative endpoints expect. Hardcoding those values doesn't work; the server is strict about casing.
const UNDERLYINGS: { key: string; label: string; symId: string; exc: string }[] = [
  { key: 'NIFTY',     label: 'NIFTY',     symId: '-21',  exc: 'NFO' },
  { key: 'BANKNIFTY', label: 'BANKNIFTY', symId: '-22',  exc: 'NFO' },
  { key: 'SENSEX',    label: 'SENSEX',    symId: '-101', exc: 'BFO' },
];

interface UnderlyingMeta { sn: string; exc: string; inst: string; ltp?: string; chgp?: string }
interface StrikeRow {
  prc: string;
  atm: boolean;
  ce: { sym: string; ltp: string; chgp: string; oi: string; dlt?: string; iv?: string; tht?: string };
  pe: { sym: string; ltp: string; chgp: string; oi: string; dlt?: string; iv?: string; tht?: string };
}

// Samco returns delta as a fraction (CE 0..1, PE -1..0) and IV as either a
// fraction (0.14) or a percent (14); inf/0 at illiquid strikes. Format safely.
function fmtDelta(v?: string): string {
  const n = Number(v);
  return Number.isFinite(n) && n !== 0 ? n.toFixed(2) : '—';
}
function fmtIv(v?: string): string {
  let n = Number(v);
  if (!Number.isFinite(n) || n <= 0) return '—';
  if (n < 3) n *= 100;              // fraction → percent
  return n > 300 ? '—' : `${n.toFixed(0)}%`;
}

const n = (s: string | number | null | undefined): number => (s == null ? 0 : parseFloat(String(s)) || 0);
const str = (v: unknown, dflt = ''): string => (v == null || v === '' ? dflt : String(v));

export default function DockOptionChain() {
  const [uid, setUid] = useState<string>('NIFTY');
  const underlying = UNDERLYINGS.find(u => u.key === uid)!;

  const [meta, setMeta] = useState<UnderlyingMeta | null>(null);
  const [expiries, setExpiries] = useState<string[]>([]);
  const [selectedExp, setSelectedExp] = useState<string>('');
  const [rows, setRows] = useState<StrikeRow[]>([]);
  const [live, setLive] = useState<Record<string, { ltp?: string; chgp?: string; oi?: string }>>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>('');

  // Step 1: preload underlying Quote via getMultiQuote to extract the exact sn/exc/inst the server expects.
  // 1. Underlying spot (backend batch quote).
  useEffect(() => {
    setMeta(null); setExpiries([]); setSelectedExp(''); setRows([]); setLive({}); setError('');
    let cancelled = false;
    setLoading(true);
    itbFetch<{ success: boolean; error?: string; quotes: any[] }>(`/api/samco3/quotes?symbols=${underlying.symId}`)
      .then(d => {
        if (cancelled) return;
        const q = d?.quotes?.[0];
        if (!d?.success || !q) {
          setError(d?.error || `No quote for ${underlying.key} — is your broker connected?`);
          setLoading(false);
          return;
        }
        setMeta({ sn: underlying.key, exc: underlying.exc, inst: 'Index Option',
                  ltp: str(q.ltp), chgp: str(q.changePct, '0') });
      })
      .catch(err => { if (!cancelled) { setError(err?.message || 'Network error'); setLoading(false); } });
    return () => { cancelled = true; };
  }, [uid]);

  // 2. Expiries (offline, from the broker's ScripMaster).
  useEffect(() => {
    if (!meta) return;
    let cancelled = false;
    const qs = new URLSearchParams({ symbol: meta.sn, exchange: meta.exc, instrument: meta.inst });
    itbFetch<{ success: boolean; error?: string; expiries: string[] }>(`/api/samco3/expiries?${qs}`)
      .then(d => {
        if (cancelled) return;
        const list = (d?.expiries || []).filter(Boolean);
        setExpiries(list);
        if (list.length) setSelectedExp(list[0]);
        else { setError(d?.error || 'No expiries returned'); setLoading(false); }
      })
      .catch(err => { if (!cancelled) { setError(err?.message || 'Network error'); setLoading(false); } });
    return () => { cancelled = true; };
  }, [meta]);

  // 3. The chain itself.
  useEffect(() => {
    if (!meta || !selectedExp) return;
    let cancelled = false;
    setLoading(true);
    const qs = new URLSearchParams({ symbol: meta.sn, expiry: selectedExp, exchange: meta.exc });
    itbFetch<{ success: boolean; error?: string; chain: any }>(`/api/samco3/option-chain?${qs}`)
      .then(d => {
        if (cancelled) return;
        if (!d?.success) { setError(d?.error || 'Failed to load option chain'); setRows([]); return; }
        const strikes = (d?.chain?.strPr || []).filter(Boolean);
        const STRIKES_EACH_SIDE = 15;
        let window = strikes;
        const atmIdx = strikes.findIndex((s: any) => !!s.atm);
        if (atmIdx >= 0) {
          window = strikes.slice(Math.max(0, atmIdx - STRIKES_EACH_SIDE), atmIdx + STRIKES_EACH_SIDE + 1);
        }
        const leg = (l: any) => ({ sym: str(l?.sym), ltp: str(l?.ltp, '—'), chgp: '0', oi: str(l?.oi, '0'),
                                   dlt: str(l?.delta), iv: str(l?.iv), tht: '' });
        setRows(window.map((s: any) => ({ prc: str(s.prc), atm: !!s.atm, ce: leg(s.ce), pe: leg(s.pe) })));
        setError('');
      })
      .catch(err => { if (!cancelled) setError(err?.message || 'Network error'); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [meta, selectedExp]);

  // 4. Live prices for the visible strikes — polled (5 s) through the backend.
  const syms = useMemo(
    () => rows.flatMap(r => [r.ce.sym, r.pe.sym]).filter(Boolean),
    [rows]
  );
  useEffect(() => {
    if (!syms.length) return;
    let cancelled = false;
    const load = async () => {
      for (let i = 0; i < syms.length; i += 50) {
        const part = syms.slice(i, i + 50);
        try {
          const d = await itbFetch<{ success: boolean; quotes: any[] }>(
            `/api/samco3/quotes?symbols=${encodeURIComponent(part.join(','))}`);
          if (cancelled || !d?.success) return;
          setLive(prev => {
            const next = { ...prev };
            for (const q of d.quotes || []) {
              next[String(q.token)] = { ltp: str(q.ltp), chgp: str(q.changePct, '0'), oi: str(q.oi, prev[String(q.token)]?.oi || '0') };
            }
            return next;
          });
        } catch { return; }
      }
    };
    load();
    const t = setInterval(load, 5000);
    return () => { cancelled = true; clearInterval(t); };
  }, [syms.join(',')]);

  const maxOI = Math.max(1, ...rows.map(r => Math.max(n(live[r.ce.sym]?.oi ?? r.ce.oi), n(live[r.pe.sym]?.oi ?? r.pe.oi))));
  const atmIdx = rows.findIndex(r => r.atm);

  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8, padding: '10px 12px', borderBottom: '1px solid var(--line)', fontSize: 12 }}>
        <div style={{ display: 'inline-flex', gap: 4 }}>
          {UNDERLYINGS.map(u => (
            <button
              key={u.key}
              onClick={() => setUid(u.key)}
              style={{
                padding: '4px 10px', borderRadius: 6, fontSize: 11, fontWeight: 600,
                background: uid === u.key ? 'var(--ink)' : 'var(--paper-3)',
                color: uid === u.key ? 'var(--paper)' : 'var(--ink-3)',
              }}
            >{u.label}</button>
          ))}
        </div>
        {meta && (
          <span className="mono" style={{ color: n(meta.chgp) >= 0 ? 'var(--up)' : 'var(--down)', fontSize: 11 }}>
            {meta.ltp} {fmtPct(n(meta.chgp), 2)}
          </span>
        )}
        <span style={{ color: 'var(--mute)', marginLeft: 6 }}>Expiry:</span>
        <select
          value={selectedExp}
          onChange={e => setSelectedExp(e.target.value)}
          disabled={!expiries.length}
          style={{ padding: '3px 8px', border: '1px solid var(--line-2)', borderRadius: 6, background: 'var(--paper-2)', fontSize: 11 }}
        >
          {expiries.length === 0 && <option value="">—</option>}
          {expiries.map(e => <option key={e} value={e}>{e}</option>)}
        </select>
        <div style={{ flex: 1 }} />
        {loading && <span style={{ color: 'var(--mute)', fontSize: 11 }}>Loading…</span>}
        {error && <span style={{ color: 'var(--down)', fontSize: 11 }}>{error}</span>}
      </div>
      {rows.length === 0 ? (
        <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>
          {loading ? 'Loading option chain…' : error ? '' : 'No strikes for this selection.'}
        </div>
      ) : (
        <div className="chain">
          <div className="chain-head">
            <div className="c">CALLS · OI · LTP · Δ·IV</div>
            <div className="c">STRIKE</div>
            <div className="c">Δ·IV · LTP · OI · PUTS</div>
          </div>
          {rows.map(r => {
            const ceLtp = live[r.ce.sym]?.ltp ?? r.ce.ltp;
            const ceChg = n(live[r.ce.sym]?.chgp ?? r.ce.chgp);
            const ceOi = n(live[r.ce.sym]?.oi ?? r.ce.oi);
            const peLtp = live[r.pe.sym]?.ltp ?? r.pe.ltp;
            const peChg = n(live[r.pe.sym]?.chgp ?? r.pe.chgp);
            const peOi = n(live[r.pe.sym]?.oi ?? r.pe.oi);
            const strike = n(r.prc);
            const atmPrice = atmIdx >= 0 ? n(rows[atmIdx].prc) : strike;
            return (
              <Fragment key={r.prc}>
                {r.atm && <div className="chain-atm" />}
                <div className="chain-row">
                  <div className={`c ce ${strike < atmPrice ? 'itm' : ''}`}>
                    <span style={{ color: 'var(--mute)', fontSize: 10 }}>{ceOi >= 1000 ? (ceOi / 1000).toFixed(0) + 'K' : ceOi}</span>
                    <span className="oi-bar"><span className="fill" style={{ width: `${(ceOi / maxOI) * 100}%` }} /></span>
                    <span className="ltp">{ceLtp}</span>
                    <span style={{ color: ceChg >= 0 ? 'var(--up)' : 'var(--down)', fontSize: 10 }}>{fmtPct(ceChg, 1)}</span>
                    <span style={{ color: 'var(--mute)', fontSize: 9, whiteSpace: 'nowrap' }} title="delta · implied volatility">Δ{fmtDelta(r.ce.dlt)} · {fmtIv(r.ce.iv)}</span>
                  </div>
                  <div className="c strike">{r.prc}</div>
                  <div className={`c pe ${strike > atmPrice ? 'itm' : ''}`}>
                    <span style={{ color: 'var(--mute)', fontSize: 9, whiteSpace: 'nowrap' }} title="delta · implied volatility">Δ{fmtDelta(r.pe.dlt)} · {fmtIv(r.pe.iv)}</span>
                    <span style={{ color: peChg >= 0 ? 'var(--up)' : 'var(--down)', fontSize: 10 }}>{fmtPct(peChg, 1)}</span>
                    <span className="ltp">{peLtp}</span>
                    <span className="oi-bar"><span className="fill" style={{ width: `${(peOi / maxOI) * 100}%` }} /></span>
                    <span style={{ color: 'var(--mute)', fontSize: 10 }}>{peOi >= 1000 ? (peOi / 1000).toFixed(0) + 'K' : peOi}</span>
                  </div>
                </div>
              </Fragment>
            );
          })}
        </div>
      )}
    </div>
  );
}