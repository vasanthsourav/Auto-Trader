// Drawer that opens when the user picks a symbol from the search bar.
// Equity / index → live quote + BUY/SELL form (CNC default).
// F&O-eligible underlying → adds an "Option chain" tab below the quote
// that lists expiries and the strike grid; each row has CE/PE BUY/SELL
// buttons that drop a small qty prompt → POST /api/samco3/option-order.

import { useEffect, useMemo, useState } from 'react';
import {
  type SamcoSearchRow, type SamcoQuote, type OptionChainStrike,
  samcoQuote, samcoExpiries, samcoOptionChain,
  placeEquityOrder, placeOptionOrder, getPreTrade,
} from '../../lib/itbApi';
import { fmtNum, fmtPct } from '../primitives/format';
import { isOptionable } from './SymbolSearchBar';

interface Props {
  row: SamcoSearchRow;
  onClose: () => void;
}

export default function SymbolDrawer({ row, onClose }: Props) {
  const label = row.sn || row.tsym || row.sym || '?';
  const symbolForOrder = row.sn || row.tsym?.split('-')[0] || row.sym || '';

  const [tab, setTab] = useState<'quote' | 'chain'>('quote');
  const [quote, setQuote] = useState<SamcoQuote | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Esc to close
  useEffect(() => {
    function onKey(e: KeyboardEvent) { if (e.key === 'Escape') onClose(); }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  // Fetch quote on open.
  useEffect(() => {
    let cancelled = false;
    samcoQuote(symbolForOrder)
      .then(q => { if (!cancelled) setQuote(q); })
      .catch(e => { if (!cancelled) setError((e as Error).message); });
    return () => { cancelled = true; };
  }, [symbolForOrder]);

  const showChainTab = isOptionable(row);

  return (
    <div
      onClick={onClose}
      style={{
        position: 'fixed', inset: 0, zIndex: 1000,
        background: 'rgba(20,17,13,0.45)',
        display: 'flex', alignItems: 'flex-start', justifyContent: 'center',
        padding: '5vh 1rem',
      }}
    >
      <div
        onClick={e => e.stopPropagation()}
        style={{
          background: 'var(--paper)', border: '1px solid var(--line)',
          borderRadius: 12, width: '100%', maxWidth: 880,
          maxHeight: '90vh', display: 'flex', flexDirection: 'column',
          boxShadow: '0 8px 32px rgba(20,17,13,0.18)', overflow: 'hidden',
        }}
      >
        {/* Header */}
        <div style={{
          padding: '12px 16px', borderBottom: '1px solid var(--line)',
          display: 'flex', alignItems: 'center', gap: 12,
        }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 16, fontWeight: 600 }}>{label}</div>
            <div style={{ fontSize: 11, color: 'var(--mute)' }}>
              {[row.exc, row.inst, row.tsym].filter(Boolean).join(' · ')}
            </div>
          </div>
          {quote && (
            <div style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"' }}>
              <div style={{ fontSize: 18, fontWeight: 500 }}>₹{fmtNum(quote.ltp)}</div>
              <div style={{ fontSize: 11, color: quote.change >= 0 ? 'var(--up)' : 'var(--down)' }}>
                {quote.change >= 0 ? '+' : ''}{fmtNum(quote.change)} ({fmtPct(quote.changePct)})
              </div>
            </div>
          )}
          <button
            onClick={onClose}
            aria-label="Close"
            style={{
              background: 'transparent', border: 'none', cursor: 'pointer',
              fontSize: 20, color: 'var(--mute)', padding: '0 4px',
            }}
          >×</button>
        </div>

        {/* Tabs */}
        {showChainTab && (
          <div style={{ display: 'flex', gap: 4, padding: '6px 16px 0', borderBottom: '1px solid var(--line)' }}>
            {(['quote', 'chain'] as const).map(t => (
              <button
                key={t}
                onClick={() => setTab(t)}
                style={{
                  padding: '8px 14px', fontSize: 13,
                  fontWeight: tab === t ? 600 : 500,
                  color: tab === t ? 'var(--ink)' : 'var(--ink-3)',
                  borderBottom: tab === t ? '2px solid var(--ink)' : '2px solid transparent',
                  marginBottom: -1, background: 'none', cursor: 'pointer',
                }}
              >
                {t === 'quote' ? 'Quote & order' : 'Option chain'}
              </button>
            ))}
          </div>
        )}

        {/* Body */}
        <div style={{ flex: 1, overflow: 'auto' }}>
          {error && <div style={{ padding: 12, fontSize: 12, color: 'var(--down)' }}>{error}</div>}
          {tab === 'quote' && <QuoteAndOrder symbol={symbolForOrder} quote={quote} />}
          {tab === 'chain' && <OptionChainTab underlying={symbolForOrder} />}
        </div>
      </div>
    </div>
  );
}

// ─── Quote + equity order ─────────────────────────────────────────────

function QuoteAndOrder({ symbol, quote }: { symbol: string; quote: SamcoQuote | null }) {
  const [side, setSide] = useState<'BUY' | 'SELL'>('BUY');
  const [qty, setQty] = useState('10');
  const [product, setProduct] = useState<'CNC' | 'MIS'>('CNC');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function place() {
    if (busy) return;
    setBusy(true); setResult(null); setError(null);
    try {
      const r = await placeEquityOrder({
        symbol, side, qty: Number(qty) || 0,
        product, order_type: 'MARKET',
      });
      setResult(`✓ ${r.orderNumber} · ${r.status}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div style={{ padding: 16, display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
      {/* Quote facts */}
      <div>
        <SectionLabel>Live quote</SectionLabel>
        {!quote ? (
          <div style={{ fontSize: 12, color: 'var(--mute)' }}>Loading…</div>
        ) : (
          <table className="tbl" style={{ width: '100%' }}>
            <tbody>
              <KV k="LTP" v={`₹${fmtNum(quote.ltp)}`} />
              <KV k="Change" v={`${quote.change >= 0 ? '+' : ''}${fmtNum(quote.change)} (${fmtPct(quote.changePct)})`} color={quote.change >= 0 ? 'var(--up)' : 'var(--down)'} />
              <KV k="Open / Prev close" v={`${fmtNum(quote.open ?? 0)} / ${fmtNum(quote.prevClose ?? 0)}`} />
              <KV k="Day high / low" v={`${fmtNum(quote.high ?? 0)} / ${fmtNum(quote.low ?? 0)}`} />
              <KV k="Volume" v={fmtNum(quote.volume ?? 0, 0)} />
            </tbody>
          </table>
        )}
      </div>

      {/* Order form */}
      <div>
        <SectionLabel>Paper order</SectionLabel>
        <div className="pt-toggle" style={{ width: '100%', marginBottom: 8 }}>
          <button className={side === 'BUY' ? 'on' : ''} onClick={() => setSide('BUY')} style={{ flex: 1, textAlign: 'center' }}>Buy</button>
          <button className={side === 'SELL' ? 'on' : ''} onClick={() => setSide('SELL')} style={{ flex: 1, textAlign: 'center' }}>Sell</button>
        </div>
        <Field label="Quantity">
          <input value={qty} onChange={e => setQty(e.target.value)} style={inputStyle} />
        </Field>
        <Field label="Product">
          <div className="pt-toggle" style={{ width: '100%' }}>
            {(['CNC', 'MIS'] as const).map(p => (
              <button key={p} className={product === p ? 'on' : ''} onClick={() => setProduct(p)} style={{ flex: 1, textAlign: 'center' }}>{p}</button>
            ))}
          </div>
        </Field>
        <button
          className="btn-primary"
          onClick={place}
          disabled={busy || !Number(qty)}
          style={{
            width: '100%', marginTop: 8, fontSize: 13, padding: '8px 12px',
            background: side === 'BUY' ? 'var(--up)' : 'var(--down)',
            justifyContent: 'center',
          }}
        >
          {busy ? 'Placing…' : `${side} ${symbol}`}
        </button>
        {result && <div style={{ marginTop: 8, fontSize: 11, color: 'var(--up)', fontFamily: 'var(--font-mono)' }}>{result}</div>}
        {error && <div style={{ marginTop: 8, fontSize: 11, color: 'var(--down)' }}>{error}</div>}
        <div style={{ marginTop: 8, fontSize: 10, color: 'var(--mute)', textAlign: 'center' }}>Paper trade — no real money</div>
      </div>
    </div>
  );
}

// ─── Option chain tab ─────────────────────────────────────────────────

function OptionChainTab({ underlying }: { underlying: string }) {
  const [expiries, setExpiries] = useState<string[]>([]);
  const [expiry, setExpiry] = useState<string | null>(null);
  const [chain, setChain] = useState<OptionChainStrike[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const NEAR_ATM_WINDOW = 20;

  useEffect(() => {
    let cancelled = false;
    setError(null);
    const inst = ['NIFTY', 'BANKNIFTY', 'FINNIFTY', 'MIDCPNIFTY', 'SENSEX', 'BANKEX']
      .includes(underlying.toUpperCase()) ? 'Index Option' : 'Stock Option';
    samcoExpiries(underlying, inst)
      .then(exps => {
        if (cancelled) return;
        setExpiries(exps);
        if (exps.length > 0) setExpiry(exps[0]);
      })
      .catch(e => { if (!cancelled) setError((e as Error).message); });
    return () => { cancelled = true; };
  }, [underlying]);

  useEffect(() => {
    if (!expiry) return;
    let cancelled = false;
    setLoading(true); setError(null); setChain(null);
    samcoOptionChain(underlying, expiry)
      .then(c => { if (!cancelled) setChain(c); })
      .catch(e => { if (!cancelled) setError((e as Error).message); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [underlying, expiry]);

  // Samco flags the ATM strike directly via `atm:true`. Fall back to the
  // closest-to-mid strike if no row is flagged (cold chains sometimes
  // arrive without the flag set).
  const atmIdx = useMemo(() => {
    if (!chain || chain.length === 0) return -1;
    const flagged = chain.findIndex(s => s.atm);
    if (flagged >= 0) return flagged;
    return Math.floor(chain.length / 2);
  }, [chain]);

  if (error) return <div style={{ padding: 16, fontSize: 12, color: 'var(--down)' }}>{error}</div>;
  if (expiries.length === 0) return <div style={{ padding: 16, fontSize: 12, color: 'var(--mute)' }}>No option expiries for {underlying}.</div>;

  return (
    <div>
      {/* Expiry tabs */}
      <div style={{ display: 'flex', gap: 4, padding: '8px 16px', borderBottom: '1px solid var(--line)', overflowX: 'auto' }}>
        {expiries.slice(0, 8).map(e => (
          <button
            key={e}
            onClick={() => setExpiry(e)}
            style={{
              padding: '4px 10px', fontSize: 11, whiteSpace: 'nowrap',
              fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"',
              fontWeight: expiry === e ? 600 : 400,
              color: expiry === e ? 'var(--ink)' : 'var(--ink-3)',
              background: expiry === e ? 'var(--paper-2)' : 'transparent',
              border: '1px solid', borderColor: expiry === e ? 'var(--line)' : 'transparent',
              borderRadius: 'var(--radius-xs)', cursor: 'pointer',
            }}
          >{e}</button>
        ))}
      </div>

      {loading && <div style={{ padding: 16, fontSize: 12, color: 'var(--mute)' }}>Loading chain…</div>}
      {chain && chain.length === 0 && !loading && (
        <div style={{ padding: 16, fontSize: 12, color: 'var(--mute)' }}>Empty chain for this expiry.</div>
      )}

      {chain && chain.length > 0 && (() => {
        // Trim to ±NEAR_ATM_WINDOW strikes around ATM by default to keep
        // the table readable; user can press "Show all" to expand.
        const lo = Math.max(0, atmIdx - NEAR_ATM_WINDOW);
        const hi = Math.min(chain.length, atmIdx + NEAR_ATM_WINDOW + 1);
        const visible = showAll ? chain : chain.slice(lo, hi);
        const trimmed = !showAll && (lo > 0 || hi < chain.length);
        return (
          <>
            {trimmed && (
              <div style={{ padding: '8px 16px', fontSize: 11, color: 'var(--mute)', display: 'flex', alignItems: 'center', gap: 8 }}>
                Showing {visible.length} strikes around ATM ({chain.length} total)
                <button
                  onClick={() => setShowAll(true)}
                  style={{ background: 'none', border: '1px solid var(--line)', borderRadius: 4, padding: '2px 8px', fontSize: 10, cursor: 'pointer', color: 'var(--ink-3)' }}
                >Show all</button>
              </div>
            )}
            {showAll && chain.length > NEAR_ATM_WINDOW * 2 + 1 && (
              <div style={{ padding: '8px 16px', fontSize: 11, color: 'var(--mute)', display: 'flex', alignItems: 'center', gap: 8 }}>
                Showing all {chain.length} strikes
                <button
                  onClick={() => setShowAll(false)}
                  style={{ background: 'none', border: '1px solid var(--line)', borderRadius: 4, padding: '2px 8px', fontSize: 10, cursor: 'pointer', color: 'var(--ink-3)' }}
                >Collapse near ATM</button>
              </div>
            )}
        <table className="tbl" style={{ width: '100%', fontSize: 11 }}>
          <thead>
            <tr>
              <th style={{ textAlign: 'right' }}>CE OI</th>
              <th style={{ textAlign: 'right' }}>CE LTP</th>
              <th style={{ textAlign: 'center' }}>CE order</th>
              <th style={{ textAlign: 'center', background: 'var(--paper-2)' }}>STRIKE</th>
              <th style={{ textAlign: 'center' }}>PE order</th>
              <th style={{ textAlign: 'right' }}>PE LTP</th>
              <th style={{ textAlign: 'right' }}>PE OI</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((s) => {
              const isAtm = s.atm || s.strPrc === chain[atmIdx]?.strPrc;
              return (
                <tr key={s.strPrc} style={{ background: isAtm ? 'color-mix(in srgb, var(--accent) 8%, transparent)' : undefined }}>
                  <td className="num" style={{ color: 'var(--mute)' }}>{s.ceOi != null ? fmtNum(s.ceOi, 0) : '—'}</td>
                  <td className="num" style={{ color: 'var(--up)' }}>{s.ceLtp != null ? fmtNum(s.ceLtp) : '—'}</td>
                  <td>
                    {s.ceSym && <OrderButtons symbol={s.ceSym} lot={s.lot} optSide="CE" />}
                  </td>
                  <td className="num" style={{ background: isAtm ? 'color-mix(in srgb, var(--accent) 12%, transparent)' : 'var(--paper-2)', fontWeight: isAtm ? 600 : 500, textAlign: 'center', fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"' }}>
                    {fmtNum(s.strPrc, 0)}
                  </td>
                  <td>
                    {s.peSym && <OrderButtons symbol={s.peSym} lot={s.lot} optSide="PE" />}
                  </td>
                  <td className="num" style={{ color: 'var(--down)' }}>{s.peLtp != null ? fmtNum(s.peLtp) : '—'}</td>
                  <td className="num" style={{ color: 'var(--mute)' }}>{s.peOi != null ? fmtNum(s.peOi, 0) : '—'}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
          </>
        );
      })()}
    </div>
  );
}

function OrderButtons({ symbol, lot, optSide }: { symbol: string; lot?: number; optSide?: 'CE' | 'PE' }) {
  const [busy, setBusy] = useState<'BUY' | 'SELL' | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const defaultQty = lot && lot > 0 ? lot : 1;

  async function place(side: 'BUY' | 'SELL') {
    if (busy) return;
    // Pre-trade second opinion — a fast, edge-map-grounded nudge before a BUY.
    // Only interrupts on 'caution'; never blocks (you can always proceed).
    if (optSide && side === 'BUY') {
      try {
        const pt = await getPreTrade(symbol, optSide);
        if (pt.verdict === 'caution' && pt.note) {
          if (!window.confirm(`⚠️ Coach: ${pt.note}\n\nPlace this ${optSide} BUY anyway?`)) return;
        }
      } catch { /* never block a trade on the coach */ }
    }
    const qtyStr = window.prompt(`${side} ${symbol} — quantity? (lot size ${lot ?? '?'})`, String(defaultQty));
    if (!qtyStr) return;
    const qty = Math.max(1, Math.floor(Number(qtyStr) || 0));
    if (qty <= 0) return;
    setBusy(side); setFeedback(null);
    try {
      const r = await placeOptionOrder({
        symbol, side, qty, exchange: 'NFO', product: 'MIS', order_type: 'MARKET',
      });
      setFeedback(`✓ ${side} ${qty} · ${r.orderNumber || r.status || 'placed'}`);
    } catch (e) {
      setFeedback(`✗ ${(e as Error).message.slice(0, 80)}`);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div style={{ display: 'flex', gap: 4, justifyContent: 'center' }}>
      <button
        onClick={() => place('BUY')} disabled={busy === 'BUY'}
        style={{
          padding: '2px 8px', fontSize: 10, fontWeight: 600,
          background: 'var(--up)', color: 'var(--paper)',
          border: 'none', borderRadius: 3, cursor: busy ? 'wait' : 'pointer',
        }}
      >{busy === 'BUY' ? '…' : 'B'}</button>
      <button
        onClick={() => place('SELL')} disabled={busy === 'SELL'}
        style={{
          padding: '2px 8px', fontSize: 10, fontWeight: 600,
          background: 'var(--down)', color: 'var(--paper)',
          border: 'none', borderRadius: 3, cursor: busy ? 'wait' : 'pointer',
        }}
      >{busy === 'SELL' ? '…' : 'S'}</button>
      {feedback && (
        <span style={{ fontSize: 9, color: feedback.startsWith('✓') ? 'var(--up)' : 'var(--down)', alignSelf: 'center', marginLeft: 4 }} title={feedback}>{feedback.slice(0, 3)}</span>
      )}
    </div>
  );
}

// ─── shared bits ─────────────────────────────────────────────────────

function SectionLabel({ children }: { children: React.ReactNode }) {
  return (
    <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', marginBottom: 8, fontWeight: 500 }}>
      {children}
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div style={{ marginBottom: 8 }}>
      <div style={{ fontSize: 10, color: 'var(--ink-3)', marginBottom: 4 }}>{label}</div>
      {children}
    </div>
  );
}

function KV({ k, v, color }: { k: string; v: string; color?: string }) {
  return (
    <tr>
      <td style={{ fontSize: 11, color: 'var(--mute)', padding: '4px 8px' }}>{k}</td>
      <td style={{ fontSize: 12, fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"', textAlign: 'right', color, padding: '4px 8px' }}>{v}</td>
    </tr>
  );
}

const inputStyle: React.CSSProperties = {
  width: '100%', height: 32, padding: '0 10px',
  border: '1px solid var(--line)', borderRadius: 'var(--radius-sm)',
  background: 'var(--paper-2)', color: 'var(--ink)',
  fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"',
  fontSize: 13, outline: 'none', boxSizing: 'border-box',
};
