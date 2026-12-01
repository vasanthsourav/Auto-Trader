// useTradeNotifications — fires desktop notifications when the auto-trader
import { userKey } from '../../lib/userStorage';
// opens a new position or when an existing one closes (SL / target / trail
// / manual). Snapshots /api/positions every 5 s; diffs by stable id; the
// first poll seeds the snapshot silently so existing positions don't all
// fire on first paint.
//
// User opt-in flow:
//   1. Toggle stored in localStorage (`samco:notify:trades` = "on" | "off").
//   2. When the user flips it on, we call Notification.requestPermission().
//      If denied or unsupported, the hook is a no-op but the toggle
//      reports the denied state so the user sees why.
//   3. The poll only runs when the toggle is on AND permission is granted.

import { useCallback, useEffect, useRef, useState } from 'react';
import { itb } from '../../lib/itbApi';

// A FUNCTION, not a const (2026-08-03): userKey() must be evaluated at CALL
// time. As a module-level constant it resolved once at import, so switching
// accounts without a full page reload would keep writing the old account's key.
const STORAGE_KEY = () => userKey('samco:notify:trades');

interface PositionLite {
  id?: string | number;
  symbol: string;
  side?: string;
  qty: number;
  entry?: number;
  ltp?: number;
  unrealised?: number;
  exitPrice?: number;
  exitReason?: string;
  realised?: number;
  pnl?: number;
  exitTime?: string;
  status?: string;
  openQty?: number;
}

interface ApiResp { positions: PositionLite[] }

type PermissionState = 'default' | 'granted' | 'denied' | 'unsupported';

function readPermission(): PermissionState {
  if (typeof window === 'undefined' || !('Notification' in window)) return 'unsupported';
  return Notification.permission as PermissionState;
}

function fmtCcy(n: number): string {
  const sign = n > 0 ? '+' : '';
  return `${sign}₹${Math.round(n).toLocaleString('en-IN')}`;
}

function keyFor(p: PositionLite): string {
  // paper_positions.id is the most stable identity. Fall back to a
  // symbol+entryTime composite if the id ever goes missing (closed
  // rows synthesise an id but the symbol+exitTime is unique too).
  return String(p.id ?? `${p.symbol}-${p.exitTime ?? p.entry ?? ''}`);
}

function notify(title: string, body: string, tag: string): void {
  // tag dedupes repeat notifications for the same event if the user
  // somehow re-opens the dashboard within the OS notification window.
  try {
    new Notification(title, { body, tag, icon: '/favicon.svg' });
  } catch {
    // Safari sometimes throws inside iframes/IDEs; fail silently.
  }
}

export function useTradeNotifications(): {
  enabled: boolean;
  permission: PermissionState;
  toggle: () => Promise<void>;
} {
  const [permission, setPermission] = useState<PermissionState>(readPermission);
  const [enabled, setEnabled] = useState<boolean>(() => {
    if (typeof window === 'undefined') return false;
    return localStorage.getItem(STORAGE_KEY()) === 'on';
  });

  // Snapshot of open + closed keys we've already seen. Initialised to
  // null so the first successful poll seeds it without firing — we only
  // want NEW events after the user enables the feature.
  const seenOpen = useRef<Set<string> | null>(null);
  const seenClosed = useRef<Set<string> | null>(null);

  const toggle = useCallback(async () => {
    if (permission === 'unsupported') return;
    if (!enabled) {
      // Turning on: request permission if we don't already have it.
      let perm: PermissionState = permission;
      if (perm !== 'granted') {
        perm = (await Notification.requestPermission()) as PermissionState;
        setPermission(perm);
        if (perm !== 'granted') {
          // User denied → don't store enabled=on so the toggle
          // reflects reality on next load.
          return;
        }
      }
      localStorage.setItem(STORAGE_KEY(), 'on');
      setEnabled(true);
      // Reset snapshot so the next poll re-seeds; user has explicitly
      // asked to start watching now, so don't replay history.
      seenOpen.current = null;
      seenClosed.current = null;
    } else {
      localStorage.setItem(STORAGE_KEY(), 'off');
      setEnabled(false);
    }
  }, [enabled, permission]);

  useEffect(() => {
    if (!enabled || permission !== 'granted') return;

    let cancelled = false;
    let timer: ReturnType<typeof setInterval> | null = null;

    async function tick() {
      if (document.hidden) return;
      try {
        const resp = await itb.get<ApiResp>('/api/positions');
        if (cancelled) return;
        const rows = resp.positions ?? [];
        const openRows = rows.filter(r => r.status !== 'CLOSED' && Math.abs(r.qty ?? 0) > 0);
        const closedRows = rows.filter(r => r.status === 'CLOSED');

        const nextOpen = new Set(openRows.map(keyFor));
        const nextClosed = new Set(closedRows.map(keyFor));

        // First successful tick: just seed the baseline so we don't
        // flood the user with notifications for existing positions.
        if (seenOpen.current == null || seenClosed.current == null) {
          seenOpen.current = nextOpen;
          seenClosed.current = nextClosed;
          return;
        }

        // New opens = keys in nextOpen not in seenOpen.
        for (const r of openRows) {
          const k = keyFor(r);
          if (!seenOpen.current.has(k)) {
            const side = r.side ?? '';
            const qty = r.qty ?? 0;
            const entry = r.entry ?? r.ltp ?? 0;
            notify(
              `Trade fired · ${r.symbol}`,
              `${side} ${qty} @ ₹${entry.toFixed(2)}`,
              `open:${k}`,
            );
          }
        }

        // New closes = keys in nextClosed not in seenClosed.
        for (const r of closedRows) {
          const k = keyFor(r);
          if (!seenClosed.current.has(k)) {
            const pnl = r.realised ?? r.pnl ?? 0;
            const reason = (r.exitReason ?? 'EXIT').replace(/_/g, ' ');
            notify(
              `Position closed · ${r.symbol}`,
              `${fmtCcy(pnl)} · ${reason}`,
              `close:${k}`,
            );
          }
        }

        seenOpen.current = nextOpen;
        seenClosed.current = nextClosed;
      } catch {
        // Network blips are expected — drop and let the next tick retry.
      }
    }

    // Run once immediately to seed, then every 5s. Lower than the
    // OpenPositionsPanel's 2s poll so we don't double-up Samco quote
    // pressure; 5s is fast enough that exit-reason / new-fire
    // notifications still feel real-time.
    tick();
    timer = setInterval(tick, 5000);

    const onVis = () => { if (!document.hidden) tick(); };
    document.addEventListener('visibilitychange', onVis);
    return () => {
      cancelled = true;
      if (timer) clearInterval(timer);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [enabled, permission]);

  return { enabled, permission, toggle };
}
