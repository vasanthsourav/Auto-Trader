// Credit-spread book — OPEN spreads only; closed ones live in the Closed
// tab with every other exit. Read-only: exits are the engine's job
// (profit-take 50% credit / stop 2× / expiry sweep). Extracted from
// OpenPositionsPanel.tsx (2026-07-24 file split); behaviour unchanged.
import { Fragment, useState } from 'react';
import { explainPosition, type PositionExplain } from '../../../lib/itbApi';
import PayoffChart from '../PayoffChart';
import { fmtCcy } from '../../primitives/format';
import type { SpreadRow } from './types';

export default function SpreadsTable({ open }: {
  open: SpreadRow[] | null;
}) {
  const [whyOpen, setWhyOpen] = useState<string | null>(null);
  const [payoffOpen, setPayoffOpen] = useState<string | null>(null);
  const [whyData, setWhyData] = useState<Record<string, PositionExplain & { loading?: boolean }>>({});
  const toggleWhy = async (id: string) => {
    if (whyOpen === id) { setWhyOpen(null); return; }
    setWhyOpen(id);
    if (!whyData[id]) {
      setWhyData(d => ({ ...d, [id]: { ai: true, loading: true } }));
      try {
        const r = await explainPosition(`spread:${id}`);
        setWhyData(d => ({ ...d, [id]: r }));
      } catch {
        setWhyData(d => ({ ...d, [id]: { ai: true, why: 'Could not load the explanation right now.' } }));
      }
    }
  };
  const label = (t: string) =>
    t === 'bull_put' ? 'Bull Put' : t === 'bear_call' ? 'Bear Call'
    : t === 'iron_condor' ? 'Iron Condor' : t;
  // MySQL DECIMALs serialize as strings — coerce before any math/format.
  const n = (v: unknown) => Number(v) || 0;
  if ((open?.length ?? 0) === 0) {
    return <div style={{ padding: 16, fontSize: 12, color: 'var(--mute)' }}>
      No open spreads right now. The sleeve opens defined-risk credit spreads
      from index signals and regime scans inside its entry windows; today's
      closed ones are in the Closed tab.
    </div>;
  }
  return (
    <table className="tbl">
      <thead>
        <tr>
          <th>SPREAD</th><th className="num">LOTS</th><th className="num">CREDIT</th>
          <th className="num">MAX P/L</th><th>BREAKEVEN</th><th className="num">P&amp;L</th><th>STATUS</th>
        </tr>
      </thead>
      <tbody>
        {(open ?? []).map(s => {
          const sid = String(s.id);
          return (
          <Fragment key={`o-${sid}`}>
          <tr>
            <td>
              <strong>{s.underlying}</strong> {label(s.type)} <span style={{ color: 'var(--mute)', fontSize: 10 }}>{s.expiry}</span>
              {s.legsText && (
                <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 2, whiteSpace: 'nowrap' }}>{s.legsText}</div>
              )}
            </td>
            <td className="num">{n(s.lots)}</td>
            <td className="num">{n(s.credit).toFixed(2)}</td>
            <td className="num" style={{ fontSize: 11 }}>
              <span style={{ color: 'var(--up)' }}>+{Math.round(n(s.max_profit))}</span>
              {' / '}
              <span style={{ color: 'var(--down)' }}>−{Math.round(n(s.max_loss))}</span>
            </td>
            <td className="mono" style={{ fontSize: 11 }}>{s.breakevens || '—'}</td>
            <td className="num" style={{ color: n(s.unrealised) >= 0 ? 'var(--up)' : 'var(--down)' }}>
              {n(s.unrealised) >= 0 ? '+' : ''}{fmtCcy(n(s.unrealised))}
            </td>
            <td>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                <span style={{ fontSize: 10, fontWeight: 600, color: 'var(--info)' }}>OPEN</span>
                <button className="btn-secondary" style={{ fontSize: 10, padding: '2px 8px' }}
                  onClick={() => setPayoffOpen(p => p === sid ? null : sid)} title="Payoff at expiry">
                  {payoffOpen === sid ? 'Hide' : '📈 Payoff'}
                </button>
                <button className="btn-secondary" style={{ fontSize: 10, padding: '2px 8px' }}
                  onClick={() => toggleWhy(sid)} title="Why did the engine open this spread?">
                  {whyOpen === sid ? 'Hide' : 'Why?'}
                </button>
              </div>
            </td>
          </tr>
          {payoffOpen === sid && (
            <tr>
              <td colSpan={7} style={{ padding: '8px 14px 14px', background: 'var(--paper-2)' }}>
                <PayoffChart type={s.type} breakevens={s.breakevens}
                  maxProfit={n(s.max_profit)} maxLoss={n(s.max_loss)} />
              </td>
            </tr>
          )}
          {whyOpen === sid && (
            <tr>
              <td colSpan={7} style={{ padding: '4px 12px 12px', background: 'var(--paper-2)' }}>
                {(() => {
                  const w = whyData[sid];
                  if (!w || w.loading) return <span style={{ fontSize: 12, color: 'var(--mute)' }}>Thinking…</span>;
                  if (w.ai === false) return (
                    <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start', padding: '8px 10px', borderRadius: 10, border: '1px solid var(--accent-border)', background: 'var(--accent-tint)' }}>
                      <span style={{ fontSize: 15 }}>🔒</span>
                      <div style={{ fontSize: 12, color: 'var(--ink-2)', lineHeight: 1.5 }}>{w.upsell}</div>
                    </div>
                  );
                  return (
                    <div style={{ fontSize: 12.5, color: 'var(--ink)', lineHeight: 1.55, display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                      <span style={{ fontSize: 13 }}>🤖</span>
                      <div>{w.strategy && <span style={{ fontWeight: 600 }}>{w.strategy}: </span>}{w.why}</div>
                    </div>
                  );
                })()}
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
