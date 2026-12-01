import { useMemo, useRef, useState } from 'react';

interface Props {
  data: number[];
  height?: number;
  // Optional per-point label (e.g. ISO date). Same length as `data`.
  labels?: string[];
  // Optional value formatter for the tooltip; defaults to localised ₹.
  formatValue?: (v: number) => string;
}

export default function EquityCurve({ data, height = 180, labels, formatValue }: Props) {
  const w = 800;
  const pad = 12;
  const wrapRef = useRef<HTMLDivElement>(null);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const { pts, path, min, max } = useMemo(() => {
    if (data.length === 0) return { pts: [] as Array<[number, number]>, path: '', min: 0, max: 0 };
    const min = Math.min(...data), max = Math.max(...data);
    const range = max - min || 1;
    const pts = data.map<[number, number]>((v, i) => [
      pad + (i / Math.max(1, data.length - 1)) * (w - pad * 2),
      height - pad - ((v - min) / range) * (height - pad * 2),
    ]);
    const path = 'M ' + pts.map(p => p.join(' ')).join(' L ');
    return { pts, path, min, max };
  }, [data, height]);

  const fmt = formatValue ?? defaultFormat;

  function onMove(e: React.MouseEvent<HTMLDivElement>) {
    if (!wrapRef.current || data.length === 0) return;
    const rect = wrapRef.current.getBoundingClientRect();
    const x = e.clientX - rect.left;
    // Convert pixel x → viewBox x → index.
    const vbX = (x / rect.width) * w;
    const innerW = w - pad * 2;
    const ratio = Math.max(0, Math.min(1, (vbX - pad) / innerW));
    const idx = Math.round(ratio * (data.length - 1));
    setHoverIdx(idx);
  }

  function onLeave() { setHoverIdx(null); }

  const hovered = hoverIdx != null ? pts[hoverIdx] : null;
  const value = hoverIdx != null ? data[hoverIdx] : null;
  const label = hoverIdx != null && labels ? labels[hoverIdx] : null;
  // Tooltip x in pixels relative to wrapper.
  const tipLeftPct = hovered ? (hovered[0] / w) * 100 : 0;
  // Flip tooltip to the left side of the cursor near the right edge.
  const tipOnRight = tipLeftPct > 70;

  return (
    <div ref={wrapRef} onMouseMove={onMove} onMouseLeave={onLeave} style={{ position: 'relative', cursor: data.length > 0 ? 'crosshair' : 'default' }}>
      <svg viewBox={`0 0 ${w} ${height}`} className="chart-svg" style={{ height, display: 'block', width: '100%' }} preserveAspectRatio="none">
        <defs>
          <linearGradient id="eqg" x1="0" x2="0" y1="0" y2="1">
            <stop offset="0" stopColor="var(--accent)" stopOpacity="0.35" />
            <stop offset="1" stopColor="var(--accent)" stopOpacity="0" />
          </linearGradient>
        </defs>
        {pts.length > 0 && (
          <>
            <path d={`${path} L ${w - pad} ${height - pad} L ${pad} ${height - pad} Z`} fill="url(#eqg)" />
            <path d={path} fill="none" stroke="var(--ink)" strokeWidth="1.6" />
          </>
        )}
        {hovered && (
          <g>
            <line
              x1={hovered[0]} x2={hovered[0]}
              y1={pad} y2={height - pad}
              stroke="var(--ink-3)"
              strokeWidth={0.8}
              strokeDasharray="3 3"
              vectorEffect="non-scaling-stroke"
            />
            <circle cx={hovered[0]} cy={hovered[1]} r={4} fill="var(--paper)" stroke="var(--ink)" strokeWidth={1.6} vectorEffect="non-scaling-stroke" />
          </g>
        )}
      </svg>
      {hovered && value != null && (
        <div
          style={{
            position: 'absolute',
            top: 4,
            left: tipOnRight ? undefined : `calc(${tipLeftPct}% + 10px)`,
            right: tipOnRight ? `calc(${100 - tipLeftPct}% + 10px)` : undefined,
            padding: '4px 8px',
            background: 'var(--paper-1)',
            border: '1px solid var(--line)',
            borderRadius: 4,
            fontSize: 11,
            fontFamily: 'var(--font-mono)',
            fontFeatureSettings: '"tnum"',
            color: 'var(--ink)',
            pointerEvents: 'none',
            whiteSpace: 'nowrap',
            boxShadow: '0 1px 4px rgba(0,0,0,0.08)',
            zIndex: 2,
          }}
        >
          <div style={{ fontWeight: 500 }}>{fmt(value)}</div>
          {label && <div style={{ color: 'var(--mute)', fontSize: 10 }}>{label}</div>}
        </div>
      )}
      {/* Min/Max axis hints */}
      {pts.length > 1 && (
        <div style={{
          position: 'absolute', top: 0, right: 4, bottom: 0,
          display: 'flex', flexDirection: 'column', justifyContent: 'space-between',
          pointerEvents: 'none',
          fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"',
          fontSize: 9, color: 'var(--mute)', padding: '4px 0',
        }}>
          <span>{fmt(max)}</span>
          <span>{fmt(min)}</span>
        </div>
      )}
    </div>
  );
}

function defaultFormat(v: number): string {
  const abs = Math.abs(v);
  let body: string;
  if (abs >= 1e7) body = (v / 1e7).toFixed(2) + ' Cr';
  else if (abs >= 1e5) body = (v / 1e5).toFixed(2) + ' L';
  else if (abs >= 1e3) body = v.toLocaleString('en-IN', { maximumFractionDigits: 0 });
  else body = v.toFixed(2);
  return (v < 0 ? '-₹' : '₹') + body.replace('-', '');
}
