// useAnimatedNumber — smoothly interpolates a number from its previous
// value to the new target value over `durationMs`. Used by the dashboard
// stat tiles (Total P&L, Today's P&L) so the headline numbers count
// up/down instead of snapping when the 15s poll lands a new value.
//
// Uses an easeOutCubic curve so the animation slows down at the end —
// feels like a settling counter rather than a linear ramp. Cancels any
// in-flight animation when a new target arrives so rapid updates don't
// stack and overshoot.

import { useEffect, useRef, useState } from 'react';

function easeOutCubic(t: number): number {
  return 1 - Math.pow(1 - t, 3);
}

export function useAnimatedNumber(value: number, durationMs = 600): number {
  const [displayed, setDisplayed] = useState(value);
  const fromRef = useRef(value);
  const startRef = useRef<number | null>(null);
  const rafRef = useRef<number | null>(null);

  useEffect(() => {
    // First mount or no real change — snap so we don't flash 0 → value.
    if (Math.abs(displayed - value) < 0.01) {
      return;
    }
    fromRef.current = displayed;
    startRef.current = null;

    const tick = (ts: number) => {
      if (startRef.current === null) startRef.current = ts;
      const elapsed = ts - startRef.current;
      const t = Math.min(1, elapsed / durationMs);
      const eased = easeOutCubic(t);
      const next = fromRef.current + (value - fromRef.current) * eased;
      setDisplayed(next);
      if (t < 1) {
        rafRef.current = requestAnimationFrame(tick);
      }
    };
    rafRef.current = requestAnimationFrame(tick);
    return () => {
      if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
    };
    // displayed deliberately excluded — we read it via closure inside
    // tick(), and including it would restart the animation every frame.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value, durationMs]);

  return displayed;
}
