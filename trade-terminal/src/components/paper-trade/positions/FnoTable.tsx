// F&O open-positions table with per-row "Why?" (AI explanation) and Close.
// Extracted from OpenPositionsPanel.tsx (2026-07-24 file split); unchanged.
import { Fragment, useState } from 'react';
import { explainPosition, type PositionExplain } from '../../../lib/itbApi';
import { fmtCcy, fmtNum, fmtPct } from '../../primitives/format';
import { DirBadge, QtyLotsCell, Row } from './cells';
import type { FnoPosition } from './types';

export default function FnoTable({ rows, busyId, onClose }: {
  rows: FnoPosition[] | null;
  busyId: string | null;
  onClose: (p: FnoPosition) => void;
}) {
  // AI "why this trade" — expands a plain-English explanation per position
  // (gated server-side by the Managed AI add-on; non-subscribers see an upsell).
  const [whyOpen, setWhyOpen] = useState<string | null>(null);
  const [whyData, setWhyData] = useState<Record<string, PositionExplain & { loading?: boolean }>>({});
  const toggleWhy = async (p: FnoPosition) => {
    const id = String(p.id ?? p.symbol);
    if (whyOpen === id) { setWhyOpen(null); return; }
    setWhyOpen(id);
    if (!whyData[id]) {
      setWhyData(d => ({ ...d, [id]: { ai: true, loading: true } }));
      try {
        const r = await explainPosition(String(p.id ?? ''));
        setWhyData(d => ({ ...d, [id]: r }));
      } catch {
        setWhyData(d => ({ ...d, [id]: { ai: true, why: 'Could not load the explanation right now.' } }));
      }
    }
  };
  if (rows === null) return <Row>Loading…</Row>;
  if (rows.length === 0) return <Row>No open F&O positions. Open one from the option chain or via the chat agent.</Row>;
  return (
    <table className="tbl">
      <thead>
        <tr>
          <th>Symbol</th>
          <th>Side</th>
          <th style={{ textAlign: 'right' }}>Qty</th>
          <th style={{ textAlign: 'right' }}>Entry</th>
          <th style={{ textAlign: 'right' }}>LTP</th>
          <th style={{ textAlign: 'right' }}>SL / Target</th>
          <th style={{ textAlign: 'right' }}>Unrealised</th>
          <th />
        </tr>
      </thead>
      <tbody>
        {rows.map(p => {
          const u = p.unrealised ?? 0;
          const win = u >= 0;
          // API doesn't ship unrealised_pct — compute from entry × qty.
          const invested = (p.entry ?? 0) * (p.qty ?? 0);
          const uPct = invested > 0 ? (u / invested) * 100 : null;
          const rowId = String(p.id ?? p.symbol);
          return (
            <Fragment key={rowId}>
            <tr>
              <td style={{ fontWeight: 500 }}>
                {p.displaySymbol || p.symbol}
                {p.exchange && p.exchange !== 'NFO' && (
                  <span
                    title={`Traded on ${p.exchange}`}
                    style={{
                      fontSize: 9, fontWeight: 700,
                      marginLeft: 6, padding: '1px 5px',
                      borderRadius: 4, letterSpacing: '0.04em',
                      background: p.exchange === 'MCX'
                        ? 'color-mix(in oklab, var(--accent, #e35b2d) 18%, transparent)'
                        : 'var(--paper-2)',
                      color: p.exchange === 'MCX' ? 'var(--accent, #e35b2d)' : 'var(--mute)',
                    }}
                  >{p.exchange}</span>
                )}
              </td>
              <td><DirBadge symbol={p.symbol} exchange={p.exchange} side={p.side} /></td>
              <QtyLotsCell qty={p.qty} lotSize={p.lotSize} lots={p.lots} />
              <td className="num">{p.entry != null ? fmtNum(p.entry) : '—'}</td>
              <td className="num">
                {p.ltp != null ? fmtNum(p.ltp) : '—'}
                {p.ltp_source === 'intrinsic' && (
                  <span title="Samco isn't quoting this contract — value estimated from underlying spot (intrinsic only, no time premium)"
                    style={{ fontSize: 9, padding: '0 4px', marginLeft: 4, borderRadius: 99, background: 'var(--accent-tint)', color: 'var(--accent-text)' }}>
                    est
                  </span>
                )}
                {p.ltp_source === 'stale' && (
                  <span title="No live quote available — showing cached value from order time"
                    style={{ fontSize: 9, padding: '0 4px', marginLeft: 4, borderRadius: 99, background: 'var(--paper-2)', color: 'var(--mute)' }}>
                    stale
                  </span>
                )}
              </td>
              <td className="num" style={{ fontSize: 11, lineHeight: 1.4 }}>
                {/* SL stack — base SL above, trail SL below (when active).
                    Trail SL appears in green when active because it
                    locks in profit; the base SL line dims to grey so
                    the active line is what catches the eye. */}
                <div style={{ color: p.trailActive ? 'var(--mute)' : 'inherit' }}>
                  {p.sl != null ? `SL ${fmtNum(p.sl)}` : '—'}
                </div>
                {p.trailSL != null && p.trailActive && (
                  <div style={{ color: 'var(--up)', fontWeight: 500 }}>
                    Trail {fmtNum(p.trailSL)}
                  </div>
                )}
                <div>
                  {p.target != null ? `TGT ${fmtNum(p.target)}` : ''}
                </div>
                {p.peakLTP != null && p.peakLTP !== p.entry && (
                  <div style={{ color: 'var(--mute)', fontSize: 10 }}>
                    peak {fmtNum(p.peakLTP)}
                  </div>
                )}
              </td>
              <td className="num" style={{ color: win ? 'var(--up)' : 'var(--down)' }}>
                {win ? '+' : ''}{fmtCcy(u)}
                {uPct != null && <span style={{ fontSize: 10, marginLeft: 4 }}>{fmtPct(uPct)}</span>}
              </td>
              <td>
                <div style={{ display: 'flex', gap: 6, justifyContent: 'flex-end' }}>
                  <button
                    className="btn-secondary"
                    style={{ fontSize: 10, padding: '2px 8px' }}
                    onClick={() => toggleWhy(p)}
                    title="Why did the engine open this trade?"
                  >{whyOpen === rowId ? 'Hide' : 'Why?'}</button>
                  <button
                    className="btn-secondary"
                    style={{ fontSize: 10, padding: '2px 8px' }}
                    disabled={busyId === `fno-${p.symbol}`}
                    onClick={() => onClose(p)}
                  >{busyId === `fno-${p.symbol}` ? '…' : 'Close'}</button>
                </div>
              </td>
            </tr>
            {whyOpen === rowId && (
              <tr>
                <td colSpan={8} style={{ padding: '4px 12px 12px', background: 'var(--paper-2)' }}>
                  {(() => {
                    const w = whyData[rowId];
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
