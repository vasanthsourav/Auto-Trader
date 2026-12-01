export interface PTStrategy {
  id: string;
  name: string;
  status: 'live' | 'paper' | 'paused';
  type: string;
  desc: string;
  since: string;
  capital: number;
  pnl: number;
  // null when the strategy has no trustworthy capital base to divide by.
  // Rendering a percentage against a made-up denominator is worse than
  // rendering nothing — see mapStrategy() in usePaperTradeData.ts.
  pnlPct: number | null;
  todayPnl: number;
  winRate: number;
  totalTrades: number;
  won: number;
  lost: number;
  sharpe: number;
  maxDD: number;
  cagr: number;
  // Allocation budget — surfaced as an editable pill on the card. Mode
  // tells the auto-trader how to size positions; in `fixed_rupee` mode
  // the trade qty is floor(remaining / per_lot_cost) instead of the
  // signal's default lot size. Other modes keep legacy single-lot
  // behaviour. See app/services/entry.py § 3.5 + allocation.py.
  allocationMode?: 'fixed_rupee' | 'percent' | 'equal_weight' | 'percent_corpus';
  allocationValue?: number;
  // Total deployment cap for the strategy (₹). Distinct from
  // allocationValue (which is per-trade in fixed_rupee mode). Auto-
  // trader refuses entries when (open positions cost + this trade)
  // would exceed totalBudgetInr. null = no cap.
  totalBudgetInr?: number | null;
  stocks: string[];
  forwardTest: {
    active: boolean;
    since: string | null;
    signals: number;
    executed: number;
    pendingSignal: string | null;
  };
}

export interface PTExecution {
  id: string;
  strategy: string;
  sym: string;
  side: 'BUY' | 'SELL';
  qty: number;
  px: number;
  time: string;
  date: string;
  pnl: number;
  status: string;
}

export interface PTNewsItem {
  title: string;
  source: string;
  time: string;
  sentiment: number;
  sentLabel: 'Bullish' | 'Bearish' | 'Neutral';
  stocks: string[];
  strategies: string[];
}

export interface PTIndex {
  sym: string;
  px: number;
  ch: number;
  pct: number;
}

export interface PTTrade {
  id: string;
  date: string;
  time: string;
  sym: string;
  side: 'BUY' | 'SELL';
  qty: number;
  entry: number;
  exit: number | null;
  pnl: number;
  status: 'open' | 'closed';
}

export interface PTSignal {
  id: string;
  date: string;
  time: string;
  firedAt?: string;  // raw ISO from API so the UI can derive "Xm ago";
                     // optional because mock PT_FORWARD_SIGNALS entries
                     // (legacy demo data) predate this field.
  signal: string;
  action: string;
  result: string;
}

// Deterministic synthetic series generator (mirrors design's genSeries)
export function genSeries(seed: number, n = 60, base = 100, vol = 0.02): number[] {
  let s = seed;
  const rand = () => { s = (s * 9301 + 49297) % 233280; return s / 233280; };
  const out: number[] = []; let px = base;
  for (let i = 0; i < n; i++) {
    const drift = (rand() - 0.48) * vol * px;
    px = Math.max(base * 0.6, px + drift);
    out.push(px);
  }
  return out;
}
