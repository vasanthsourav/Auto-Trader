import { useEffect, useState } from 'react';
import { itbFetch } from '../../lib/itbApi';
import { fmtNum, fmtPct } from '../primitives/format';

type SubTab = 'holdings' | 'positions';

interface HoldingRow {
  sym: string; sn: string; qty: number; avg: number; ltp: number;
  pnl: number; pct: number; prdTyp: string; curVal: number;
}
interface PositionRow {
  sym: string; sn: string; netQty: number; netAvg: number; ltp: number;
  dysPnL: number; totPnL: number; prdTyp: string; posTyp: string; chgp: number;
}

const n = (s: string | number | null | undefined): number => (s == null ? 0 : parseFloat(String(s)) || 0);

type PortfolioResp = { success: boolean; error?: string; holdings?: any; positions?: any };
const loadPortfolio = () => itbFetch<PortfolioResp>('/api/samco3/portfolio');

function SubTabs({ tab, setTab }: { tab: SubTab; setTab: (t: SubTab) => void }) {
  const tabs: { id: SubTab; label: string }[] = [
    { id: 'holdings', label: 'Holdings' },
    { id: 'positions', label: 'Positions' },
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
          }}
        >{t.label}</button>
      ))}
    </div>
  );
}

function StateBanner({ loading, error, empty }: { loading?: boolean; error?: string; empty?: boolean }) {
  if (loading) return <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>Loading…</div>;
  if (error) return <div style={{ padding: 20, color: 'var(--down)', fontSize: 12 }}>{error}</div>;
  if (empty) return <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>No records.</div>;
  return null;
}

function Holdings() {
  const [rows, setRows] = useState<HoldingRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string>('');

  useEffect(() => {
    let cancelled = false;
    loadPortfolio()
      .then(d => {
        if (cancelled) return;
        const list = d?.holdings?.holdings;
        if (!d?.success || !Array.isArray(list)) {
          setError(d?.error || d?.holdings?.error || 'Failed to load holdings');
          return;
        }
        setRows(list.filter(Boolean).map((h: any) => {
          const qty = n(h.qty), avg = n(h.avgPrice), ltp = n(h.ltp);
          return {
            sym: String(h.symbol || ''), sn: String(h.isin || ''), qty, avg, ltp,
            pnl: n(h.pnl), pct: avg ? ((ltp - avg) / avg) * 100 : 0,
            prdTyp: 'CNC', curVal: n(h.curVal),
          };
        }));
      })
      .catch(err => !cancelled && setError(err?.message || 'Network error'))
      .finally(() => !cancelled && setLoading(false));
    return () => { cancelled = true; };
  }, []);

  if (loading || error || !rows.length) return <StateBanner loading={loading} error={error} empty={!rows.length} />;

  return (
    <table className="tbl port-tbl">
      <thead><tr>
        <th>Symbol</th>
        <th>Product</th>
        <th style={{ textAlign: 'right' }}>Qty</th>
        <th style={{ textAlign: 'right' }}>Avg</th>
        <th style={{ textAlign: 'right' }}>LTP</th>
        <th style={{ textAlign: 'right' }}>P&L</th>
        <th style={{ textAlign: 'right' }}>Δ %</th>
        <th style={{ textAlign: 'right' }}>Value</th>
      </tr></thead>
      <tbody>
        {rows.map(r => (
          <tr key={r.sym + r.prdTyp}>
            <td><b>{r.sym}</b> <span style={{ color: 'var(--mute)', fontSize: 11, marginLeft: 6 }}>{r.sn}</span></td>
            <td style={{ fontSize: 11, color: 'var(--mute)' }}>{r.prdTyp}</td>
            <td className="num">{r.qty}</td>
            <td className="num">₹{fmtNum(r.avg)}</td>
            <td className="num">₹{fmtNum(r.ltp)}</td>
            <td className={`num chg ${r.pnl >= 0 ? 'up' : 'down'}`}>{r.pnl >= 0 ? '+' : ''}₹{fmtNum(Math.abs(r.pnl))}</td>
            <td className={`num chg ${r.pct >= 0 ? 'up' : 'down'}`}>{fmtPct(r.pct)}</td>
            <td className="num">₹{fmtNum(r.curVal || r.ltp * r.qty)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Positions() {
  const [rows, setRows] = useState<PositionRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string>('');

  useEffect(() => {
    let cancelled = false;
    loadPortfolio()
      .then(d => {
        if (cancelled) return;
        const list = d?.positions?.positions;
        if (!d?.success || !Array.isArray(list)) {
          setError(d?.error || d?.positions?.error || 'Failed to load positions');
          return;
        }
        setRows(list.filter(Boolean).map((p: any) => ({
          sym: String(p.display || p.sym || ''), sn: String(p.exchange || ''),
          netQty: n(p.qty), netAvg: n(p.avgPrice), ltp: n(p.ltp),
          dysPnL: n(p.dayPnl), totPnL: n(p.pnl), prdTyp: String(p.product || ''),
          posTyp: String(p.side || ''), chgp: 0,
        })));
      })
      .catch(err => !cancelled && setError(err?.message || 'Network error'))
      .finally(() => !cancelled && setLoading(false));
    return () => { cancelled = true; };
  }, []);

  if (loading || error || !rows.length) return <StateBanner loading={loading} error={error} empty={!rows.length} />;

  return (
    <table className="tbl port-tbl">
      <thead><tr>
        <th>Symbol</th>
        <th>Product</th>
        <th style={{ textAlign: 'right' }}>Net Qty</th>
        <th style={{ textAlign: 'right' }}>Avg</th>
        <th style={{ textAlign: 'right' }}>LTP</th>
        <th style={{ textAlign: 'right' }}>Day P&L</th>
        <th style={{ textAlign: 'right' }}>Total P&L</th>
      </tr></thead>
      <tbody>
        {rows.map(r => (
          <tr key={r.sym + r.prdTyp + r.posTyp}>
            <td><b>{r.sym}</b> <span style={{ color: 'var(--mute)', fontSize: 11, marginLeft: 6 }}>{r.sn}</span></td>
            <td style={{ fontSize: 11, color: 'var(--mute)' }}>{r.prdTyp}</td>
            <td className={`num ${r.netQty === 0 ? '' : r.netQty > 0 ? 'chg up' : 'chg down'}`}>{r.netQty}</td>
            <td className="num">₹{fmtNum(r.netAvg)}</td>
            <td className="num">₹{fmtNum(r.ltp)}</td>
            <td className={`num chg ${r.dysPnL >= 0 ? 'up' : 'down'}`}>{r.dysPnL >= 0 ? '+' : ''}₹{fmtNum(Math.abs(r.dysPnL))}</td>
            <td className={`num chg ${r.totPnL >= 0 ? 'up' : 'down'}`}>{r.totPnL >= 0 ? '+' : ''}₹{fmtNum(Math.abs(r.totPnL))}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export default function DockPortfolio() {
  const [tab, setTab] = useState<SubTab>('holdings');
  return (
    <div>
      <SubTabs tab={tab} setTab={setTab} />
      {tab === 'holdings' ? <Holdings /> : <Positions />}
    </div>
  );
}
