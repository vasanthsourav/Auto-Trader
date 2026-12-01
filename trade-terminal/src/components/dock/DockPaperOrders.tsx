// Paper-trade variant of DockOrders. Reads /itb/api/trades/orders
// (the same endpoint the dashboard's Recent Executions table uses) so
// the dock and the dashboard always agree on which paper orders fired.

import { useCallback, useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import { fmtNum } from '../primitives/format';

type OrdSts = 'ALL' | 'FILLED' | 'REJECTED';

interface PaperOrder {
  id: number;
  orderNumber: string;
  strategy_id: number | null;
  symbol: string;
  exchange: string;
  side: 'BUY' | 'SELL';
  qty: number;
  requestedPrice?: number;
  fillPrice?: number;
  status: string;            // PAPER_FILLED / PAPER_REJECTED / …
  time: string;
}

export default function DockPaperOrders() {
  const [tab, setTab] = useState<OrdSts>('ALL');
  const [rows, setRows] = useState<PaperOrder[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const r = await itb.get<{ orders: PaperOrder[] }>('/api/trades/orders?limit=200');
      setRows(r.orders ?? []);
    } catch (e) {
      setError((e as Error).message);
      setRows([]);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  if (error) return <Banner>{error}</Banner>;
  if (rows === null) return <Banner muted>Loading…</Banner>;

  const filtered = rows.filter(o => {
    if (tab === 'ALL') return true;
    if (tab === 'FILLED') return /fill/i.test(o.status);
    if (tab === 'REJECTED') return /reject/i.test(o.status);
    return true;
  });

  const counts: Record<OrdSts, number> = {
    ALL: rows.length,
    FILLED: rows.filter(o => /fill/i.test(o.status)).length,
    REJECTED: rows.filter(o => /reject/i.test(o.status)).length,
  };

  return (
    <div>
      <SubTabs tab={tab} setTab={setTab} counts={counts} />
      {filtered.length === 0 ? (
        <Banner muted>No paper orders yet.</Banner>
      ) : (
        <table className="tbl port-tbl">
          <thead>
            <tr>
              <th>Time</th>
              <th>Symbol</th>
              <th>Side</th>
              <th style={{ textAlign: 'right' }}>Qty</th>
              <th style={{ textAlign: 'right' }}>Fill</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map(o => {
              const t = o.time?.slice(0, 16).replace('T', ' ') ?? '';
              const sts = o.status || '—';
              const pill = /fill/i.test(sts) ? 'live' : /reject/i.test(sts) ? 'paused' : 'paper';
              return (
                <tr key={o.id}>
                  <td style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--mute)' }}>{t}</td>
                  <td>
                    <b style={{ fontSize: 12 }}>{o.symbol}</b>
                    <div style={{ fontSize: 10, color: 'var(--mute)' }}>{o.orderNumber}</div>
                  </td>
                  <td style={{ color: o.side === 'BUY' ? 'var(--up)' : 'var(--down)', fontSize: 12, fontWeight: 500 }}>{o.side}</td>
                  <td className="num">{o.qty}</td>
                  <td className="num">{o.fillPrice != null ? `₹${fmtNum(o.fillPrice)}` : '—'}</td>
                  <td><span className={`strat-tag ${pill}`}>{sts}</span></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}

function SubTabs({ tab, setTab, counts }: {
  tab: OrdSts; setTab: (t: OrdSts) => void; counts: Record<OrdSts, number>;
}) {
  const tabs: { id: OrdSts; label: string }[] = [
    { id: 'ALL', label: 'All' },
    { id: 'FILLED', label: 'Filled' },
    { id: 'REJECTED', label: 'Rejected' },
  ];
  return (
    <div style={{ display: 'flex', gap: 4, padding: '8px 12px 0', borderBottom: '1px solid var(--line)' }}>
      {tabs.map(t => (
        <button
          key={t.id}
          onClick={() => setTab(t.id)}
          style={{
            padding: '6px 12px', fontSize: 12,
            fontWeight: tab === t.id ? 600 : 500,
            color: tab === t.id ? 'var(--ink)' : 'var(--ink-3)',
            borderBottom: tab === t.id ? '2px solid var(--ink)' : '2px solid transparent',
            marginBottom: -1, background: 'none', cursor: 'pointer',
            display: 'inline-flex', alignItems: 'center', gap: 6,
          }}
        >
          <span>{t.label}</span>
          <span style={{ fontFamily: 'var(--font-mono)', fontSize: 10, background: tab === t.id ? 'var(--ink)' : 'var(--paper-3)', color: tab === t.id ? 'var(--paper)' : 'var(--ink-3)', padding: '1px 5px', borderRadius: 4 }}>{counts[t.id]}</span>
        </button>
      ))}
    </div>
  );
}

function Banner({ children, muted }: { children: React.ReactNode; muted?: boolean }) {
  return <div style={{ padding: 16, fontSize: 12, color: muted ? 'var(--mute)' : 'var(--down)' }}>{children}</div>;
}
