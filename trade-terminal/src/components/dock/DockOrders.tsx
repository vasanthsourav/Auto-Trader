import { useEffect, useState } from 'react';
import { itbFetch } from '../../lib/itbApi';
import { fmtNum } from '../primitives/format';

type OrdSts = 'ALL' | 'Pending' | 'Executed' | 'Rejected';

interface OrderRow {
  ordNum: string;
  sym: string;
  sn: string;
  tranTyp: string;
  qty: string;
  prc: string;
  avgP: string;
  ordTyp: string;
  prdTyp: string;
  ordSts: string;
  ordT: string;
  rjctRsn?: string;
}

function SubTabs({ tab, setTab, counts }: { tab: OrdSts; setTab: (t: OrdSts) => void; counts: Partial<Record<OrdSts, number>> }) {
  const tabs: { id: OrdSts; label: string }[] = [
    { id: 'ALL', label: 'All Orders' },
    { id: 'Executed', label: 'Executed' },
    { id: 'Pending', label: 'Pending' },
    { id: 'Rejected', label: 'Rejected' },
  ];
  return (
    <div style={{ display: 'flex', gap: 4, padding: '8px 12px 0', borderBottom: '1px solid var(--line)' }}>
      {tabs.map(t => (
        <button
          key={t.id}
          onClick={() => setTab(t.id)}
          style={{
            padding: '6px 12px', fontSize: 12, fontWeight: tab === t.id ? 600 : 500,
            color: tab === t.id ? 'var(--ink)' : 'var(--ink-3)',
            borderBottom: tab === t.id ? '2px solid var(--ink)' : '2px solid transparent',
            marginBottom: -1,
            display: 'inline-flex', alignItems: 'center', gap: 6,
          }}
        >
          <span>{t.label}</span>
          {counts[t.id] != null && (
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 10, background: tab === t.id ? 'var(--ink)' : 'var(--paper-3)', color: tab === t.id ? 'var(--paper)' : 'var(--ink-3)', padding: '1px 5px', borderRadius: 4 }}>{counts[t.id]}</span>
          )}
        </button>
      ))}
    </div>
  );
}

function StatusPill({ sts }: { sts: string }) {
  const s = sts.toLowerCase();
  const klass = s.includes('exec') || s.includes('compl') || s === 'filled'
    ? 'live'
    : s.includes('pend') || s.includes('open') || s.includes('trigger')
    ? 'paper'
    : 'paused';
  return <span className={`strat-tag ${klass}`}>{sts}</span>;
}

export default function DockOrders() {
  const [tab, setTab] = useState<OrdSts>('ALL');
  const [rowsByTab, setRowsByTab] = useState<Partial<Record<OrdSts, OrderRow[]>>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string>('');

  useEffect(() => {
    let cancelled = false;
    setLoading(true); setError('');
    itbFetch<{ success: boolean; error?: string; orders: any[] }>('/api/samco3/orders')
      .then(d => {
        if (cancelled) return;
        if (!d?.success) { setError(d?.error || 'Failed to load orders'); return; }
        const want = (o: any) => {
          const st = String(o.ordSts || '').toLowerCase();
          if (tab === 'ALL') return true;
          if (tab === 'Executed') return st.includes('complete') || st.includes('exec') || st.includes('fill');
          if (tab === 'Pending') return st.includes('pend') || st.includes('open') || st.includes('trigger');
          return st.includes('reject') || st.includes('cancel');
        };
        const mapped: OrderRow[] = (d.orders || []).filter(Boolean).filter(want).map((o: any) => ({
          ordNum: String(o.ordNum || ''),
          sym: String(o.symOrdId || o.tsym || ''),
          sn: String(o.tsym || o.symOrdId || ''),
          tranTyp: String(o.tranTyp || ''),
          qty: String(o.tQty || '0'),
          prc: String(o.prc || '0'),
          avgP: String(o.flPrc || '0'),
          ordTyp: String(o.ordTyp || ''),
          prdTyp: String(o.prdTyp || ''),
          ordSts: String(o.ordSts || ''),
          ordT: String(o.ordT || ''),
          rjctRsn: String(o.rjctRsn || ''),
        }));
        setRowsByTab(prev => ({ ...prev, [tab]: mapped }));
      })
      .catch(err => !cancelled && setError(err?.message || 'Network error'))
      .finally(() => !cancelled && setLoading(false));
    return () => { cancelled = true; };
  }, [tab]);

  const rows = rowsByTab[tab] || [];
  const counts: Partial<Record<OrdSts, number>> = Object.fromEntries(
    Object.entries(rowsByTab).map(([k, v]) => [k, (v as OrderRow[]).length])
  );

  return (
    <div>
      <SubTabs tab={tab} setTab={setTab} counts={counts} />
      {loading && <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>Loading…</div>}
      {!loading && error && <div style={{ padding: 20, color: 'var(--down)', fontSize: 12 }}>{error}</div>}
      {!loading && !error && rows.length === 0 && (
        <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>No {tab === 'ALL' ? '' : tab.toLowerCase() + ' '}orders.</div>
      )}
      {!loading && !error && rows.length > 0 && (
        <table className="tbl">
          <thead><tr>
            <th>Time</th>
            <th>Order #</th>
            <th>Symbol</th>
            <th>Side</th>
            <th style={{ textAlign: 'right' }}>Qty</th>
            <th style={{ textAlign: 'right' }}>Price</th>
            <th style={{ textAlign: 'right' }}>Avg</th>
            <th>Type</th>
            <th>Product</th>
            <th>Status</th>
          </tr></thead>
          <tbody>
            {rows.map(o => (
              <tr key={o.ordNum} title={o.rjctRsn || ''}>
                <td style={{ color: 'var(--mute)', fontFamily: 'var(--font-mono)', fontSize: 11 }}>{o.ordT}</td>
                <td style={{ fontFamily: 'var(--font-mono)', fontSize: 11 }}>{o.ordNum}</td>
                <td><b>{o.sym}</b> <span style={{ color: 'var(--mute)', fontSize: 11, marginLeft: 6 }}>{o.sn}</span></td>
                <td style={{ color: o.tranTyp === 'BUY' ? 'var(--up)' : 'var(--down)', fontWeight: 600 }}>{o.tranTyp}</td>
                <td className="num">{o.qty}</td>
                <td className="num">{fmtNum(parseFloat(o.prc) || 0)}</td>
                <td className="num">{parseFloat(o.avgP) > 0 ? fmtNum(parseFloat(o.avgP)) : '—'}</td>
                <td style={{ fontSize: 11, color: 'var(--mute)' }}>{o.ordTyp}</td>
                <td style={{ fontSize: 11, color: 'var(--mute)' }}>{o.prdTyp}</td>
                <td><StatusPill sts={o.ordSts} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
