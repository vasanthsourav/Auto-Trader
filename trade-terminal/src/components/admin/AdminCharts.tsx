/**
 * Admin · chart kit — inline SVG, no dependencies.
 *
 * FORM IS CHOSEN BY THE DATA'S JOB, not by what looks impressive:
 *
 *   win rate vs breakeven   → METER with a target marker
 *                             (a single ratio against a limit)
 *   edge per bucket         → DIVERGING COLUMNS around a zero baseline
 *                             (above/below a threshold, signed)
 *   net by exit reason      → DIVERGING BARS, horizontal
 *                             (signed magnitude, long category names)
 *   activity by hour        → RADIAL CLOCK
 *                             (cyclical — the one shape radial beats bars at)
 *
 * WHY P&L IS THE DIVERGING PAIR. For money the two poles already mean
 * something to the reader — profit and loss — so green/red IS the diverging
 * scale, with a neutral zero rule between them. Nothing here is part-to-whole:
 * a losing bucket is a negative number, not a slice of the losses, and a pie
 * would hide the sign entirely.
 *
 * Every chart carries a hover layer, values are labelled in ink (never in the
 * series colour), and each has a table beside or beneath it in the page — so
 * colour is never the only channel carrying meaning.
 */
import { useState } from 'react';

const inr = (n: number) => {
  const a = Math.abs(n);
  const s = n < 0 ? '-' : '';
  if (a >= 1e7) return `${s}₹${(a / 1e7).toFixed(2)}Cr`;
  if (a >= 1e5) return `${s}₹${(a / 1e5).toFixed(2)}L`;
  if (a >= 1e3) return `${s}₹${(a / 1e3).toFixed(1)}k`;
  return `${s}₹${Math.round(a)}`;
};

const UP = 'var(--a-up)';
const DOWN = 'var(--a-down)';

function Tip({ x, y, lines }: { x: number; y: number; lines: string[] }) {
  const w = Math.max(...lines.map((l) => l.length)) * 6.2 + 16;
  const h = lines.length * 14 + 10;
  return (
    <g transform={`translate(${x},${y})`} pointerEvents="none">
      <rect x={-w / 2} y={-h - 10} width={w} height={h} rx={6}
            fill="var(--a-ink)" opacity={0.96} />
      {lines.map((l, i) => (
        <text key={i} x={0} y={-h - 10 + 16 + i * 14} textAnchor="middle"
              fontSize={10.5} fill="#fff" fontWeight={i === 0 ? 700 : 400}>{l}</text>
      ))}
    </g>
  );
}

/* ── 1. Meter: a ratio against the limit it must clear ─────────────────── */

export function WinRateMeter({ winPct, breakevenPct, label }: {
  winPct: number | null; breakevenPct: number | null; label?: string;
}) {
  if (winPct == null) return null;
  const W = 320, H = 46, pad = 2;
  const x = (p: number) => pad + (Math.max(0, Math.min(100, p)) / 100) * (W - pad * 2);
  const clears = breakevenPct != null && winPct >= breakevenPct;
  // The fill carries severity; the track is a lighter step of the same ramp so
  // state reads across the whole bar rather than only where the fill stops.
  const fill = clears ? UP : DOWN;
  return (
    <div>
      <div className="a-tile-label">{label || 'win rate vs breakeven'}</div>
      <svg width={W} height={H} role="img"
           aria-label={`Win rate ${winPct}% against a breakeven of ${breakevenPct ?? '—'}%`}>
        <rect x={pad} y={14} width={W - pad * 2} height={14} rx={7}
              fill={clears ? 'var(--a-up-tint)' : 'var(--a-down-tint)'} />
        <rect x={pad} y={14} width={Math.max(4, x(winPct) - pad)} height={14} rx={7} fill={fill} />
        {breakevenPct != null && (
          <>
            {/* The limit. A line, not a colour change — the reader must see
                exactly where the bar has to reach. */}
            <line x1={x(breakevenPct)} y1={8} x2={x(breakevenPct)} y2={34}
                  stroke="var(--a-ink)" strokeWidth={2} />
            <text x={x(breakevenPct)} y={H - 1} textAnchor="middle"
                  fontSize={9.5} fill="var(--a-ink-2)" fontWeight={700}>
              needs {breakevenPct.toFixed(0)}%
            </text>
          </>
        )}
        <text x={pad + 6} y={25} fontSize={11} fontWeight={800}
              fill={clears ? '#fff' : '#fff'}>{winPct.toFixed(1)}%</text>
      </svg>
    </div>
  );
}

/* ── 2. Diverging columns: signed value per time bucket ────────────────── */

export function EdgeColumns({ rows, height = 130 }: {
  rows: { bucket: string | null; edge: number | null; net: number; trades: number }[];
  height?: number;
}) {
  const [hi, setHi] = useState<number | null>(null);
  const data = rows.filter((r) => r.edge != null).slice(0, 24).reverse();
  if (!data.length) return null;
  const W = Math.max(280, data.length * 30), H = height, top = 14, bot = 20;
  const max = Math.max(...data.map((d) => Math.abs(d.edge!)), 5);
  const zero = top + (H - top - bot) / 2;
  const scale = (H - top - bot) / 2 / max;
  const bw = Math.max(8, Math.min(26, (W - 8) / data.length - 4));   // 4px gap
  return (
    <div style={{ overflowX: 'auto' }}>
      <svg width={W} height={H} onMouseLeave={() => setHi(null)} role="img"
           aria-label="Edge by period, positive above the zero line">
        <line x1={0} y1={zero} x2={W} y2={zero} stroke="var(--a-line)" strokeWidth={1} />
        {data.map((d, i) => {
          const e = d.edge!;
          const cx = 4 + i * ((W - 8) / data.length) + ((W - 8) / data.length - bw) / 2;
          const h = Math.max(2, Math.abs(e) * scale);
          const y = e >= 0 ? zero - h : zero;
          return (
            <g key={i} onMouseEnter={() => setHi(i)}>
              <rect x={cx} y={top - 8} width={bw} height={H - top - bot + 16} fill="transparent" />
              <rect x={cx} y={y} width={bw} height={h} rx={3}
                    fill={e >= 0 ? UP : DOWN} opacity={hi == null || hi === i ? 1 : 0.45} />
            </g>
          );
        })}
        {hi != null && (() => {
          const d = data[hi];
          const cx = 4 + hi * ((W - 8) / data.length) + (W - 8) / data.length / 2;
          return <Tip x={Math.min(Math.max(cx, 60), W - 60)} y={zero - 6}
                      lines={[String(d.bucket), `edge ${d.edge! > 0 ? '+' : ''}${d.edge!.toFixed(1)}`,
                              `${d.trades} trades · ${inr(d.net)}`]} />;
        })()}
        <text x={2} y={10} fontSize={9} fill="var(--a-mute)" fontWeight={700}>+{max.toFixed(0)}</text>
        <text x={2} y={H - 6} fontSize={9} fill="var(--a-mute)" fontWeight={700}>−{max.toFixed(0)}</text>
      </svg>
    </div>
  );
}

/* ── 3. Diverging bars: signed magnitude, long names ───────────────────── */

export function ExitReasonBars({ rows }: {
  rows: { reason: string; net: number; trades: number; winPct: number }[];
}) {
  const [hi, setHi] = useState<number | null>(null);
  const data = [...rows].sort((a, b) => a.net - b.net);
  if (!data.length) return null;
  const rowH = 22, W = 460, labelW = 132, H = data.length * rowH + 16;
  const max = Math.max(...data.map((d) => Math.abs(d.net)), 1);
  const mid = labelW + (W - labelW - 60) / 2;
  const half = (W - labelW - 60) / 2;
  return (
    <div style={{ overflowX: 'auto' }}>
      <svg width={W} height={H} onMouseLeave={() => setHi(null)} role="img"
           aria-label="Net P&L by exit reason, losses left of the zero line">
        <line x1={mid} y1={4} x2={mid} y2={H - 8} stroke="var(--a-line)" strokeWidth={1} />
        {data.map((d, i) => {
          const y = 8 + i * rowH;
          const w = Math.max(2, (Math.abs(d.net) / max) * half);
          const neg = d.net < 0;
          return (
            <g key={d.reason} onMouseEnter={() => setHi(i)}>
              <rect x={0} y={y - 2} width={W} height={rowH} fill="transparent" />
              <text x={labelW - 8} y={y + 12} textAnchor="end" fontSize={10.5}
                    fill="var(--a-ink-2)" fontWeight={600}>{d.reason}</text>
              <rect x={neg ? mid - w : mid} y={y + 2} width={w} height={rowH - 8} rx={3}
                    fill={neg ? DOWN : UP} opacity={hi == null || hi === i ? 1 : 0.45} />
              <text x={neg ? mid - w - 6 : mid + w + 6} y={y + 13}
                    textAnchor={neg ? 'end' : 'start'} fontSize={10}
                    fill="var(--a-ink-2)" fontWeight={700}>{inr(d.net)}</text>
            </g>
          );
        })}
        {hi != null && (
          <Tip x={Math.min(Math.max(mid, 80), W - 80)} y={8 + hi * rowH + 2}
               lines={[data[hi].reason, `${data[hi].trades} trades · ${data[hi].winPct.toFixed(0)}% win`,
                       inr(data[hi].net)]} />
        )}
      </svg>
    </div>
  );
}

/* ── 4. Radial clock: the cyclical one ─────────────────────────────────── */

export function HourWheel({ rows, size = 260 }: {
  rows: { hour: number; net: number; trades: number; winPct: number }[];
  size?: number;
}) {
  const [hi, setHi] = useState<number | null>(null);
  if (!rows.length) return null;
  const R = size / 2, inner = 42, outer = R - 26;
  const max = Math.max(...rows.map((r) => Math.abs(r.net)), 1);
  const byHour = new Map(rows.map((r) => [r.hour, r]));
  // A full 24h dial: the market's shape is the point, so empty hours must
  // still occupy their slice rather than closing the ring up.
  const slice = (Math.PI * 2) / 24;
  const pt = (a: number, r: number) => [R + Math.sin(a) * r, R - Math.cos(a) * r];
  return (
    <div style={{ display: 'flex', gap: 14, alignItems: 'center', flexWrap: 'wrap' }}>
      <svg width={size} height={size} onMouseLeave={() => setHi(null)} role="img"
           aria-label="Net P&L by hour of day, arranged as a 24-hour dial">
        <circle cx={R} cy={R} r={outer} fill="none" stroke="var(--a-hair)" strokeWidth={1} />
        <circle cx={R} cy={R} r={inner} fill="none" stroke="var(--a-line)" strokeWidth={1} />
        {[0, 6, 12, 18].map((h) => {
          const [tx, ty] = pt(h * slice, outer + 14);
          return <text key={h} x={tx} y={ty + 3} textAnchor="middle" fontSize={9.5}
                       fill="var(--a-mute)" fontWeight={700}>{String(h).padStart(2, '0')}</text>;
        })}
        {Array.from({ length: 24 }, (_, h) => {
          const d = byHour.get(h);
          const a0 = h * slice - slice / 2 + 0.012;      // 2px-ish gap
          const a1 = h * slice + slice / 2 - 0.012;
          const len = d ? inner + (Math.abs(d.net) / max) * (outer - inner) : inner;
          const [x0, y0] = pt(a0, inner), [x1, y1] = pt(a1, inner);
          const [x2, y2] = pt(a1, len), [x3, y3] = pt(a0, len);
          const path = `M${x0},${y0} A${inner},${inner} 0 0 1 ${x1},${y1} L${x2},${y2} A${len},${len} 0 0 0 ${x3},${y3} Z`;
          return (
            <g key={h} onMouseEnter={() => d && setHi(h)}>
              <path d={path} fill={!d ? 'var(--a-hair)' : d.net >= 0 ? UP : DOWN}
                    opacity={!d ? 1 : hi == null || hi === h ? 0.92 : 0.4} />
            </g>
          );
        })}
        <text x={R} y={R - 2} textAnchor="middle" fontSize={10} fill="var(--a-mute)"
              fontWeight={700}>BY HOUR</text>
        <text x={R} y={R + 12} textAnchor="middle" fontSize={10} fill="var(--a-mute)">IST</text>
        {hi != null && byHour.get(hi) && (() => {
          const d = byHour.get(hi)!;
          const [tx, ty] = pt(hi * slice, outer * 0.72);
          return <Tip x={Math.min(Math.max(tx, 70), size - 70)} y={Math.max(ty, 34)}
                      lines={[`${String(hi).padStart(2, '0')}:00 IST`,
                              `${d.trades} trades · ${d.winPct.toFixed(0)}% win`, inr(d.net)]} />;
        })()}
      </svg>
      {/* Legend: identity is never colour-alone. */}
      <div style={{ display: 'grid', gap: 5, fontSize: 11, color: 'var(--a-ink-2)' }}>
        <span><i style={{ display: 'inline-block', width: 9, height: 9, borderRadius: 2,
                          background: UP, marginRight: 6 }} />profitable hour</span>
        <span><i style={{ display: 'inline-block', width: 9, height: 9, borderRadius: 2,
                          background: DOWN, marginRight: 6 }} />losing hour</span>
        <span><i style={{ display: 'inline-block', width: 9, height: 9, borderRadius: 2,
                          background: 'var(--a-hair)', marginRight: 6 }} />no trades</span>
        <span className="a-muted" style={{ fontSize: 10.5, maxWidth: 150, lineHeight: 1.4 }}>
          Spoke length is |net P&amp;L|; the dial is 24h so the session&apos;s shape
          is visible at a glance.
        </span>
      </div>
    </div>
  );
}
