// Ticker — a number that MOVES to its new value (2026-07-31).
//
// The complaint this fixes: values were "hide and seek" — they snapped from one
// figure to another with nothing in between, so you couldn't tell a tick from a
// re-render, or which way it went without reading the digits.
//
// A trading terminal solves this with two cues, and both are motion:
//   • the value EASES to its target, so a change is visible as movement
//   • the direction flashes briefly — up or down — so you catch it peripherally
//
// Digits use tabular figures so the number never reflows while counting, which
// is what makes rapid updates read as a settling counter rather than a jitter.

import { useEffect, useRef, useState } from 'react';
import { useAnimatedNumber } from './useAnimatedNumber';

export default function Ticker({
  value,
  format,
  durationMs = 420,
  flash = true,
  colorBySign = false,
  style,
}: {
  value: number;
  format: (n: number) => string;
  durationMs?: number;
  flash?: boolean;
  /** Colour the value by its own sign (P&L). Off for prices, which are neutral. */
  colorBySign?: boolean;
  style?: React.CSSProperties;
}) {
  const shown = useAnimatedNumber(value, durationMs);
  const prev = useRef(value);
  const [dir, setDir] = useState<'up' | 'down' | null>(null);

  useEffect(() => {
    if (!flash) return;
    const d = value - prev.current;
    prev.current = value;
    if (Math.abs(d) < 0.005) return;
    setDir(d > 0 ? 'up' : 'down');
    // Long enough to notice, short enough not to smear into the next tick.
    const t = setTimeout(() => setDir(null), 550);
    return () => clearTimeout(t);
  }, [value, flash]);

  const base = colorBySign
    ? (value >= 0 ? 'var(--up)' : 'var(--down)')
    : 'inherit';
  const tone = dir === 'up' ? 'var(--up)' : dir === 'down' ? 'var(--down)' : base;

  return (
    <span
      style={{
        fontVariantNumeric: 'tabular-nums',
        color: tone,
        transition: 'color .25s ease',
        ...style,
      }}
    >
      {format(shown)}
      {dir && (
        <span
          aria-hidden
          style={{
            marginLeft: 4, fontSize: '0.75em', opacity: 0.85,
            color: dir === 'up' ? 'var(--up)' : 'var(--down)',
          }}
        >
          {dir === 'up' ? '▲' : '▼'}
        </span>
      )}
    </span>
  );
}
