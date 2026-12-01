// Public, honest, shareable track-record card. Reachable at #/card/<token>
// WITHOUT a session — the whole point is that anyone (even without an
// account) can see a real practice record and start their own. Honest by
// design: shows win rate AND drawdown, labelled PAPER, no cherry-picking.

import { useEffect, useState } from 'react';
import { getShareCard, type ShareCardData } from '../../lib/itbApi';

const EMERALD = '#10b981';

function Stat({ label, value, sub, accent }: { label: string; value: string; sub?: string; accent?: string }) {
  return (
    <div style={{
      flex: '1 1 130px', minWidth: 130, padding: '16px 18px',
      background: 'rgba(255,255,255,0.04)', border: '1px solid rgba(255,255,255,0.08)',
      borderRadius: 14,
    }}>
      <div style={{ fontSize: 11, letterSpacing: '0.07em', textTransform: 'uppercase', color: 'rgba(255,255,255,0.5)' }}>{label}</div>
      <div style={{ fontSize: 26, fontWeight: 800, marginTop: 4, color: accent || '#fff', lineHeight: 1.1 }}>{value}</div>
      {sub && <div style={{ fontSize: 11, color: 'rgba(255,255,255,0.45)', marginTop: 3 }}>{sub}</div>}
    </div>
  );
}

export default function ShareCard({ token, onClose }: { token: string; onClose: () => void }) {
  const [card, setCard] = useState<ShareCardData | null>(null);
  const [state, setState] = useState<'loading' | 'ok' | 'notfound'>('loading');

  useEffect(() => {
    let cancelled = false;
    getShareCard(token).then(c => {
      if (cancelled) return;
      if (c) { setCard(c); setState('ok'); } else { setState('notfound'); }
    });
    return () => { cancelled = true; };
  }, [token]);

  return (
    <div style={{
      position: 'absolute', inset: 0, overflowY: 'auto', zIndex: 60,
      background: 'radial-gradient(1200px 600px at 50% -10%, #0b2a24 0%, #060b16 55%, #04070f 100%)',
      color: '#fff', display: 'flex', flexDirection: 'column', alignItems: 'center',
      fontFamily: 'inherit', padding: '32px 16px 48px',
    }}>
      <div style={{ width: '100%', maxWidth: 520, display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 26 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 9, fontWeight: 800, fontSize: 17 }}>
          <span style={{ display: 'inline-grid', placeItems: 'center', width: 28, height: 28, borderRadius: 8, background: EMERALD, color: '#04070f', fontWeight: 900 }}>G</span>
          Green Book
        </div>
        <button onClick={onClose} style={{ background: 'rgba(255,255,255,0.08)', color: '#fff', border: '1px solid rgba(255,255,255,0.14)', borderRadius: 9, padding: '7px 14px', fontWeight: 600, cursor: 'pointer' }}>← Back</button>
      </div>

      {state === 'loading' && <div style={{ color: 'rgba(255,255,255,0.6)', marginTop: 60 }}>Loading card…</div>}
      {state === 'notfound' && (
        <div style={{ marginTop: 50, textAlign: 'center', maxWidth: 420 }}>
          <div style={{ fontSize: 44 }}>🔍</div>
          <h2 style={{ margin: '10px 0 6px' }}>This card isn’t available</h2>
          <p style={{ color: 'rgba(255,255,255,0.6)' }}>The share link may be invalid or expired.</p>
          <a href="#" onClick={onClose} style={{ color: EMERALD, fontWeight: 700, textDecoration: 'none' }}>Start your own practice record →</a>
        </div>
      )}

      {state === 'ok' && card && (
        <div style={{
          width: '100%', maxWidth: 520, padding: 28, borderRadius: 22,
          background: 'linear-gradient(160deg, rgba(16,185,129,0.10), rgba(255,255,255,0.02))',
          border: '1px solid rgba(255,255,255,0.10)', boxShadow: '0 30px 80px rgba(0,0,0,0.45)',
        }}>
          <div style={{ display: 'inline-flex', alignItems: 'center', gap: 7, padding: '5px 11px', borderRadius: 999, background: 'rgba(16,185,129,0.14)', border: '1px solid rgba(16,185,129,0.35)', fontSize: 11.5, fontWeight: 700, color: EMERALD, letterSpacing: '0.04em' }}>
            ● PAPER — PRACTICE RECORD
          </div>

          <div style={{ marginTop: 18, fontSize: 13, color: 'rgba(255,255,255,0.55)' }}>Win rate</div>
          <div style={{ fontSize: 58, fontWeight: 900, lineHeight: 1, color: '#fff' }}>
            {card.winRatePct.toFixed(1)}<span style={{ fontSize: 26, color: 'rgba(255,255,255,0.5)' }}>%</span>
          </div>
          <div style={{ fontSize: 13, color: 'rgba(255,255,255,0.5)', marginTop: 4 }}>
            over {card.trades} closed trades · {card.tradingDays} trading days
          </div>

          <div style={{ display: 'flex', gap: 10, marginTop: 22, flexWrap: 'wrap' }}>
            <Stat label="Net return" value={`${card.returnPct >= 0 ? '+' : ''}${card.returnPct.toFixed(1)}%`} accent={card.returnPct >= 0 ? EMERALD : '#f87171'} />
            <Stat label="Max drawdown" value={`-${card.maxDrawdownPct.toFixed(1)}%`} sub="worst dip — shown honestly" accent="#fbbf24" />
            <Stat label="Green / red days" value={`${card.greenDays} / ${card.redDays}`} />
          </div>

          <div style={{ marginTop: 20, padding: '12px 14px', background: 'rgba(255,255,255,0.03)', border: '1px solid rgba(255,255,255,0.07)', borderRadius: 12, fontSize: 12.5, color: 'rgba(255,255,255,0.6)' }}>
            ✓ Honest record — wins <b>and</b> losses, no cherry-picking. Simulated with live
            market prices; no real money, no real orders.
          </div>

          <a href="#" onClick={onClose} style={{
            display: 'block', marginTop: 22, textAlign: 'center', padding: '14px 18px',
            background: EMERALD, color: '#04070f', fontWeight: 800, borderRadius: 12,
            textDecoration: 'none', fontSize: 15,
          }}>
            Start your own — free, no trading account needed →
          </a>
          <div style={{ textAlign: 'center', marginTop: 10, fontSize: 11.5, color: 'rgba(255,255,255,0.4)' }}>
            Learn to trade with AI — no broker, no demat, no real-money risk.
          </div>
        </div>
      )}
    </div>
  );
}
