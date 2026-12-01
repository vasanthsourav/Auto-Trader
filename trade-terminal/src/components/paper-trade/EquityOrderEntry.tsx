// Manual equity order entry, replacing the static Quick-trade card. Talks
// to /api/equity/order. Includes the BRD-4.5.1 10-step RMS preview via
// /api/rms/check so the user can see exactly which gate would block (or
// pass) the order before submitting.

import { useState } from 'react';
import { itb } from '../../lib/itbApi';
import { fmtNum } from '../primitives/format';

type Side = 'BUY' | 'SELL';
type Product = 'CNC' | 'MIS';
type OrderType = 'MARKET' | 'LIMIT';

interface RmsStep { step: number; name: string; status: 'pass' | 'fail' | 'skipped'; reason?: string }
interface RmsResult { ok: boolean; failed_step?: number; failed_code?: string; failed_reason?: string; steps: RmsStep[] }
interface PlaceResult { orderNumber?: string; status?: string }

export default function EquityOrderEntry() {
  const [side, setSide] = useState<Side>('BUY');
  const [symbol, setSymbol] = useState('RELIANCE');
  const [qty, setQty] = useState('10');
  const [product, setProduct] = useState<Product>('CNC');
  const [orderType, setOrderType] = useState<OrderType>('MARKET');
  const [price, setPrice] = useState('');
  const [busy, setBusy] = useState(false);
  const [rms, setRms] = useState<RmsResult | null>(null);
  const [result, setResult] = useState<PlaceResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  function buildBody() {
    const body: Record<string, unknown> = {
      symbol: symbol.trim().toUpperCase(),
      side,
      qty: Number(qty),
      product,
      order_type: orderType,
      exchange: 'NSE',
    };
    if (orderType === 'LIMIT') body.price = Number(price);
    return body;
  }

  async function checkRms() {
    if (busy || !symbol.trim() || !Number(qty)) return;
    setBusy(true); setError(null); setResult(null);
    try {
      const r = await itb.post<RmsResult & { success: boolean }>('/api/rms/check', buildBody());
      setRms(r);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function place() {
    if (busy || !symbol.trim() || !Number(qty)) return;
    setBusy(true); setError(null);
    try {
      const r = await itb.post<PlaceResult & { success: boolean }>('/api/equity/order', buildBody());
      setResult(r);
      setRms(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 10 }}>
      {/* BUY/SELL toggle */}
      <div className="pt-toggle" style={{ width: '100%' }}>
        <button className={side === 'BUY' ? 'on' : ''} onClick={() => setSide('BUY')} style={{ flex: 1, textAlign: 'center' }}>Buy</button>
        <button className={side === 'SELL' ? 'on' : ''} onClick={() => setSide('SELL')} style={{ flex: 1, textAlign: 'center' }}>Sell</button>
      </div>

      <LabeledInput label="Symbol" value={symbol} onChange={setSymbol} />
      <LabeledInput label="Quantity" value={qty} onChange={setQty} mono />

      {/* Product + order type */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
        <div>
          <Caption>Product</Caption>
          <div className="pt-toggle" style={{ width: '100%' }}>
            {(['CNC', 'MIS'] as Product[]).map(p => (
              <button key={p} className={product === p ? 'on' : ''} onClick={() => setProduct(p)} style={{ flex: 1, textAlign: 'center' }}>{p}</button>
            ))}
          </div>
        </div>
        <div>
          <Caption>Order</Caption>
          <div className="pt-toggle" style={{ width: '100%' }}>
            {(['MARKET', 'LIMIT'] as OrderType[]).map(t => (
              <button key={t} className={orderType === t ? 'on' : ''} onClick={() => setOrderType(t)} style={{ flex: 1, textAlign: 'center' }}>{t}</button>
            ))}
          </div>
        </div>
      </div>

      {orderType === 'LIMIT' && (
        <LabeledInput label="Limit price (₹)" value={price} onChange={setPrice} mono />
      )}

      <div style={{ display: 'flex', gap: 8 }}>
        <button className="btn-secondary" onClick={checkRms} disabled={busy} style={{ flex: 1, fontSize: 12, padding: '6px 12px' }}>
          {busy && !result ? 'Checking…' : 'Check RMS'}
        </button>
        <button
          className="btn-primary"
          onClick={place}
          disabled={busy}
          style={{
            flex: 1, fontSize: 12, padding: '6px 12px', justifyContent: 'center',
            background: side === 'BUY' ? 'var(--up)' : 'var(--down)',
          }}
        >
          {busy && !rms ? 'Placing…' : `${side} ${symbol}`}
        </button>
      </div>

      {error && <div style={{ fontSize: 11, color: 'var(--down)' }}>{error}</div>}

      {result && (
        <div style={{ padding: 10, background: 'var(--accent-tint)', border: '1px solid var(--accent)', borderRadius: 'var(--radius-xs)', fontSize: 11, fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"' }}>
          Order placed: <strong>{result.orderNumber}</strong> · {result.status}
        </div>
      )}

      {rms && (
        <div style={{
          padding: 10,
          background: rms.ok ? 'color-mix(in srgb, var(--up) 8%, var(--paper))' : 'color-mix(in srgb, var(--down) 8%, var(--paper))',
          border: `1px solid ${rms.ok ? 'var(--up)' : 'var(--down)'}`,
          borderRadius: 'var(--radius-xs)',
          fontSize: 11,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 6, fontWeight: 500, color: rms.ok ? 'var(--up)' : 'var(--down)' }}>
            {rms.ok ? '✓ RMS pass' : `✗ Blocked at step ${rms.failed_step} (${rms.failed_code})`}
          </div>
          {!rms.ok && rms.failed_reason && (
            <div style={{ marginBottom: 6, color: 'var(--ink-2)' }}>{rms.failed_reason}</div>
          )}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 2, fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"', color: 'var(--ink-3)' }}>
            {rms.steps.map(s => (
              <div key={s.step} style={{ color: s.status === 'pass' ? 'var(--up)' : s.status === 'fail' ? 'var(--down)' : 'var(--mute)' }}>
                {s.step}. {s.name} — {s.status}
              </div>
            ))}
          </div>
        </div>
      )}

      <div style={{ fontSize: 11, color: 'var(--mute)', textAlign: 'center' }}>
        Paper trade — no real money · est. cost {qty && symbol ? `₹${fmtNum(Number(qty) * (Number(price) || 0))}` : '—'}
      </div>
    </div>
  );
}

function LabeledInput({ label, value, onChange, mono }: { label: string; value: string; onChange: (s: string) => void; mono?: boolean }) {
  return (
    <div>
      <Caption>{label}</Caption>
      <input
        value={value}
        onChange={e => onChange(e.target.value)}
        style={{
          width: '100%', height: 34, padding: '0 10px',
          border: '1px solid var(--line)', borderRadius: 'var(--radius-sm)',
          background: 'var(--paper-2)', color: 'var(--ink)',
          fontFamily: mono ? 'var(--font-mono)' : 'var(--font-sans)',
          fontFeatureSettings: mono ? '"tnum"' : 'normal',
          fontSize: 13, outline: 'none', boxSizing: 'border-box',
        }}
      />
    </div>
  );
}

function Caption({ children }: { children: React.ReactNode }) {
  return <div style={{ fontSize: 11, color: 'var(--ink-3)', marginBottom: 4 }}>{children}</div>;
}
