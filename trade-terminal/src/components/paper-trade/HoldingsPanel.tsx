// Paper-trade EQUITY holdings — separate from the Samco-broker Folio dock.
// Lists /api/holdings; clicking a row drops a movements log from
// /api/holdings/{id}/movements.

import { Fragment, useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import { fmtCcy, fmtNum, fmtPct } from '../primitives/format';

interface Holding {
  id: number;
  symbol: string;
  exchange: string;
  qty: number;
  avg_price: number;
  ltp?: number;
  curr_value?: number;
  invested?: number;
  pnl?: number;
  pnl_pct?: number;
  product: string;
  status: string;
  t1_qty?: number;
}

interface Movement {
  id: number;
  ts: string;
  kind: string;          // BUY | SELL | SETTLE | CORP
  qty: number;
  price?: number;
  notes?: string;
}

export default function HoldingsPanel({ liveMode = false }: { liveMode?: boolean }) {
  const [rows, setRows] = useState<Holding[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [openId, setOpenId] = useState<number | null>(null);

  // Poll while the tab is visible so LTPs + P&L tick live. PAPER hits
  // /api/holdings (2s); LIVE hits the real Samco account via
  // /api/live-sleeve/holdings — polled slower (10s) so we don't hammer the
  // broker, and the {avgPrice,curVal,…} shape is normalised to the row shape
  // (2026-07-24: live equity holdings were invisible — the tab showed paper).
  useEffect(() => {
    let cancelled = false;
    const load = () => {
      if (liveMode) {
        return itb.get<{ success?: boolean; reason?: string; holdings?: any[] }>('/api/live-sleeve/holdings')
          .then(r => {
            if (cancelled) return;
            if (r.success === false) { setError(r.reason || 'live holdings unavailable'); return; }
            setError(null);
            setRows((r.holdings ?? []).map((h, i) => ({
              id: i, symbol: h.symbol, exchange: 'NSE', qty: h.qty,
              avg_price: h.avgPrice, ltp: h.ltp, curr_value: h.curVal,
              invested: h.invVal, pnl: h.pnl,
              pnl_pct: h.invVal ? (h.pnl / h.invVal) * 100 : 0,
              product: 'CNC', status: 'HOLDING',
            } as Holding)));
          })
          .catch((e: Error) => { if (!cancelled) setError(e.message); });
      }
      return itb.get<{ holdings: Holding[] }>('/api/holdings')
        .then(r => { if (!cancelled) setRows(r.holdings ?? []); })
        .catch((e: Error) => { if (!cancelled) setError(e.message); });
    };
    load();
    let id: ReturnType<typeof setInterval> | null = null;
    const start = () => {
      if (id != null) return;
      // 1s in LIVE (real holdings move with the market); paper holdings are
      // static between fills so they keep the cheaper 2s beat. Guarded either
      // way so a slow broker read cannot pile up.
      let busy = false;
      id = setInterval(() => {
        if (document.hidden || busy) return;
        busy = true;
        Promise.resolve(load()).finally(() => { busy = false; });
      }, liveMode ? 1000 : 2000);
    };
    const stop = () => { if (id != null) { clearInterval(id); id = null; } };
    const onVis = () => { document.hidden ? stop() : start(); };
    start();
    document.addEventListener('visibilitychange', onVis);
    return () => {
      cancelled = true;
      stop();
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [liveMode]);

  if (error) return <div style={{ padding: 16, fontSize: 12, color: 'var(--down)' }}>{error}</div>;
  if (!rows) return <div style={{ padding: 16, fontSize: 12, color: 'var(--mute)' }}>Loading…</div>;
  if (rows.length === 0) return <div style={{ padding: 16, fontSize: 12, color: 'var(--mute)' }}>{liveMode ? 'No equity holdings in your live account.' : 'No paper-trade equity holdings.'}</div>;

  return (
    <table className="tbl">
      <thead>
        <tr>
          <th>Symbol</th>
          <th>Product</th>
          <th style={{ textAlign: 'right' }}>Qty</th>
          <th style={{ textAlign: 'right' }}>Avg</th>
          <th style={{ textAlign: 'right' }}>LTP</th>
          <th style={{ textAlign: 'right' }}>P&amp;L</th>
          <th style={{ textAlign: 'right' }}>%</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((h, i) => {
          const win = (h.pnl ?? 0) >= 0;
          return (
            <Fragment key={`${h.id}-${i}`}>
              <tr onClick={liveMode ? undefined : () => setOpenId(openId === h.id ? null : h.id)} style={{ cursor: liveMode ? 'default' : 'pointer' }}>
                <td style={{ fontWeight: 500 }}>{h.symbol}</td>
                <td style={{ fontSize: 11, color: 'var(--ink-2)' }}>{h.product}{h.t1_qty ? ` · T1:${h.t1_qty}` : ''}</td>
                <td className="num">{h.qty}</td>
                <td className="num">{fmtNum(h.avg_price)}</td>
                <td className="num">{h.ltp ? fmtNum(h.ltp) : '—'}</td>
                <td className="num" style={{ color: win ? 'var(--up)' : 'var(--down)' }}>
                  {h.pnl == null ? '—' : (win ? '+' : '') + fmtCcy(h.pnl)}
                </td>
                <td className="num" style={{ color: win ? 'var(--up)' : 'var(--down)' }}>
                  {h.pnl_pct == null ? '—' : fmtPct(h.pnl_pct)}
                </td>
              </tr>
              {openId === h.id && (
                <tr>
                  <td colSpan={7} style={{ padding: 0, background: 'var(--paper-2)' }}>
                    <MovementsLog holdingId={h.id} />
                  </td>
                </tr>
              )}
            </Fragment>
          );
        })}
      </tbody>
    </table>
  );
}

function MovementsLog({ holdingId }: { holdingId: number }) {
  const [moves, setMoves] = useState<Movement[] | null>(null);
  useEffect(() => {
    let cancelled = false;
    itb.get<{ movements: Movement[] }>(`/api/holdings/${holdingId}/movements`)
      .then(r => { if (!cancelled) setMoves(r.movements ?? []); })
      .catch(() => { if (!cancelled) setMoves([]); });
    return () => { cancelled = true; };
  }, [holdingId]);

  if (!moves) return <div style={{ padding: 12, fontSize: 11, color: 'var(--mute)' }}>Loading movements…</div>;
  if (moves.length === 0) return <div style={{ padding: 12, fontSize: 11, color: 'var(--mute)' }}>No movements recorded.</div>;

  return (
    <div style={{ padding: 12, display: 'flex', flexDirection: 'column', gap: 4 }}>
      <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', fontWeight: 500, marginBottom: 4 }}>Movements</div>
      {moves.map(m => (
        <div key={m.id} style={{
          display: 'grid', gridTemplateColumns: '120px 80px 60px 80px 1fr',
          padding: '3px 0', fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"',
          fontSize: 11, color: 'var(--ink-2)', borderBottom: '1px solid var(--line)',
        }}>
          <span>{m.ts?.slice(0, 16).replace('T', ' ')}</span>
          <span style={{ color: m.kind === 'BUY' ? 'var(--up)' : m.kind === 'SELL' ? 'var(--down)' : 'var(--ink-2)' }}>{m.kind}</span>
          <span>{m.qty}</span>
          <span>{m.price != null ? fmtNum(m.price) : ''}</span>
          <span style={{ color: 'var(--mute)' }}>{m.notes || ''}</span>
        </div>
      ))}
    </div>
  );
}
