// useLiveTradeNotifications — fires a macOS/desktop notification when a REAL
// order lands on the user's Samco account (the live sleeve's own ledger).
// Deliberately SEPARATE from useTradeNotifications (which watches the paper
// book): the user asked for desktop alerts on REAL trades only, never paper.
//
// Always-on (real money is worth interrupting for): it requests notification
// permission once, then polls /api/live-sleeve/orders every 10s and alerts on
// each new successfully-placed order. Runs regardless of the Paper/Live VIEW
// so a real fill pings even while the user is looking at the paper book.

import { useEffect, useRef } from 'react';
import { itb } from '../../lib/itbApi';

interface LiveOrder {
  placed_at: string; display: string | null; sym: string; side: string;
  qty: number; ord_num: string | null; status: string | null;
  fill_price: number | null; ok: number;
}
interface OrdersResp { orders: LiveOrder[] }

function notify(title: string, body: string, tag: string): void {
  try {
    new Notification(title, { body, tag, icon: '/favicon.svg' });
  } catch { /* Safari/iframe can throw — ignore */ }
}

export function useLiveTradeNotifications(): void {
  // Seed lazily: the first successful poll records existing order numbers so we
  // never replay history — only NEW real orders after mount fire an alert.
  const seen = useRef<Set<string> | null>(null);

  useEffect(() => {
    if (typeof window === 'undefined' || !('Notification' in window)) return;
    if (Notification.permission === 'default') {
      Notification.requestPermission().catch(() => {});
    }

    let cancelled = false;
    let timer: ReturnType<typeof setInterval> | null = null;

    async function tick() {
      if (Notification.permission !== 'granted') return;
      try {
        const r = await itb.get<OrdersResp>('/api/live-sleeve/orders?limit=30');
        if (cancelled) return;
        const placed = (r.orders ?? []).filter(o => o.ok && (o.ord_num || o.status));
        const next = new Set(placed.map(o => String(o.ord_num ?? `${o.sym}-${o.placed_at}`)));

        if (seen.current == null) { seen.current = next; return; }  // seed silently

        for (const o of placed) {
          const k = String(o.ord_num ?? `${o.sym}-${o.placed_at}`);
          if (!seen.current.has(k)) {
            const px = o.fill_price ? ` @ ₹${o.fill_price}` : '';
            notify(
              `🔴 REAL trade executed · ${o.display || o.sym}`,
              `${o.side} ${o.qty}${px}${o.status ? ' · ' + o.status : ''} — live money`,
              `live:${k}`,
            );
          }
        }
        seen.current = next;
      } catch { /* network blip — retry next tick */ }
    }

    tick();
    timer = setInterval(tick, 10_000);
    return () => { cancelled = true; if (timer) clearInterval(timer); };
  }, []);
}
