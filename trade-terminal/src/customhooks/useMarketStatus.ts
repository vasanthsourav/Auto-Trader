import { useEffect, useState } from 'react';

export type MarketState = 'pre' | 'open' | 'closed';

export interface ExchangeStatus {
  name: string;
  state: MarketState;
  label: string;    // e.g. "NSE open", "NYSE pre-mkt", "MCX closed"
}

// Samco backend has no GetMarketStatus query (confirmed against samco-web-react). Derive from IST/ET clock + published exchange hours.
// NSE / BSE: 09:15–15:30 IST Mon–Fri. Pre-market 09:00–09:15.
// MCX: 09:00–23:30 IST Mon–Fri.
// NYSE: 09:30–16:00 ET (13:30–20:00 UTC) Mon–Fri. Pre-market 04:00–09:30 ET.
function inRange(mins: number, start: number, end: number) { return mins >= start && mins < end; }

function indiaStatus(open: number, close: number, preOpen?: number): MarketState {
  const now = new Date();
  const ist = new Date(now.toLocaleString('en-US', { timeZone: 'Asia/Kolkata' }));
  const dow = ist.getDay();
  if (dow === 0 || dow === 6) return 'closed';
  const mins = ist.getHours() * 60 + ist.getMinutes();
  if (preOpen !== undefined && inRange(mins, preOpen, open)) return 'pre';
  if (inRange(mins, open, close)) return 'open';
  return 'closed';
}

function nyseStatus(): MarketState {
  const now = new Date();
  const et = new Date(now.toLocaleString('en-US', { timeZone: 'America/New_York' }));
  const dow = et.getDay();
  if (dow === 0 || dow === 6) return 'closed';
  const mins = et.getHours() * 60 + et.getMinutes();
  if (inRange(mins, 4 * 60, 9 * 60 + 30)) return 'pre';
  if (inRange(mins, 9 * 60 + 30, 16 * 60)) return 'open';
  return 'closed';
}

function compute(): ExchangeStatus[] {
  const nse = indiaStatus(9 * 60 + 15, 15 * 60 + 30, 9 * 60);
  const mcx = indiaStatus(9 * 60, 23 * 60 + 30);
  const nyse = nyseStatus();
  const lab = (n: string, s: MarketState) => `${n} ${s === 'open' ? 'open' : s === 'pre' ? 'pre-mkt' : 'closed'}`;
  return [
    { name: 'NSE',  state: nse,  label: lab('NSE',  nse)  },
    { name: 'MCX',  state: mcx,  label: lab('MCX',  mcx)  },
    { name: 'NYSE', state: nyse, label: lab('NYSE', nyse) },
  ];
}

export function useMarketStatus(): ExchangeStatus[] {
  const [status, setStatus] = useState<ExchangeStatus[]>(() => compute());
  useEffect(() => {
    const id = setInterval(() => setStatus(compute()), 30_000);
    return () => clearInterval(id);
  }, []);
  return status;
}
