// Shared cell/badge primitives for the positions tables. Extracted from
// OpenPositionsPanel.tsx (2026-07-24 file split); markup unchanged.
import type { ReactNode } from 'react';

// MCX commodity futures are BUY=LONG / SELL=SHORT (no CE/PE). Options carry
// CE/PE in their symbol. Render an unambiguous direction so a futures row
// doesn't look like a blank option.
export function dirLabel(symbol?: string, exchange?: string, side?: string): string {
  const s = (symbol || '').toUpperCase();
  const sd = (side || '').toUpperCase();
  const isOption = s.endsWith('CE') || s.endsWith('PE');
  if ((exchange || '').toUpperCase() === 'MCX' || !isOption) {
    return `${sd} · ${sd === 'BUY' ? 'LONG' : 'SHORT'}`;
  }
  return `${sd} ${s.endsWith('CE') ? 'CE' : 'PE'}`;
}

// Direction as a polished pill — green for long/buy-CE, red for short/sell-PE.
export function DirBadge({ symbol, exchange, side }: { symbol?: string; exchange?: string; side?: string }) {
  const s = (symbol || '').toUpperCase();
  const sd = (side || '').toUpperCase();
  const isOption = s.endsWith('CE') || s.endsWith('PE');
  const up = (exchange || '').toUpperCase() === 'MCX' || !isOption
    ? sd === 'BUY'
    : s.endsWith('CE');
  return (
    <span style={{
      display: 'inline-flex', alignItems: 'center',
      padding: '2px 8px', borderRadius: 999, fontSize: 11, fontWeight: 700,
      letterSpacing: '0.02em', whiteSpace: 'nowrap',
      color: up ? 'var(--up)' : 'var(--down)',
      background: up ? 'color-mix(in srgb, var(--up) 14%, transparent)'
                     : 'color-mix(in srgb, var(--down) 14%, transparent)',
      border: `1px solid ${up ? 'color-mix(in srgb, var(--up) 30%, transparent)'
                              : 'color-mix(in srgb, var(--down) 30%, transparent)'}`,
    }}>{dirLabel(symbol, exchange, side)}</span>
  );
}

// Two-line qty cell: "N lots" prominent + "(Q contracts)" muted below.
// Falls back to a plain qty when lotSize wasn't recorded (legacy rows
// pre-2026-05-25 lack the lot_size column). Used in both the open-
// positions table and the closed-trades table.
export function QtyLotsCell({ qty, lotSize, lots }: {
  qty: number;
  lotSize?: number | null;
  lots?: number | null;
}) {
  if (!lotSize || !lots) {
    return <td className="num">{qty}</td>;
  }
  return (
    <td className="num">
      <div style={{ fontWeight: 600 }}>{lots} lot{lots === 1 ? '' : 's'}</div>
      <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 1 }}>
        ×{lotSize} = {qty}
      </div>
    </td>
  );
}

export function Row({ children }: { children: ReactNode }) {
  return <div style={{ padding: 16, fontSize: 12, color: 'var(--mute)' }}>{children}</div>;
}
