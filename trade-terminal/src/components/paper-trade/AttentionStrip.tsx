// AttentionStrip — idea #2 (2026-07-24). Most open positions are fine and
// should stay QUIET; this surfaces only the ones that need the trader's hand:
//   • at-risk  — LTP within 8% of the stop (red)
//   • trailing — trail armed, gains locking in (green pulse)
//   • near target — LTP within 8% of target (amber)
// Everything calm collapses into a single "N healthy" line. Nothing open ⇒
// the strip hides entirely. Works in both books: PAPER polls /api/positions,
// LIVE reads the positions the dashboard already holds.
import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import { fmtCcy } from '../primitives/format';

interface Pos {
  key: string;
  name: string;
  side: string;      // BUY | SELL
  ltp?: number;
  sl?: number;
  target?: number;
  trailActive?: boolean;
  pnl?: number;
}

type Kind = 'risk' | 'target' | 'trail';
interface Flag { pos: Pos; kind: Kind; note: string }

const NEAR = 0.08; // within 8% of a level = "near"

function classify(p: Pos): Flag | null {
  const { ltp, sl, target, side } = p;
  if (ltp == null || ltp <= 0) return null;
  const short = (side || 'BUY').toUpperCase() === 'SELL';
  // Gap toward the stop / target as a fraction of LTP, sign-corrected for side.
  const slGap = sl != null ? (short ? (sl - ltp) : (ltp - sl)) / ltp : null;
  const tgtGap = target != null ? (short ? (ltp - target) : (target - ltp)) / ltp : null;

  if (slGap != null && slGap >= -0.005 && slGap <= NEAR) {
    return { pos: p, kind: 'risk', note: `LTP ${fmtCcy(ltp)} · stop ${fmtCcy(sl!)}` };
  }
  if (p.trailActive) {
    return { pos: p, kind: 'trail', note: `trailing · ${fmtCcy(ltp)}` };
  }
  if (tgtGap != null && tgtGap >= -0.005 && tgtGap <= NEAR) {
    return { pos: p, kind: 'target', note: `LTP ${fmtCcy(ltp)} · target ${fmtCcy(target!)}` };
  }
  return null;
}

const STYLE: Record<Kind, { color: string; bg: string; label: string; icon: string }> = {
  risk:   { color: 'var(--down)', bg: 'color-mix(in oklab, var(--down) 10%, var(--card))', label: 'Near stop', icon: '▼' },
  target: { color: 'var(--warn)', bg: 'color-mix(in oklab, var(--warn) 10%, var(--card))', label: 'Near target', icon: '▲' },
  trail:  { color: 'var(--up)',   bg: 'color-mix(in oklab, var(--up) 10%, var(--card))',   label: 'Trailing', icon: '⤴' },
};

export default function AttentionStrip({ liveMode, livePositions }:
  { liveMode: boolean; livePositions?: any[] }) {
  const [paper, setPaper] = useState<Pos[] | null>(null);

  // PAPER — poll open F&O positions. LIVE positions come in as a prop, so no
  // fetch (and no double-polling of the broker).
  useEffect(() => {
    if (liveMode) return;
    let cancelled = false;
    const load = () =>
      itb.get<{ positions: any[] }>('/api/positions')
        .then(r => {
          if (cancelled) return;
          const rows = (r.positions ?? [])
            .filter(x => (x.status ?? 'OPEN') !== 'CLOSED' && (x.qty ?? 0) !== 0)
            .map((x): Pos => ({
              key: String(x.id ?? x.symbol),
              name: x.displaySymbol || x.symbol,
              side: x.side || 'BUY',
              ltp: x.ltp,
              sl: x.trailSL && x.trailActive ? x.trailSL : x.sl,
              target: x.target,
              trailActive: x.trailActive,
              pnl: x.unrealised ?? x.pnl,
            }));
          setPaper(rows);
        })
        .catch(() => { if (!cancelled) setPaper([]); });
    load();
    // 1s, self-scheduling (2026-08-07). Chained from the response rather than
    // a fixed interval so a slow call delays the next one instead of queueing.
    let busy = false;
    const id = setInterval(() => {
      if (document.hidden || busy) return;
      busy = true;
      Promise.resolve(load()).finally(() => { busy = false; });
    }, 1000);
    return () => { cancelled = true; clearInterval(id); };
  }, [liveMode]);

  const positions: Pos[] = liveMode
    ? (livePositions ?? []).map((x, i): Pos => ({
        key: (x.sym || '') + i,
        name: x.display || x.sym,
        side: x.side || 'BUY',
        ltp: x.ltp,
        sl: x.trailStop && x.trailActive ? x.trailStop : x.sl,
        target: x.target,
        trailActive: x.trailActive,
        pnl: x.pnl,
      }))
    : (paper ?? []);

  if (positions.length === 0) return null; // nothing open → nothing to say

  const flags = positions.map(classify).filter((f): f is Flag => f !== null)
    // risk first (most urgent), then target, then trail
    .sort((a, b) => ({ risk: 0, target: 1, trail: 2 })[a.kind] - ({ risk: 0, target: 1, trail: 2 })[b.kind]);
  const healthy = positions.length - flags.length;

  // All calm — one quiet reassuring line, no noise.
  if (flags.length === 0) {
    return (
      <div style={{
        display: 'flex', alignItems: 'center', gap: 8, marginBottom: 16,
        padding: '9px 14px', borderRadius: 10, border: '1px solid var(--line)',
        background: 'var(--card)', fontSize: 12.5, color: 'var(--ink-2)',
      }}>
        <span style={{ color: 'var(--up)', fontSize: 14 }}>✓</span>
        <strong style={{ color: 'var(--ink)' }}>{positions.length}</strong> position{positions.length === 1 ? '' : 's'} open ·
        <span style={{ color: 'var(--up)', fontWeight: 600 }}>all healthy</span>
        <span style={{ color: 'var(--mute)' }}>— none near a stop or target</span>
      </div>
    );
  }

  return (
    <div style={{ marginBottom: 16 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 7 }}>
        <span style={{ fontSize: 11, fontWeight: 700, letterSpacing: '0.06em', textTransform: 'uppercase', color: 'var(--mute)' }}>
          Needs attention
        </span>
        <span style={{ fontSize: 11, color: 'var(--mute)' }}>{flags.length} of {positions.length}</span>
        {healthy > 0 && (
          <span style={{ marginLeft: 'auto', fontSize: 11.5, color: 'var(--ink-2)' }}>
            <span style={{ color: 'var(--up)' }}>✓</span> {healthy} other{healthy === 1 ? '' : 's'} healthy
          </span>
        )}
      </div>
      <div style={{ display: 'flex', gap: 10, overflowX: 'auto', paddingBottom: 4 }}>
        {flags.map(({ pos, kind, note }) => {
          const s = STYLE[kind];
          return (
            <div key={pos.key} style={{
              flex: '0 0 auto', minWidth: 190, display: 'flex', gap: 10,
              padding: '10px 14px', borderRadius: 12, background: s.bg,
              border: `1px solid color-mix(in oklab, ${s.color} 35%, var(--line))`,
              borderLeft: `4px solid ${s.color}`,
              boxShadow: kind === 'risk' ? `0 0 0 1px color-mix(in oklab, ${s.color} 20%, transparent)` : 'none',
              animation: kind === 'trail' ? 'live-pulse 2s ease-out infinite' : undefined,
            }}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <span style={{ color: s.color, fontSize: 12 }}>{s.icon}</span>
                  <span style={{ fontSize: 10, fontWeight: 700, letterSpacing: '0.04em', textTransform: 'uppercase', color: s.color }}>{s.label}</span>
                </div>
                <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink)', marginTop: 3, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                  {pos.name}
                </div>
                <div style={{ fontSize: 10.5, color: 'var(--mute)', marginTop: 2 }}>{note}</div>
              </div>
              {pos.pnl != null && (
                <div style={{ fontSize: 12, fontWeight: 700, alignSelf: 'center', color: pos.pnl >= 0 ? 'var(--up)' : 'var(--down)', fontVariantNumeric: 'tabular-nums' }}>
                  {pos.pnl >= 0 ? '+' : ''}{fmtCcy(pos.pnl)}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
