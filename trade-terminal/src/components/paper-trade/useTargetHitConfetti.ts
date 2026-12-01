// useTargetHitConfetti — polls /api/positions every 5s, snapshots which
// closed-trade ids have been seen, and fires a confetti burst when a
// NEW close shows up with exitReason='TARGET_HIT'.
//
// SL hits and manual closes don't trigger confetti — celebration is
// only for the trader hitting their target. First poll seeds the
// snapshot silently so existing closes don't replay confetti on mount.

import { useEffect, useRef } from 'react';
import { itb } from '../../lib/itbApi';
import { fireConfetti } from '../primitives/Confetti';

interface PositionLite {
  id?: string | number;
  symbol: string;
  status?: string;
  exitReason?: string;
  exitTime?: string;
  pnl?: number;
  realised?: number;
}

interface ApiResp { positions: PositionLite[] }

const TARGET_HIT_REASONS = new Set([
  'TARGET_HIT', 'TARGET', 'TRAIL_TARGET_HIT', 'TRAIL_TARGET',
]);

function keyFor(p: PositionLite): string {
  return String(p.id ?? `${p.symbol}-${p.exitTime ?? ''}`);
}

export function useTargetHitConfetti(): void {
  // Snapshot of which closed-trade keys we've already celebrated.
  // null = uninitialised; first successful tick fills it without
  // firing so existing closed trades don't replay.
  const seen = useRef<Set<string> | null>(null);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setInterval> | null = null;

    async function tick() {
      if (document.hidden) return;
      try {
        const resp = await itb.get<ApiResp>('/api/positions');
        if (cancelled) return;
        const closedToday = (resp.positions ?? []).filter(p => p.status === 'CLOSED');
        const keys = new Set(closedToday.map(keyFor));

        if (seen.current == null) {
          seen.current = keys;
          return;
        }

        for (const p of closedToday) {
          const k = keyFor(p);
          if (seen.current.has(k)) continue;
          const reason = (p.exitReason ?? '').toUpperCase();
          const pnl = p.realised ?? p.pnl ?? 0;
          if (TARGET_HIT_REASONS.has(reason) && pnl > 0) {
            // Origin slightly offset per fire so multiple bursts don't
            // overlap perfectly — gives a wider spread.
            const origin = 0.3 + Math.random() * 0.4;
            fireConfetti(origin);
          }
        }

        seen.current = keys;
      } catch {
        // Network hiccups — silent; next tick retries.
      }
    }

    tick();
    timer = setInterval(tick, 5000);

    const onVis = () => { if (!document.hidden) tick(); };
    document.addEventListener('visibilitychange', onVis);
    return () => {
      cancelled = true;
      if (timer) clearInterval(timer);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, []);
}
