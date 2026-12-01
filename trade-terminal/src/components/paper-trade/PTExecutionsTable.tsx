import { fmtNum } from '../primitives/format';
import type { PTStrategy, PTExecution } from './data';

// Recent executions table. Extracted verbatim from PaperTradeDashboard.tsx (2026-07-21 split).

export function PTExecutionsTable({ executions, strategies }: { executions: PTExecution[]; strategies: PTStrategy[] }) {
  return (
    <table className="tbl">
      <thead>
        <tr>
          <th>Date</th><th>ID</th><th>Strategy</th><th>Symbol</th><th>Side</th>
          <th style={{ textAlign: 'right' }}>Qty</th>
          <th style={{ textAlign: 'right' }}>Price</th>
          <th style={{ textAlign: 'right' }}>P&amp;L</th>
        </tr>
      </thead>
      <tbody>
        {executions.map((e, i) => {
          const strat = strategies.find(s => s.id === e.strategy);
          return (
            <tr key={`${e.id}-${i}`}>
              <td style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--mute)', fontFeatureSettings: '"tnum"' }}>{e.date}</td>
              <td style={{ fontFamily: 'var(--font-mono)', fontSize: 11, fontFeatureSettings: '"tnum"' }}>{e.id}</td>
              <td style={{ fontSize: 12, maxWidth: 160, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{strat?.name || 'Manual'}</td>
              <td style={{ fontWeight: 500 }}>{e.sym}</td>
              <td style={{ color: e.side === 'BUY' ? 'var(--up)' : 'var(--down)', fontWeight: 500, fontSize: 12 }}>{e.side}</td>
              <td className="num">{e.qty}</td>
              <td className="num">{fmtNum(e.px)}</td>
              <td className="num" style={{ color: e.pnl === 0 ? 'var(--mute)' : e.pnl > 0 ? 'var(--up)' : 'var(--down)' }}>
                {e.pnl === 0 ? '—' : (e.pnl > 0 ? '+' : '') + '₹' + fmtNum(Math.abs(e.pnl), 0)}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

// Trade ON/OFF — the daily go/no-go for REAL orders (live-sleeve kill switch).
// ON: the engine places real trades when a disciplined setup fires. OFF: no
// live trade fires until the user flips it back ON. Paper is unaffected.
