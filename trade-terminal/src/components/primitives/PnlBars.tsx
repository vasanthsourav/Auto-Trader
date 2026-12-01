// Daily P&L — bars from a zero baseline (2026-07-31).
//
// Replaces the calendar grid, which asked you to read 20+ rupee figures to find
// the shape of the month. A bar chart answers "how am I doing" pre-attentively:
// run of red, one outsized loss, whether winners and losers are the same size.
//
// Form: magnitude + polarity over time -> bars, diverging about zero. NOT a line
// (P&L per day is discrete, not continuous) and not a calendar heatmap (position
// then encodes weekday, which isn't the question).
//
// Colour: --chart-up / --chart-down, both run through the palette validator for
// each mode. Hue is never the only cue — a bar's side of the zero line and its
// signed tooltip value carry the meaning independently, which is what makes the
// pair safe for colour-vision deficiency.

import { useEffect, useMemo, useState } from 'react';

// LITERAL COLOURS, not tokens (2026-07-31) — the same technique that fixed
// LiveSignalQueue on 2026-07-20. This section renders blank when it depends on
// CSS variables in this subtree, so it does not depend on them. Positives are
// teal-shifted so the up/down pair separates under deuteranopia at deltaE 10.0
// rather than 8.0.
//
// Two full palettes, still LITERAL (2026-08-03). The no-CSS-variable property is
// what fixed the blank chart, so it is preserved exactly — this only stops dark
// mode from being painted in light-mode colours (the tooltip was rendering as a
// WHITE card on a dark panel, and the zero baseline was far too bright). Values
// are the validated pairs for each mode from globals.css: --chart-up /
// --chart-down / --chart-zero / --ink-3 / --card / --line-2.
const LIGHT = {
  up: '#0b8f80', down: '#be4238', zero: '#CBD5E1',
  mute: '#64748B', card: '#FFFFFF', line: '#E2E8F0',
  shadow: 'rgba(15,23,42,.30)',
};
const DARK = {
  up: '#0d968f', down: '#cc5844', zero: '#334155',
  mute: '#94A3B8', card: '#141C2B', line: '#2C3A4F',
  shadow: 'rgba(0,0,0,.60)',
};
type Palette = typeof LIGHT;

/** Track the active theme. Reads the [data-theme] the toggle stamps on <html>,
 *  falling back to the OS preference when nothing is stamped. */
function usePalette(): Palette {
  const read = () => {
    if (typeof document === 'undefined') return LIGHT;
    const t = document.documentElement.getAttribute('data-theme');
    if (t) return t === 'dark' ? DARK : LIGHT;
    return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? DARK : LIGHT;
  };
  const [pal, setPal] = useState<Palette>(read);
  useEffect(() => {
    const sync = () => setPal(read());
    const mo = new MutationObserver(sync);
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    const mq = window.matchMedia?.('(prefers-color-scheme: dark)');
    mq?.addEventListener?.('change', sync);
    return () => { mo.disconnect(); mq?.removeEventListener?.('change', sync); };
  }, []);
  return pal;
}

export interface PnlDay { date: string; pnl: number; trades?: number; wins?: number; losses?: number }

const inr = (n: number) => (n < 0 ? '−' : '+') + '₹' + Math.abs(Math.round(n)).toLocaleString('en-IN');
const compact = (n: number) => {
  const a = Math.abs(n);
  if (a >= 1e5) return (n / 1e5).toFixed(1).replace(/\.0$/, '') + 'L';
  if (a >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, '') + 'k';
  return String(Math.round(n));
};

export default function PnlBars({ data, height = 132, maxBars = 30 }: {
  data: PnlDay[]; height?: number; maxBars?: number;
}) {
  const c = usePalette();
  const [hover, setHover] = useState<number | null>(null);
  const rows = useMemo(() => data.slice(-maxBars), [data, maxBars]);

  const { scale, best, worst, net } = useMemo(() => {
    const vals = rows.map(r => r.pnl);
    const peak = Math.max(1, ...vals.map(Math.abs));
    return {
      scale: peak,
      best: Math.max(0, ...vals),
      worst: Math.min(0, ...vals),
      net: vals.reduce((a, b) => a + b, 0),
    };
  }, [rows]);

  if (!rows.length) {
    return <div style={{ fontSize: 12.5, color: c.mute, padding: '18px 2px' }}>
      No closed days yet.
    </div>;
  }

  const half = Math.floor(height / 2) - 6;   // usable half-height, with headroom

  return (
    <div>
      {/* headline row — the summary before the detail */}
      <div style={{
        display: 'flex', gap: 20, alignItems: 'baseline', flexWrap: 'wrap', marginBottom: 10,
      }}>
        <Fig label={`net · last ${rows.length}d`} value={inr(net)}
             tone={net >= 0 ? c.up : c.down} mute={c.mute} big />
        <Fig label="best day" value={inr(best)} tone={c.up} mute={c.mute} />
        <Fig label="worst day" value={inr(worst)} tone={c.down} mute={c.mute} />
      </div>

      {/* Plain flex divs, deliberately (2026-07-31). The first cut used an SVG
          with viewBox + preserveAspectRatio="none"; the element measured
          1548x215 in the DOM with tokens resolving, yet painted nothing — the
          coordinate mapping was the only unverifiable part left. Pixel-height
          divs remove that whole class of failure: if the box has size, you see
          it. Bars grow from a centre baseline, up for profit, down for loss. */}
      <div style={{ position: 'relative', width: '100%', height }}
           onMouseLeave={() => setHover(null)}>
        {/* zero baseline — the reference the chart is read against */}
        <div style={{
          position: 'absolute', left: 0, right: 0, top: half + 5, height: 1,
          background: c.zero,
        }} />
        <div style={{ position: 'absolute', inset: 0, display: 'flex',
                      alignItems: 'center', gap: 2 }}>
          {rows.map((r, i) => {
            const h = Math.max(2, Math.round((Math.abs(r.pnl) / scale) * half));
            const up = r.pnl >= 0;
            const on = hover === i;
            return (
              <div
                key={r.date}
                onMouseEnter={() => setHover(i)}
                style={{
                  flex: 1, minWidth: 0, height: '100%', position: 'relative',
                  cursor: 'default',
                }}
              >
                <div style={{
                  position: 'absolute', left: 0, right: 0,
                  height: h,
                  top: up ? half + 5 - h : half + 5,
                  background: up ? c.up : c.down,
                  borderRadius: up ? '3px 3px 0 0' : '0 0 3px 3px',
                  opacity: hover === null || on ? 1 : 0.4,
                  transition: 'opacity .12s ease',
                }} />
              </div>
            );
          })}
        </div>

        {hover !== null && (
          <Tooltip row={rows[hover]} idx={hover} total={rows.length} c={c} />
        )}
      </div>

      {/* only the ends are labelled — a date under every bar is noise */}
      <div style={{
        display: 'flex', justifyContent: 'space-between',
        fontSize: 10, color: c.mute, marginTop: 4,
        fontFamily: "'IBM Plex Mono','SF Mono',Menlo,monospace",
      }}>
        <span>{rows[0].date.slice(5)}</span>
        <span>{rows[rows.length - 1].date.slice(5)}</span>
      </div>
    </div>
  );
}

function Tooltip({ row, idx, total, c }: { row: PnlDay; idx: number; total: number; c: Palette }) {
  const left = (idx / total) * 100;
  const flip = left > 62;
  return (
    <div style={{
      position: 'absolute', top: 0,
      left: flip ? undefined : `${left}%`, right: flip ? `${100 - left}%` : undefined,
      transform: flip ? 'translateX(-6px)' : 'translateX(6px)',
      background: c.card, border: `1px solid ${c.line}`,
      borderRadius: 6, boxShadow: `0 8px 20px -12px ${c.shadow}`,
      padding: '6px 9px', pointerEvents: 'none', whiteSpace: 'nowrap', zIndex: 3,
    }}>
      <div style={{ fontSize: 10.5, color: c.mute, fontFamily: "'IBM Plex Mono','SF Mono',Menlo,monospace" }}>
        {row.date}
      </div>
      <div style={{
        fontSize: 13, fontWeight: 800, fontVariantNumeric: 'tabular-nums',
        color: row.pnl >= 0 ? c.up : c.down,
      }}>{inr(row.pnl)}</div>
      {row.trades != null && (
        <div style={{ fontSize: 10.5, color: c.mute }}>
          {row.trades} trade{row.trades === 1 ? '' : 's'}
          {row.wins != null && row.losses != null ? ` · ${row.wins}W ${row.losses}L` : ''}
        </div>
      )}
    </div>
  );
}

function Fig({ label, value, tone, mute, big }: {
  label: string; value: string; tone: string; mute: string; big?: boolean;
}) {
  return (
    <div>
      <div style={{
        fontSize: big ? 21 : 14, fontWeight: 800, color: tone,
        fontVariantNumeric: 'tabular-nums', lineHeight: 1.15,
        fontFamily: "'IBM Plex Mono','SF Mono',Menlo,monospace",
      }}>{value}</div>
      <div style={{ fontSize: 10, color: mute, marginTop: 1 }}>{label}</div>
    </div>
  );
}

export { compact };
