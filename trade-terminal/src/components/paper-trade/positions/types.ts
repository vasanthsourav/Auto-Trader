// Shared row shapes for the paper-desk positions panel. Extracted from
// OpenPositionsPanel.tsx (2026-07-24 file split); shapes unchanged.

export type Tab = 'fno' | 'spreads' | 'equity' | 'closed';

// Credit-spread rows from /api/spreads — the sleeve built for the 90%
// goal was invisible in the dashboard until 2026-07-03.
export interface SpreadRow {
  id: number;
  underlying: string;
  type: string;             // bull_put | bear_call | iron_condor
  expiry?: string;
  lots: number;
  lot_size?: number;
  credit: number;
  max_loss?: number;
  max_profit?: number;
  unrealised?: number;      // open rows
  pnl?: number;             // closed rows
  exit_reason?: string;
  legsText?: string;        // e.g. "SELL 23800 PE / BUY 23700 PE"
  breakevens?: string;
  entry_time?: string;
  exit_time?: string;
}

export interface FnoPosition {
  // /api/positions response shape — keys match what `_row_to_position`
  // emits in app/repositories/positions.py. The same endpoint also
  // returns today's CLOSED trades with `status: "CLOSED"` and qty=0;
  // those get split into the Closed tab below.
  id?: string | number;
  symbol: string;
  // Human contract name (e.g. "CRUDEOIL 7050 CE") resolved from ScripMaster;
  // `symbol` stays the raw <token>_<exch> for close/monitor calls.
  displaySymbol?: string;
  exchange?: string;
  qty: number;
  // Per-contract lot size from the signal (e.g. NIFTY=65). Lets the
  // UI display "N lots × lotSize" beside raw qty. May be null on
  // legacy rows pre-2026-05-25.
  lotSize?: number | null;
  lots?: number | null;
  side?: string;          // BUY | SELL
  entry?: number;
  ltp?: number;
  unrealised?: number;
  product?: string;
  entryTime?: string;
  strategy_id?: number | null;
  sl?: number;
  target?: number;
  trailSL?: number;
  trailActive?: boolean;
  peakLTP?: number;
  trailTargetActive?: boolean;
  ltp_source?: 'live' | 'intrinsic' | 'stale';
  // Closed-trade fields (only present when status==='CLOSED')
  status?: string;        // 'OPEN' | 'CLOSED'
  openQty?: number;       // original qty before close
  exitPrice?: number;
  exitTime?: string;
  exitReason?: string;
  realised?: number;
  pnl?: number;
}

export interface EquityHolding {
  id: number;
  symbol: string;
  exchange: string;
  qty: number;
  avg_price?: number;
  ltp?: number;
  curr_value?: number;
  invested?: number;
  pnl?: number;
  pnl_pct?: number;
  product: string;
  t1_qty?: number;
}

export interface ClosedTrade {
  // Today's closed trades — same /api/positions endpoint, filtered to
  // rows where status==='CLOSED'. The backend uses `_todays_closed`
  // which queries WHERE DATE(exit_time) = today_ist, so this list is
  // implicitly today-only (matches the desk's session window).
  id: string | number;
  symbol: string;
  displaySymbol?: string;
  exchange?: string;
  product?: string;
  side: string;            // BUY | SELL (entry side)
  qty: number;             // original entry qty (openQty in API)
  lotSize?: number | null;
  lots?: number | null;
  entry: number;
  exitPrice: number;
  entryTime?: string;
  exitTime?: string;
  exitReason?: string;     // SL_HIT | TARGET_HIT | TRAIL_HIT | KILL_ALL | MANUAL_EXIT | ...
  pnl: number;
}
