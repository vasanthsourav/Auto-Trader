import { useEffect, useMemo, useState } from 'react';
import { itbFetch } from '../lib/itbApi';

// Index ids as the backend (Samco Trade API) knows them.
export const DEFAULT_INDEX_SYMS = ['-21', '-22', '-101', '-29', '-26'];

const INDEX_LABELS: Record<string, string> = {
  '-21': 'NIFTY 50',
  '-22': 'BANKNIFTY',
  '-101': 'SENSEX',
  '-29': 'FINNIFTY',
  '-23': 'MIDCPNIFTY',
  '-26': 'INDIA VIX',
};

export interface LiveIndex {
  sym: string;
  sn: string;
  ltp: string;
  chg: string;
  chgp: string;
  exc?: string;
}

const POLL_MS = 5000;

/** Index ticker: polls the backend's batch quote every 5 s while signed in.
 *  The browser never calls the broker directly. */
export function useLiveIndices(
  symL: string[] = DEFAULT_INDEX_SYMS,
  enabledRest: boolean = true,
) {
  const seeded = useMemo<LiveIndex[]>(
    () => symL.map(sym => ({ sym, sn: INDEX_LABELS[sym] || sym, ltp: '—', chg: '0', chgp: '0' })),
    [symL.join(',')],
  );
  const [rows, setRows] = useState<LiveIndex[]>(seeded);

  useEffect(() => { setRows(seeded); }, [seeded]);

  useEffect(() => {
    if (!enabledRest) return;
    let cancelled = false;
    const load = () => {
      itbFetch<{ success: boolean; quotes: any[] }>(
        `/api/samco3/quotes?symbols=${encodeURIComponent(symL.join(','))}`,
      )
        .then(d => {
          if (cancelled || !d?.success) return;
          const byTok: Record<string, any> = Object.fromEntries((d.quotes || []).map(q => [String(q.token), q]));
          setRows(symL.map(sym => {
            const q = byTok[sym];
            return q
              ? { sym, sn: INDEX_LABELS[sym] || q.symbol || sym, ltp: String(q.ltp ?? '—'),
                  chg: String(q.change ?? 0), chgp: String(q.changePct ?? 0), exc: 'INDEX' }
              : { sym, sn: INDEX_LABELS[sym] || sym, ltp: '—', chg: '0', chgp: '0' };
          }));
        })
        .catch(() => { /* signed out or broker not connected: keep the labels */ });
    };
    load();
    const t = setInterval(load, POLL_MS);
    return () => { cancelled = true; clearInterval(t); };
  }, [enabledRest, symL.join(',')]);

  return rows;
}
