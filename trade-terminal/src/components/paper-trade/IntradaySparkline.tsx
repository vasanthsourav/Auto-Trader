// IntradaySparkline — the "shape of the day" curve under the cockpit numbers.
// Samples today's P&L CLIENT-SIDE on each poll (no backend) and persists it
// per-day in localStorage so it rebuilds on refresh. Kept as its OWN component
// and mounted inside a PanelErrorBoundary in CockpitHero, so a bug here can
// never blank the headline numbers again (2026-07-24 — see memory/ui-redesign).
import { useEffect, useMemo, useRef, useState } from 'react';
import { userKey } from '../../lib/userStorage';
import type { MouseEvent as ReactMouseEvent } from 'react';

const CAP = 240;
// Namespaced per account (2026-08-03) — this key used to be browser-global, so
// a second account on the same browser inherited the first account's P&L curve.
const dayKey = (book: string) => userKey(`tt.intraday.${book}.${new Date().toISOString().slice(0, 10)}`);

function load(book: string): number[] {
  try {
    const raw = localStorage.getItem(dayKey(book));
    const arr = raw ? JSON.parse(raw) : [];
    return Array.isArray(arr) ? arr.filter((n) => Number.isFinite(n)) : [];
  } catch { return []; }
}
function save(book: string, s: number[]) {
  try { localStorage.setItem(dayKey(book), JSON.stringify(s.slice(-CAP))); } catch { /* quota */ }
}

// Indian-format signed rupee label, matching the cockpit headline (e.g. "-₹2,642").
const fmtInr = (v: number) =>
  `${v < 0 ? '-' : '+'}₹${Math.abs(Math.round(v)).toLocaleString('en-IN')}`;

export default function IntradaySparkline({ book, value }: { book: string; value: number }) {
  const [series, setSeries] = useState<number[]>(() => load(book));
  const last = useRef<number | null>(null);
  // Hovered sample: data index + cursor pixel-x + container pixel-width (for
  // clamping the tooltip inside the chart). null = not hovering.
  const [hover, setHover] = useState<{ i: number; px: number; w: number } | null>(null);

  useEffect(() => { last.current = null; setSeries(load(book)); }, [book]);
  useEffect(() => {
    if (!Number.isFinite(value)) return;
    if (last.current !== null && Math.abs(value - last.current) < 0.5) return;
    last.current = value;
    setSeries((prev) => { const next = [...prev, value].slice(-CAP); save(book, next); return next; });
  }, [book, value]);

  const color = value > 0 ? 'var(--up)' : value < 0 ? 'var(--down)' : 'var(--mute)';
  const path = useMemo(() => {
    if (series.length < 2) return null;
    const W = 600, H = 48, pad = 4;
    const lo = Math.min(0, ...series);
    const hi = Math.max(0, ...series);
    const span = hi - lo || 1;
    const x = (i: number) => pad + (i / (series.length - 1)) * (W - pad * 2);
    const y = (v: number) => pad + (1 - (v - lo) / span) * (H - pad * 2);
    const line = series.map((v, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
    const area = `${line} L${x(series.length - 1).toFixed(1)},${(H - pad).toFixed(1)} L${x(0).toFixed(1)},${(H - pad).toFixed(1)} Z`;
    // pts kept so the hover crosshair/marker can snap to the exact sample.
    const pts = series.map((v, i) => ({ x: x(i), y: y(v), v }));
    return { line, area, zeroY: y(0).toFixed(1), end: { x: x(series.length - 1), y: y(series[series.length - 1]) }, pts, W, H, pad };
  }, [series]);

  // Map cursor to the nearest sample. x is linear under preserveAspectRatio=none,
  // so pixel-ratio → index maps cleanly regardless of the non-uniform stretch.
  const onMove = (e: ReactMouseEvent<HTMLDivElement>) => {
    if (!path) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const rel = (e.clientX - rect.left) / rect.width;
    const i = Math.max(0, Math.min(series.length - 1, Math.round(rel * (series.length - 1))));
    setHover({ i, px: e.clientX - rect.left, w: rect.width });
  };
  const onLeave = () => setHover(null);

  if (!path) {
    return (
      <div style={{ height: 48, display: 'flex', alignItems: 'center', fontSize: 11, color: 'var(--mute)' }}>
        Intraday curve builds as the day trades…
      </div>
    );
  }
  const gid = `spk-${color.replace(/[^a-z0-9]/gi, '')}`;
  const hp = hover && path.pts[hover.i] ? path.pts[hover.i] : null;
  const hoverColor = hp ? (hp.v > 0 ? 'var(--up)' : hp.v < 0 ? 'var(--down)' : 'var(--mute)') : color;
  // Tooltip x clamped so the pill never spills past either edge; flips below the
  // point when the point sits near the top so it's never clipped.
  const tipLeft = hover ? Math.max(34, Math.min(hover.w - 34, hover.px)) : 0;
  const tipBelow = hp ? hp.y < 18 : false;
  return (
    <div
      style={{ position: 'relative', width: '100%', height: 48, cursor: hp ? 'crosshair' : 'default' }}
      onMouseMove={onMove}
      onMouseLeave={onLeave}
    >
      <svg viewBox={`0 0 ${path.W} ${path.H}`} preserveAspectRatio="none" style={{ width: '100%', height: 48, display: 'block' }}>
        <defs>
          <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity="0.28" />
            <stop offset="100%" stopColor={color} stopOpacity="0" />
          </linearGradient>
        </defs>
        <line x1="0" x2={path.W} y1={path.zeroY} y2={path.zeroY} stroke="var(--line)" strokeWidth="1" strokeDasharray="3 4" />
        <path d={path.area} fill={`url(#${gid})`} />
        <path d={path.line} fill="none" stroke={color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
        {hp && (
          <line x1={hp.x} x2={hp.x} y1={path.pad} y2={path.H - path.pad}
                stroke="var(--ink-3)" strokeWidth="1" strokeDasharray="2 3" vectorEffect="non-scaling-stroke" />
        )}
        <circle cx={path.end.x} cy={path.end.y} r="3.4" fill={color} vectorEffect="non-scaling-stroke" />
        {hp && (
          <circle cx={hp.x} cy={hp.y} r="3.6" fill={hoverColor} stroke="var(--card)" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
        )}
      </svg>
      {hp && (
        <div
          style={{
            position: 'absolute',
            left: tipLeft,
            top: tipBelow ? hp.y + 8 : undefined,
            bottom: tipBelow ? undefined : `calc(100% - ${hp.y}px + 8px)`,
            transform: 'translateX(-50%)',
            padding: '3px 7px',
            borderRadius: 'var(--radius-sm)',
            background: 'var(--card)',
            border: '1px solid var(--line)',
            boxShadow: 'var(--shadow-float)',
            fontFamily: 'var(--font-mono)',
            fontFeatureSettings: '"tnum"',
            fontSize: 11,
            fontWeight: 600,
            lineHeight: 1.2,
            color: hoverColor,
            whiteSpace: 'nowrap',
            pointerEvents: 'none',
            zIndex: 2,
          }}
        >
          {fmtInr(hp.v)}
        </div>
      )}
    </div>
  );
}
