// Payoff-at-expiry diagram for a defined-risk credit spread. Drawn from the
// spread's breakevens + max profit/loss + type — no extra data needed. It's a
// clean visual of the risk/reward shape: green profit plateau, red max-loss
// floor, zero-crossings at the breakevens.

interface Props {
  type: string;                 // bull_put | bear_call | iron_condor
  breakevens?: string;          // "57315.8" or "57315.8-59716.8"
  maxProfit: number;
  maxLoss: number;
  spot?: number;                // underlying LTP, for a marker
}

function parseBEs(s?: string): number[] {
  return (s || '')
    .split(/[-–—]/)
    .map(x => parseFloat(x.replace(/[^\d.]/g, '')))
    .filter(v => Number.isFinite(v) && v > 0);
}

// Piecewise (x = underlying price, y = P&L at expiry). Schematic but
// directionally exact: plateaus at +maxProfit / -maxLoss, zeros at breakevens.
function points(type: string, bes: number[], mp: number, ml: number): { pts: [number, number][]; xmin: number; xmax: number } {
  if (type === 'iron_condor' && bes.length >= 2) {
    const [lo, hi] = [Math.min(bes[0], bes[1]), Math.max(bes[0], bes[1])];
    const range = hi - lo || hi * 0.05;
    const wing = range * 0.6;
    const innerLo = lo + range * 0.18, innerHi = hi - range * 0.18;   // ≈ short strikes
    return {
      pts: [[lo - wing, -ml], [lo, 0], [innerLo, mp], [innerHi, mp], [hi, 0], [hi + wing, -ml]],
      xmin: lo - wing, xmax: hi + wing,
    };
  }
  const be = bes[0] || 0;
  const gap = be * 0.02 || 1;      // ≈ credit distance to the short strike
  const wing = be * 0.04 || 2;
  if (type === 'bear_call') {
    return { pts: [[be - wing * 2, mp], [be - gap, mp], [be, 0], [be + wing, -ml]], xmin: be - wing * 2, xmax: be + wing };
  }
  // bull_put (default)
  return { pts: [[be - wing, -ml], [be, 0], [be + gap, mp], [be + wing * 2, mp]], xmin: be - wing, xmax: be + wing * 2 };
}

export default function PayoffChart({ type, breakevens, maxProfit, maxLoss, spot }: Props) {
  const bes = parseBEs(breakevens);
  const mp = Math.max(1, Math.abs(maxProfit));
  const ml = Math.max(1, Math.abs(maxLoss));
  if (!bes.length) return <div style={{ fontSize: 11, color: 'var(--mute)' }}>No breakeven data to chart.</div>;

  const { pts, xmin, xmax } = points(type, bes, mp, ml);
  const W = 520, H = 150, padL = 8, padR = 8, padT = 10, padB = 22;
  const ymax = mp, ymin = -ml;
  const sx = (x: number) => padL + ((x - xmin) / (xmax - xmin || 1)) * (W - padL - padR);
  const sy = (y: number) => padT + (1 - (y - ymin) / ((ymax - ymin) || 1)) * (H - padT - padB);
  const zeroY = sy(0);
  const line = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${sx(p[0]).toFixed(1)},${sy(p[1]).toFixed(1)}`).join(' ');
  // area fill split at the zero line
  const areaTop = `${line} L${sx(pts[pts.length - 1][0]).toFixed(1)},${zeroY.toFixed(1)} L${sx(pts[0][0]).toFixed(1)},${zeroY.toFixed(1)} Z`;

  return (
    <div>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" height={H} style={{ display: 'block' }}>
        {/* zero line */}
        <line x1={padL} y1={zeroY} x2={W - padR} y2={zeroY} stroke="var(--line, #e2e8f0)" strokeWidth="1" strokeDasharray="3 3" />
        {/* payoff area (green above zero, red below via clip using two fills) */}
        <defs>
          <clipPath id="above"><rect x="0" y="0" width={W} height={zeroY} /></clipPath>
          <clipPath id="below"><rect x="0" y={zeroY} width={W} height={H - zeroY} /></clipPath>
        </defs>
        <path d={areaTop} fill="rgba(22,163,74,0.14)" clipPath="url(#above)" />
        <path d={areaTop} fill="color-mix(in srgb, var(--down) 12%, transparent)" clipPath="url(#below)" />
        {/* payoff line */}
        <path d={line} fill="none" stroke="var(--ink, #0f172a)" strokeWidth="2" strokeLinejoin="round" />
        {/* breakeven markers */}
        {bes.map((b, i) => (
          <g key={i}>
            <line x1={sx(b)} y1={padT} x2={sx(b)} y2={H - padB} stroke="#94a3b8" strokeWidth="1" strokeDasharray="2 2" />
            <text x={sx(b)} y={H - 8} fontSize="9" fill="var(--mute, #64748b)" textAnchor="middle">{Math.round(b)}</text>
          </g>
        ))}
        {/* spot marker */}
        {spot && spot >= xmin && spot <= xmax && (
          <g>
            <line x1={sx(spot)} y1={padT} x2={sx(spot)} y2={H - padB} stroke="#059669" strokeWidth="1.5" />
            <text x={sx(spot)} y={padT + 8} fontSize="9" fill="#059669" textAnchor="middle" fontWeight="700">spot</text>
          </g>
        )}
      </svg>
      <div style={{ display: 'flex', gap: 16, fontSize: 10.5, color: 'var(--mute)', marginTop: 2 }}>
        <span>Max profit <b style={{ color: 'var(--up, #16a34a)' }}>+{Math.round(mp)}</b></span>
        <span>Max loss <b style={{ color: 'var(--down, #dc2626)' }}>−{Math.round(ml)}</b></span>
        <span>Breakeven <b style={{ color: 'var(--ink)' }}>{bes.map(b => Math.round(b)).join(' / ')}</b></span>
      </div>
    </div>
  );
}
