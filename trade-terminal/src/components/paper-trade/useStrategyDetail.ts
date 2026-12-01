// Strategy drill-down data — fans out to /api/strategies/{id}/{stats,equity-curve,
// trades,positions,signals} in parallel, then shapes into the UI types in data.ts.

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import type { PTStrategy, PTTrade, PTSignal } from './data';

// ───── API shapes ─────

interface ApiStrategy {
  id: number; name: string; description: string; type: string; segment: string;
  status: string; current_capital: number; realised_pnl: number; unrealised_pnl: number;
  max_drawdown_pct: number; created_at: string;
}
interface ApiStats {
  total_pnl: number;
  // Backend returns null when the strategy has no envelope (no trades
  // yet / current_capital=0). All callers must null-coalesce before
  // formatting.
  total_pnl_pct: number | null;
  wins: number; losses: number; trade_count: number;
  win_rate_pct: number;
  max_drawdown_pct: number | null;
  cagr_pct: number | null; sharpe: number | null;
  open_positions: number;
  signal_decisions?: Record<string, number>;
}
interface ApiEquityPoint { date: string; daily_pnl: number; cumulative_pnl: number; equity: number }
interface ApiTrade {
  id: number; symbol: string; side: 'BUY' | 'SELL';
  qty: number; entry_price: number; exit_price: number | null;
  entry_time: string; exit_time: string | null; pnl: number; exit_reason?: string;
}
interface ApiPosition {
  id: number; symbol: string; side: 'BUY' | 'SELL';
  qty: number; entry_price: number; ltp?: number; unrealised_pnl?: number;
  entry_time?: string;
}
interface ApiSignal {
  id: number; signal_id: number | null; symbol: string; side: string;
  conviction_pct: number; decision: string; reason_code: string; reason_text: string;
  resulting_trade_id: number | null; fired_at: string;
}

// ───── Output ─────

export interface StrategyDetailData {
  strategy: PTStrategy;
  equityCurve: number[];
  equityLabels: string[];
  dailyPnL: Array<{ date: string; pnl: number; trades: number }>;
  trades: PTTrade[];      // closed trades
  openPositions: PTTrade[];
  signals: PTSignal[];
  signalStats: { total: number; executed: number; skipped: number; pendingSignal: string | null };
}

// ───── Helpers ─────

function mapStatus(api: string): PTStrategy['status'] {
  if (api === 'active') return 'live';
  if (api === 'paused') return 'paused';
  return 'paper';
}

function fmtClock(iso: string | null): { date: string; time: string } {
  if (!iso) return { date: '—', time: '' };
  const d = new Date(iso);
  if (isNaN(d.getTime())) return { date: iso, time: '' };
  return {
    date: d.toLocaleDateString('en-IN', { day: '2-digit', month: 'short' }),
    time: d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: false }),
  };
}

function segmentLabel(seg: string): string {
  const s = (seg || '').toUpperCase();
  if (s === 'FNO') return 'Options';
  if (s === 'MCX') return 'Commodity';
  if (s === 'CDS') return 'Currency';
  if (s === 'ETF') return 'ETF';
  return 'Equity';
}

function mapTrade(t: ApiTrade): PTTrade {
  const { date, time } = fmtClock(t.exit_time || t.entry_time);
  return {
    id: `T-${t.id}`,
    date, time,
    sym: t.symbol,
    side: t.side,
    qty: t.qty,
    entry: t.entry_price,
    exit: t.exit_price,
    pnl: t.pnl,
    status: t.exit_time ? 'closed' : 'open',
  };
}

function mapPosition(p: ApiPosition): PTTrade {
  const { date, time } = fmtClock(p.entry_time || null);
  return {
    id: `P-${p.id}`,
    date, time,
    sym: p.symbol,
    side: p.side,
    qty: p.qty,
    entry: p.entry_price,
    exit: null,
    pnl: p.unrealised_pnl ?? 0,
    status: 'open',
  };
}

function mapSignal(s: ApiSignal): PTSignal {
  const { date, time } = fmtClock(s.fired_at);
  const result = s.resulting_trade_id != null
    ? `Trade #${s.resulting_trade_id}`
    : s.reason_text || s.reason_code || s.decision;
  return {
    id: `S-${s.id}`,
    date, time, firedAt: s.fired_at,
    signal: `${s.symbol} ${s.side}`.trim(),
    action: `${s.decision} · ${s.conviction_pct.toFixed(1)}%`,
    result,
  };
}

function buildStrategy(st: ApiStrategy, stats: ApiStats): PTStrategy {
  return {
    id: `s${st.id}`,
    name: st.name,
    status: mapStatus(st.status),
    type: segmentLabel(st.segment),
    desc: st.description || '',
    since: st.created_at?.slice(0, 10) || '',
    capital: st.current_capital,
    pnl: stats.total_pnl,
    // total_pnl_pct comes back NULL from /api/strategies/{id}/stats when there
    // is no capital envelope — the backend deliberately refuses to invent a
    // denominator (strategy_stats: `if envelope > 0 else None`). Coercing that
    // to 0 threw the honesty away and rendered "0.00%" for a book that is
    // deeply negative, so the null is now carried through and the card shows
    // "—". See the -42,137,004% card, which was this same mistake with `|| 1`.
    pnlPct: stats.total_pnl_pct == null ? null : +stats.total_pnl_pct.toFixed(2),
    todayPnl: 0,
    winRate: Math.round(stats.win_rate_pct ?? 0),
    totalTrades: stats.trade_count ?? 0,
    won: stats.wins ?? 0,
    lost: stats.losses ?? 0,
    sharpe: +(stats.sharpe ?? 0).toFixed(2),
    maxDD: -(+((stats.max_drawdown_pct ?? 0).toFixed(2))),
    cagr: +(stats.cagr_pct ?? 0).toFixed(2),
    stocks: [],
    forwardTest: {
      active: st.status === 'active',
      since: st.created_at?.slice(0, 10) || null,
      signals: 0, executed: 0, pendingSignal: null,
    },
  };
}

// ───── Hook ─────

export type SignalFilter = 'all' | 'executed' | 'skipped' | 'pending';

export interface StrategyDetailState {
  loading: boolean;
  error: string | null;
  data: StrategyDetailData | null;
  refresh: () => void;
  signalFilter: SignalFilter;
  setSignalFilter: (f: SignalFilter) => void;
}

export function useStrategyDetail(uiId: string | null): StrategyDetailState {
  const [data, setData] = useState<StrategyDetailData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const [signalFilter, setSignalFilter] = useState<SignalFilter>('all');

  useEffect(() => {
    if (!uiId) { setData(null); setLoading(false); return; }
    const numeric = uiId.startsWith('s') ? uiId.slice(1) : uiId;
    let cancelled = false;
    setLoading(true);
    setError(null);

    // When the user drills into a bucket we ask the backend for that
    // bucket specifically — 4770 skipped vs 1 executed means the lone
    // executed signal is well past the recency window otherwise.
    const sigQuery = signalFilter === 'all'
      ? `limit=20`
      : `decision=${signalFilter}&limit=100`;

    type Get = ReturnType<typeof itb.get>;
    Promise.all<Get>([
      itb.get(`/api/strategies/${numeric}`),
      itb.get(`/api/strategies/${numeric}/stats`),
      itb.get(`/api/strategies/${numeric}/equity-curve`),
      itb.get(`/api/strategies/${numeric}/trades?limit=100`),
      itb.get(`/api/strategies/${numeric}/positions`),
      itb.get(`/api/strategies/${numeric}/signals?${sigQuery}`),
    ])
      .then((results) => {
        if (cancelled) return;
        const [stRes, statsRes, eqRes, tradesRes, posRes, sigRes] = results as [
          { strategy: ApiStrategy }, { stats: ApiStats },
          { points: ApiEquityPoint[] }, { trades: ApiTrade[] },
          { positions: ApiPosition[] }, { signals: ApiSignal[] },
        ];
        const built = buildStrategy(stRes.strategy, statsRes.stats);
        const signals = (sigRes.signals ?? []).map(mapSignal);
        const decisions = statsRes.stats.signal_decisions ?? {};
        const total = Object.values(decisions).reduce((a, b) => a + b, 0);
        // Count executed by its actual decision bucket — NOT (total -
        // skipped), which silently rolls "rejected" and "pending" into
        // "executed" and produces a phantom 1 when only RMS-rejected
        // signals exist. Skipped tile counts everything that didn't
        // result in a fill so the three buckets still sum to total.
        const executed = decisions.executed ?? 0;
        const pending = sigRes.signals?.find(s => s.decision === 'pending');

        built.forwardTest.signals = total;
        built.forwardTest.executed = executed;
        built.forwardTest.pendingSignal = pending ? `${pending.symbol} ${pending.side}` : null;

        setData({
          strategy: built,
          equityCurve: (eqRes.points ?? []).map(p => p.equity),
          equityLabels: (eqRes.points ?? []).map(p => p.date),
          dailyPnL: (eqRes.points ?? []).map(p => ({ date: p.date, pnl: p.daily_pnl, trades: 0 })),
          trades: (tradesRes.trades ?? []).map(mapTrade),
          openPositions: (posRes.positions ?? []).map(mapPosition),
          signals,
          signalStats: {
            total,
            executed,
            skipped: total - executed,
            pendingSignal: built.forwardTest.pendingSignal,
          },
        });
      })
      .catch((e: Error) => !cancelled && setError(e.message || 'Failed to load strategy'))
      .finally(() => !cancelled && setLoading(false));

    return () => { cancelled = true; };
  }, [uiId, tick, signalFilter]);

  // Visibility-aware polling — while the strategy is live, refetch every
  // 15 s so the Signal log stays current without a manual refresh. We
  // skip the poll if the tab is hidden to avoid burning the Samco quote
  // quota; when the user comes back the next tick repopulates within
  // 15 s. When the strategy is stopped, no polling — the log is
  // genuinely static until the user resumes.
  useEffect(() => {
    if (!uiId || !data) return;
    if (data.strategy.status !== 'live') return;
    let id: ReturnType<typeof setInterval> | null = null;
    const start = () => {
      if (id != null) return;
      id = setInterval(() => {
        if (!document.hidden) setTick(t => t + 1);
      }, 15000);
    };
    const stop = () => { if (id != null) { clearInterval(id); id = null; } };
    const onVis = () => { document.hidden ? stop() : start(); };
    start();
    document.addEventListener('visibilitychange', onVis);
    return () => {
      stop();
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [uiId, data?.strategy.status]);

  return {
    loading, error, data,
    refresh: () => setTick(t => t + 1),
    signalFilter, setSignalFilter,
  };
}

// Control actions used by the detail-page buttons.
export async function pauseStrategy(uiId: string): Promise<void> {
  const id = uiId.startsWith('s') ? uiId.slice(1) : uiId;
  await itb.post(`/api/strategies/${id}/pause`);
}
export async function resumeStrategy(uiId: string): Promise<void> {
  const id = uiId.startsWith('s') ? uiId.slice(1) : uiId;
  await itb.post(`/api/strategies/${id}/resume`);
}

// Soft-delete a strategy. The Paper Trade list filter hides it, the
// chat / template executors skip it; the underlying row remains so
// historical backtests + audit log keep resolving.
export async function deleteStrategy(uiId: string): Promise<void> {
  const id = uiId.startsWith('s') ? uiId.slice(1) : uiId;
  await itb.del(`/api/strategies/${id}`);
}

export interface TickResult {
  strategy_id: number;
  name?: string;
  evaluated: number;
  entered: string[];
  exited: string[];
  skipped: Array<{ symbol: string; stage?: string; reason: string }>;
  universe_used?: string[];
}

export interface TickOptions {
  universe?: string[];        // explicit symbol list
  universePreset?: 'nifty50' | 'saved';
}

// Fire one forward-test tick of a chat strategy. By default scans the
// strategy's saved universe; pass `{universePreset:'nifty50'}` to fan
// the rule across a curated NSE large-cap list.
export async function tickStrategy(uiId: string, opts: TickOptions = {}): Promise<TickResult> {
  const id = uiId.startsWith('s') ? uiId.slice(1) : uiId;
  const body: Record<string, unknown> = {};
  if (opts.universe?.length) body.universe = opts.universe;
  if (opts.universePreset) body.universe_preset = opts.universePreset;
  const r = await itb.post<{ success: boolean } & TickResult>(
    `/api/strategies/${id}/tick`,
    Object.keys(body).length > 0 ? body : undefined,
  );
  return r;
}
