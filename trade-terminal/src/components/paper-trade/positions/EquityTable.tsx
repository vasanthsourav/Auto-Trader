// Equity paper-holdings table with a per-row Sell. Extracted from
// OpenPositionsPanel.tsx (2026-07-24 file split); behaviour unchanged.
import { fmtCcy, fmtNum, fmtPct } from '../../primitives/format';
import { Row } from './cells';
import type { EquityHolding } from './types';

export default function EquityTable({ rows, busyId, onClose }: {
  rows: EquityHolding[] | null;
  busyId: string | null;
  onClose: (h: EquityHolding) => void;
}) {
  if (rows === null) return <Row>Loading…</Row>;
  if (rows.length === 0) return <Row>No equity holdings. Place a buy from the chart or chat.</Row>;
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
          <th />
        </tr>
      </thead>
      <tbody>
        {rows.map(h => {
          const win = (h.pnl ?? 0) >= 0;
          return (
            <tr key={h.id}>
              <td style={{ fontWeight: 500 }}>{h.symbol}</td>
              <td style={{ fontSize: 11, color: 'var(--ink-2)' }}>
                {h.product}{h.t1_qty ? ` · T1:${h.t1_qty}` : ''}
              </td>
              <td className="num">{h.qty}</td>
              <td className="num">{h.avg_price != null ? fmtNum(h.avg_price) : '—'}</td>
              <td className="num">{h.ltp != null ? fmtNum(h.ltp) : '—'}</td>
              <td className="num" style={{ color: win ? 'var(--up)' : 'var(--down)' }}>
                {h.pnl == null ? '—' : (win ? '+' : '') + fmtCcy(h.pnl)}
              </td>
              <td className="num" style={{ color: win ? 'var(--up)' : 'var(--down)' }}>
                {h.pnl_pct == null ? '—' : fmtPct(h.pnl_pct)}
              </td>
              <td>
                <button
                  className="btn-secondary"
                  style={{ fontSize: 10, padding: '2px 8px' }}
                  disabled={busyId === `eq-${h.id}` || (h.qty ?? 0) <= 0}
                  onClick={() => onClose(h)}
                >{busyId === `eq-${h.id}` ? '…' : 'Sell'}</button>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
