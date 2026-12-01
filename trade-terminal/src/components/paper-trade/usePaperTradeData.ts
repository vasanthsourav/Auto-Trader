// Single hook backing the Paper Trade dashboard. Fans out to the India
// Trade Brain backend in parallel, then reshapes responses into the UI
// types declared in `data.ts` so existing components keep working.

import { useEffect, useState, useRef } from 'react';
import { itb } from '../../lib/itbApi';
import type { PTStrategy, PTExecution, PTNewsItem, PTIndex } from './data';
import type { DayLossLock } from './DayLossBudget';
import type { StreamStats } from './FeedHeartbeat';

// ───── API response shapes (subset; matches FastAPI controllers) ─────

interface SummaryMilestone { target: number; label: string; achieved: boolean }
interface SummaryCorpus {
  starting_capital: number;
  current_corpus: number;
  peak_corpus: number;
  realised_pnl_today: number;
  realised_pnl_total: number;
  trades_today: number;
  milestones?: SummaryMilestone[];
}
interface SummaryGoal {
  start: number;
  target: number;
  current: number;
  progressPct: number;
  totalGain: number;
  realisedCurrent: number;
  unrealised: number;
  unrealisedToday?: number;
  drawdownPct: number;
  peakCorpus: number;
  calendarDaysElapsed: number;
  calendarDaysRemaining: number;
  totalCalendarDays: number;
  tradingDaysElapsed: number;
  tradingDaysRemaining: number;
  requiredDailyPct: number;
  plannedDailyPct: number;
  actualDailyPct: number;
  status: string;
}
interface SummaryCash {
  current_corpus: number;
  locked: number;
  available_cash: number;
  open_positions: number;
}
interface SummaryStats {
  trades: number;
  wins: number;
  losses: number;
  winRate: number;
  totalPnl: number;
}
interface SummaryEquityPoint { date: string; corpus: number }
interface SummaryDailyPnL {
  date: string;
  pnl: number;
  trades: number;
  wins?: number;
  losses?: number;
  winRate?: number;
}

interface SummaryTodayTrade {
  symbol: string;
  side: string;
  pnl: number;
  exitTime?: string;
  exitReason?: string;
}
interface SummaryResponse {
  success: boolean;
  corpus: SummaryCorpus;
  goal: SummaryGoal;
  cash: SummaryCash;
  stats: SummaryStats;
  dailyPnL: SummaryDailyPnL[];
  equityCurve: SummaryEquityPoint[];
  todayTrades?: SummaryTodayTrade[];
  dayLossLock?: DayLossLock | null;
}

interface ApiStrategy {
  id: number; name: string; description: string;
  type: string; segment: string; status: string;
  current_capital: number; realised_pnl: number; unrealised_pnl: number;
  // Live roll-ups from paper_trades + paper_positions, added when the
  // backend computes via JOIN (strategies_repo.list_for_user). Optional
  // for back-compat with cached responses pre-2026-05-25.
  trade_count?: number; wins?: number; losses?: number;
  win_rate_pct?: number; open_positions?: number;
  // Per-strategy capital budget (BRD 4.2.3). Read by entry.place_entry
  // in `fixed_rupee` mode to size each trade to fit remaining envelope.
  allocation_mode?: 'fixed_rupee' | 'percent' | 'equal_weight' | 'percent_corpus';
  allocation_value?: number;
  total_budget_inr?: number | null;
  max_drawdown_pct: number; created_at: string;
}
interface StrategiesResponse { strategies: ApiStrategy[]; count: number }

interface ApiOrder {
  id: number; orderNumber: string; strategy_id: number | null;
  symbol: string; side: 'BUY' | 'SELL';
  qty: number; fillPrice: number; requestedPrice: number;
  status: string; time: string;
}
interface OrdersResponse { orders: ApiOrder[] }

interface ApiIndex { symbol: string; ltp: number; change: number; changePct: number }
interface IndicesResponse { indices: ApiIndex[] }

interface ApiNewsItem {
  title: string; summary: string | null; source: string;
  link?: string; published: string; sentiment: number; score: number;
}
interface NewsResponse { items: ApiNewsItem[]; updated: string }

// ───── Derived UI shape ─────

export interface PTPortfolio {
  // Trust metadata for `pnl` — see LiveDashboardResponse.pnlCoverage. Undefined
  // for the paper book, which has no estimated days.
  pnlCoverage?: {
    missingDays?: string[]; estimatedDays?: string[]; complete?: boolean;
  };
  totalValue: number; invested: number;
  // `pnl` is the headline net P&L = realised lifetime + currently-open
  // unrealised. The tile renders this as the main number with a
  // breakdown sub-line. `realisedPnl` is the booked component, kept as
  // a separate field so the tile can show "Realised +X · Unrealised ±Y".
  pnl: number; pnlPct: number;
  realisedPnl: number; unrealisedPnl: number;
  todayPnl: number; todayPct: number;
  // Today's P&L broken into realised (closed today) + unrealised (open
  // positions opened today). Combined number ticks live like Total P&L
  // because `todayUnrealisedPnl` reflects the latest LTPs every poll.
  todayRealisedPnl: number;
  todayUnrealisedPnl: number;
  // Consecutive winning trades from the most recent close backwards.
  // Resets to 0 on the first loss in the chain. Powers the 🔥 hot-
  // streak badge next to Win Rate.
  winStreak: number;
  fundsAvailable: number; goal: number; goalPct: number;
  winRate: number; totalTrades: number; won: number; lost: number;
  // Live only: Total P&L = equity − startCapital. These drive the Total card's
  // sub-line ("equity ₹X vs ₹40k start") in place of realised/unrealised, which
  // doesn't apply to this definition. Undefined in paper mode.
  totalEquity?: number; startCapital?: number;
}

export interface PTGoal {
  start: number;
  target: number;
  current: number;
  progressPct: number;
  totalGain: number;
  remaining: number;
  peakCorpus: number;
  drawdownPct: number;
  calendarDaysElapsed: number;
  calendarDaysRemaining: number;
  totalCalendarDays: number;
  tradingDaysElapsed: number;
  tradingDaysRemaining: number;
  requiredDailyPct: number;
  actualDailyPct: number;
  status: string;
  milestones: SummaryMilestone[];
}

export interface DashboardData {
  portfolio: PTPortfolio;
  goal: PTGoal;
  equityCurve: Array<{ date: string; value: number }>;
  dailyPnL: SummaryDailyPnL[];
  strategies: PTStrategy[];
  executions: PTExecution[];
  indices: PTIndex[];
  news: PTNewsItem[];
  // Day-loss budget — same shape from /api/summary (paper) and the live
  // dashboard, so one meter renders in both books (2026-07-30).
  dayLossLock?: DayLossLock | null;
}

// ───── Mappers ─────

function mapGoal(s: SummaryResponse): PTGoal {
  const g = s.goal;
  return {
    start: g.start,
    target: g.target,
    current: g.current,
    progressPct: +g.progressPct.toFixed(2),
    totalGain: g.totalGain,
    remaining: Math.max(0, g.target - g.current),
    peakCorpus: g.peakCorpus,
    drawdownPct: +g.drawdownPct.toFixed(2),
    calendarDaysElapsed: g.calendarDaysElapsed,
    calendarDaysRemaining: g.calendarDaysRemaining,
    totalCalendarDays: g.totalCalendarDays,
    tradingDaysElapsed: g.tradingDaysElapsed,
    tradingDaysRemaining: g.tradingDaysRemaining,
    requiredDailyPct: +g.requiredDailyPct.toFixed(2),
    actualDailyPct: +g.actualDailyPct.toFixed(2),
    status: g.status,
    milestones: s.corpus.milestones ?? [],
  };
}

function computeWinStreak(trades: SummaryTodayTrade[] | undefined): number {
  // Backend returns todayTrades ordered by exit_time ascending — so the
  // LAST element is the most recent close. Walk it backwards counting
  // consecutive pnl>0 until the first non-winner.
  if (!trades || trades.length === 0) return 0;
  let streak = 0;
  for (let i = trades.length - 1; i >= 0; i--) {
    if ((trades[i].pnl ?? 0) > 0) streak += 1;
    else break;
  }
  return streak;
}

function mapPortfolio(s: SummaryResponse): PTPortfolio {
  const start = s.corpus.starting_capital || 1;
  const todayRealised = s.corpus.realised_pnl_today;
  const realised = s.corpus.realised_pnl_total;
  // /api/summary's goal.unrealised is the live sum across every OPEN
  // paper_positions row (computed each request from the monitor's
  // latest LTPs). Net = realised + unrealised gives the trader the
  // "true current P&L" they care about.
  const unrealised = s.goal.unrealised ?? 0;
  // Today's unrealised = unrealised P&L on positions OPENED today.
  // Falls back to total unrealised when the backend is older (always
  // ≥ today's slice; conservative on the high side).
  const todayUnrealised = s.goal.unrealisedToday ?? 0;
  const net = realised + unrealised;
  const todayNet = todayRealised + todayUnrealised;
  return {
    totalValue: s.corpus.current_corpus,
    invested: s.cash.locked,
    pnl: net,
    pnlPct: +(net / start * 100).toFixed(2),
    realisedPnl: realised,
    unrealisedPnl: unrealised,
    todayPnl: todayNet,
    todayPct: +(todayNet / start * 100).toFixed(2),
    todayRealisedPnl: todayRealised,
    todayUnrealisedPnl: todayUnrealised,
    winStreak: computeWinStreak(s.todayTrades),
    fundsAvailable: s.cash.available_cash,
    goal: s.goal.target,
    goalPct: +s.goal.progressPct.toFixed(1),
    winRate: Math.round(s.stats.winRate),
    totalTrades: s.stats.trades,
    won: s.stats.wins,
    lost: s.stats.losses,
  };
}

function mapStrategyStatus(api: string): PTStrategy['status'] {
  if (api === 'active') return 'live';
  if (api === 'paused') return 'paused';
  return 'paper';
}

// Smallest figure we will accept as a capital base. `current_capital` is a
// rupee column, but AB10001's Commodity Momentum holds 10 — the `10.0` of a
// `percent_corpus` allocation written into a rupee field. Dividing by that
// turns a -Rs 173,539 book into "-1,735,390%". A real trading capital is never
// three figures, so anything under this is treated as "not set" rather than
// believed.
const MIN_CAPITAL_BASE = 1000;

/** The capital a strategy's return is measured against, or null if unknown.
 *
 *  Was `s.current_capital || 1`, which silently substituted Rs 1 whenever the
 *  column was 0 and rendered pnl x 100 as a percentage — the reported
 *  "-42,137,004%". Ten of nineteen strategy rows have current_capital = 0, so
 *  this was the normal case, not an edge case.
 *
 *  A fixed_rupee allocation IS a stated capital base, so it is a legitimate
 *  fallback. percent_corpus is not: it resolves against a corpus this payload
 *  does not carry, and guessing it is how the Rs 10 above happened. */
function capitalBase(s: ApiStrategy): number | null {
  const cap = s.current_capital || 0;
  if (cap >= MIN_CAPITAL_BASE) return cap;
  if (s.allocation_mode === 'fixed_rupee' && (s.allocation_value || 0) >= MIN_CAPITAL_BASE) {
    return s.allocation_value ?? null;
  }
  return null;
}

function mapStrategy(s: ApiStrategy): PTStrategy {
  const cap = capitalBase(s);
  const pnl = (s.realised_pnl || 0) + (s.unrealised_pnl || 0);
  return {
    id: `s${s.id}`,
    name: s.name,
    status: mapStrategyStatus(s.status),
    type: s.segment === 'FNO' ? 'Options' : 'Equity',
    desc: s.description || '',
    since: s.created_at?.slice(0, 10) || '',
    capital: s.current_capital,
    pnl,
    pnlPct: cap ? +(pnl / cap * 100).toFixed(2) : null,
    todayPnl: 0,
    winRate: s.win_rate_pct ?? 0,
    totalTrades: s.trade_count ?? 0,
    won: s.wins ?? 0,
    lost: s.losses ?? 0,
    sharpe: 0,
    maxDD: -(s.max_drawdown_pct || 0),
    cagr: 0,
    allocationMode: s.allocation_mode,
    allocationValue: s.allocation_value,
    totalBudgetInr: s.total_budget_inr ?? null,
    stocks: [],
    forwardTest: { active: false, since: null, signals: 0, executed: 0, pendingSignal: null },
  };
}

function fmtClock(iso: string): { date: string; time: string } {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return { date: iso, time: '' };
  const date = d.toLocaleDateString('en-IN', { day: '2-digit', month: 'short' });
  const time = d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: false });
  return { date, time };
}

function mapOrder(o: ApiOrder): PTExecution {
  const { date, time } = fmtClock(o.time);
  return {
    id: o.orderNumber,
    strategy: o.strategy_id ? `s${o.strategy_id}` : 'Manual',
    sym: o.symbol,
    side: o.side,
    qty: o.qty,
    px: o.fillPrice || o.requestedPrice || 0,
    time, date,
    pnl: 0,
    status: o.status,
  };
}

function mapIndex(i: ApiIndex): PTIndex {
  return { sym: i.symbol, px: i.ltp, ch: i.change, pct: i.changePct };
}

function mapNews(n: ApiNewsItem): PTNewsItem {
  const label: PTNewsItem['sentLabel'] =
    n.sentiment > 0 ? 'Bullish' : n.sentiment < 0 ? 'Bearish' : 'Neutral';
  const ago = (() => {
    // Parse defensively as UTC (2026-08-05). The backend now sends an explicit
    // +00:00, but a bare "YYYY-MM-DD HH:MM:SS" is parsed by V8 as LOCAL time —
    // which read UTC stamps as IST and labelled 8-minute-old news "6h ago",
    // exactly the 5h30m offset. Belt and braces: if the string carries no zone,
    // assume UTC, which is what every timestamp in this system is stored in.
    const raw = String(n.published || '');
    const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/.test(raw);
    const t = Date.parse(hasZone ? raw : `${raw.replace(' ', 'T')}Z`);
    if (Number.isNaN(t)) return '';
    const mins = Math.max(0, Math.round((Date.now() - t) / 60000));
    if (mins < 60) return `${mins}m ago`;
    if (mins < 60 * 24) return `${Math.round(mins / 60)}h ago`;
    return `${Math.round(mins / (60 * 24))}d ago`;
  })();
  return {
    title: n.title,
    source: n.source,
    time: ago,
    sentiment: n.score,
    sentLabel: label,
    stocks: [],
    strategies: [],
  };
}

// ───── Hook ─────

// ───── LIVE account (real money) — /api/live-sleeve/dashboard ─────
export interface LivePosition {
  sym: string; display: string; qty: number; avgPrice: number;
  ltp: number; pnl: number; dayPnl: number; product: string;
  side: string; exchange: string;
  entry?: number; sl?: number; target?: number; trailStop?: number | null;
  why?: string | null;
  trailActivatePct?: number; trailArmsAt?: number; trailActive?: boolean;
  trailFloor?: number; trailBufferPct?: number;
}
/** /api/live-sleeve/ticks — the fast price-only poll (2026-07-30). */
export interface LiveTick {
  sym: string; display: string | null; ltp: number; qty: number;
  entry: number; pnl: number | null;
  sl: number | null; target: number | null; stopPrice: number | null;
}
export interface LiveClosedRow {
  sym: string; display: string | null; side: string; qty: number;
  entry: number | null; exit: number | null; pnl: number | null;
  exitReason: string | null; why: string | null;
  openedAt: string | null; closedAt: string | null;
}
export interface LiveOrderRow {
  placed_at: string; display: string | null; sym: string; side: string;
  qty: number; product: string; ord_num: string | null; status: string | null;
  fill_price: number | null; ok: number; reason: string | null; strategy: string | null;
}
interface LiveDashboardResponse {
  success: boolean;
  connected: boolean;
  reason?: string;
  degraded?: boolean;
  realFundsInr?: number;
  netCashInr?: number;
  cashInr?: number;
  collateralInr?: number;
  canBuyOptions?: boolean;
  dayPnlInr?: number;
  // Explicit split from the backend's own book — null when it can't be read.
  dayRealisedInr?: number | null;
  dayUnrealisedInr?: number | null;
  totalPnlInr?: number;
  // How trustworthy totalPnlInr is (2026-08-03). `complete:false` means lifetime
  // is UNDER-reported by the missing days; `estimatedDays` are own-book figures
  // (gross, pre-phantom-close-fix) rather than broker truth.
  pnlCoverage?: {
    tradedDays?: string[]; recordedDays?: string[];
    missingDays?: string[]; estimatedDays?: string[]; complete?: boolean;
  };
  totalRealisedInr?: number | null;
  totalUnrealisedInr?: number | null;
  // Total P&L = equity − start capital; these drive the Total card's sub-line.
  totalEquityInr?: number | null;
  startCapitalInr?: number | null;
  positions?: LivePosition[];
  dayLossLock?: DayLossLock | null;
  goal?: { targetInr: number; currentInr: number; pct: number } | null;
  // Real-money equity curve + daily record (parity with the paper book). The
  // live dashboard returns {date, value} (trader.dashboard live_curve), NOT the
  // summary's {date, corpus} — the old SummaryEquityPoint type was wrong and only
  // hid because the real tsconfig was never type-checked (2026-07-21 cleanup).
  equityCurve?: Array<{ date: string; value: number }>;
  dailyPnL?: SummaryDailyPnL[];
  ordersToday?: number;
  recentOrders?: LiveOrderRow[];
  closedPositions?: LiveClosedRow[];
  settings?: { goalTargetInr?: number | null; enabled?: boolean };
}

function mapLivePortfolio(d: LiveDashboardResponse): PTPortfolio {
  const value = d.netCashInr ?? d.realFundsInr ?? 0;
  const total = d.totalPnlInr ?? 0;
  const today = d.dayPnlInr ?? 0;
  const target = d.goal?.targetInr ?? d.settings?.goalTargetInr ?? 0;
  // Win rate from ACTUAL closed live trades (was hardcoded 0).
  const closed = d.closedPositions ?? [];
  const won = closed.filter((c) => (c.pnl ?? 0) > 0).length;
  const lost = closed.filter((c) => (c.pnl ?? 0) < 0).length;
  const decided = won + lost;
  // Realised / unrealised come from the backend EXPLICITLY (dayRealisedInr /
  // dayUnrealisedInr). This used to be faked as `realisedPnl: total - today,
  // unrealisedPnl: today` — which is "before today" vs "today", NOT realised vs
  // unrealised, and displayed −₹6,232 of BOOKED losses under "U" (2026-07-16).
  // Fall back to the old shape only if the backend can't read its own book.
  const dayR = d.dayRealisedInr ?? null;
  const dayU = d.dayUnrealisedInr ?? null;
  const haveSplit = dayR !== null && dayU !== null;
  // Total card gets its OWN lifetime split (realised-all + open MTM), so its
  // R/U sub-line sums to the Total headline — not today's split, which made
  // Total show -376 with a -635 breakdown.
  const totR = d.totalRealisedInr ?? null;
  const totU = d.totalUnrealisedInr ?? null;
  const haveTotal = totR !== null && totU !== null;
  // Total P&L = equity − start capital (live). % is measured vs the START
  // capital (₹40k), not current cash — so it reads sensibly instead of the
  // −531% we got dividing by a small live balance.
  const startCap = d.startCapitalInr ?? null;
  const equity = d.totalEquityInr ?? null;
  return {
    // Carried so the Total tile can SAY the figure is partly estimated instead
    // of presenting it as authoritative (2026-08-03).
    pnlCoverage: d.pnlCoverage,
    totalValue: value, invested: 0,
    pnl: total,
    pnlPct: startCap ? +(total / startCap * 100).toFixed(2) : (value ? +(total / value * 100).toFixed(2) : 0),
    totalEquity: equity ?? undefined, startCapital: startCap ?? undefined,
    realisedPnl: haveTotal ? totR! : (haveSplit ? dayR! : total - today),
    unrealisedPnl: haveTotal ? totU! : (haveSplit ? dayU! : today),
    todayPnl: today, todayPct: value ? +(today / value * 100).toFixed(2) : 0,
    todayRealisedPnl: haveSplit ? dayR! : 0,
    todayUnrealisedPnl: haveSplit ? dayU! : today, winStreak: 0,
    fundsAvailable: d.realFundsInr ?? 0,
    goal: target, goalPct: d.goal?.pct ?? 0,
    winRate: decided ? Math.round((won / decided) * 100) : 0,
    totalTrades: closed.length, won, lost,
  };
}

function mapLiveGoal(d: LiveDashboardResponse): PTGoal {
  const target = d.goal?.targetInr ?? d.settings?.goalTargetInr ?? 0;
  const current = d.goal?.currentInr ?? d.netCashInr ?? 0;
  return {
    start: 0, target, current, progressPct: d.goal?.pct ?? 0,
    totalGain: d.totalPnlInr ?? 0, remaining: Math.max(0, target - current),
    peakCorpus: current, drawdownPct: 0,
    calendarDaysElapsed: 0, calendarDaysRemaining: 0, totalCalendarDays: 0,
    tradingDaysElapsed: 0, tradingDaysRemaining: 0,
    requiredDailyPct: 0, actualDailyPct: 0, status: 'live', milestones: [],
  };
}

export interface PaperTradeDataState {
  loading: boolean;
  error: string | null;
  data: DashboardData | null;
  live?: { connected: boolean; reason?: string; positions: LivePosition[]; orders: LiveOrderRow[]; closed: LiveClosedRow[]; enabled: boolean; cashInr?: number; collateralInr?: number; canBuyOptions?: boolean };
  // arya subscription health, refreshed by the 1s tick poll (2026-07-31).
  stream: StreamStats | null;
  refresh: () => void;
}

// How often to re-poll the dashboard endpoints when the tab is visible.
// 3s keeps the top-level summary cards (portfolio value, total P&L,
// open-positions count, aggregate Greeks, strategy executed counts)
// live — the backend monitor refreshes LTPs every 5s, so 3s polling
// surfaces fresh prices/P&L without waiting on Samco's UI WebSocket.
// When the tab is hidden we pause to spare the backend.
// 1s everywhere the data actually MOVES (user request 2026-08-07). The polls
// below are SELF-THROTTLING, not fixed intervals: measured during market hours
// the price refresh averages 560ms but peaks at 1,659ms and the live dashboard
// peaks at 1,197ms — both over a 1s tick. A plain setInterval at 1s would issue
// the next request before the last returned and queue indefinitely, which is
// exactly what hung the live page the last time this was dropped to 1s. The
// busy flag means the effective rate is max(1s, response time): as close to
// real time as the data can actually be produced, and never faster.
const POLL_INTERVAL_MS = 1_000;
// LIVE splits into TWO polls (2026-07-30). Dropping the whole dashboard to 1s
// was a mistake: /api/live-sleeve/dashboard takes ~1.6s (samco3.positions()
// 470ms + the funds read dominate), so a 1s timer fired the next request before
// the previous returned — they queued and the page appeared to hang.
//
// Prices are the only thing that moves tick to tick, so they get their own
// endpoint: /api/live-sleeve/ticks touches no Samco API (our own position rows
// + one batched arya RPC) and answers in ~60-140ms, which sustains 1s easily.
// Funds, day P&L and the position list stay on the slower dashboard poll.
const LIVE_POLL_INTERVAL_MS = 1_000;   // heavy: funds / day P&L / position list (busy-guarded)
const LIVE_TICK_INTERVAL_MS = 1_000;   // light: prices + unrealised P&L only

export function usePaperTradeData(liveMode = false): PaperTradeDataState {
  const [data, setData] = useState<DashboardData | null>(null);
  const [live, setLive] = useState<PaperTradeDataState['live']>(undefined);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  // True while a full refresh is in flight; the ticker below refuses to
  // bump while set, so 1s polling can never stack requests.
  const busyRef = useRef(false);
  const [stream, setStream] = useState<StreamStats | null>(null);

  // Fetch on every tick bump (initial mount + manual refresh() + each
  // poll interval). loading=true only on the very first fetch so the
  // UI doesn't flash skeletons on every poll.
  useEffect(() => {
    let cancelled = false;
    if (data == null) setLoading(true);
    setError(null);
    busyRef.current = true;

    // Everything except the portfolio/goal/positions is the same in both
    // modes (strategies, indices, news). Only the money view swaps: PAPER
    // pulls /api/summary; LIVE pulls the real account via the sleeve.
    Promise.all([
      liveMode ? itb.get<LiveDashboardResponse>('/api/live-sleeve/dashboard')
               : itb.get<SummaryResponse>('/api/summary'),
      itb.get<StrategiesResponse>('/api/strategies'),
      itb.get<OrdersResponse>('/api/trades/orders'),
      itb.get<IndicesResponse>('/api/dashboard/indices'),
      itb.get<NewsResponse>('/api/news/feed'),
    ])
      .then(([money, strats, orders, idx, news]) => {
        if (cancelled) return;
        if (liveMode) {
          const d = money as LiveDashboardResponse;
          // A DEGRADED refresh (one Samco call failed) must not wipe the
          // account off the screen — keep the last known rows and let the
          // banner say we're reconnecting (2026-07-31).
          setLive(prevLive => ({
                    connected: !!d.connected, reason: d.reason,
                    positions: d.degraded && !(d.positions?.length)
                      ? (prevLive?.positions ?? [])
                      : (d.positions ?? []),
                    orders: d.degraded && !(d.recentOrders?.length)
                      ? (prevLive?.orders ?? [])
                      : (d.recentOrders ?? []),
                    closed: d.degraded && !(d.closedPositions?.length)
                      ? (prevLive?.closed ?? [])
                      : (d.closedPositions ?? []),
                    enabled: !!d.settings?.enabled, cashInr: d.cashInr,
                    collateralInr: d.collateralInr, canBuyOptions: d.canBuyOptions }));
          setData({
            portfolio: mapLivePortfolio(d),
            goal: mapLiveGoal(d),
            // Real-money curve + daily record (2026-07-16 parity) — these were
            // hard-coded empty, so live mode had no equity curve or daily P&L
            // while paper had both. The sleeve now returns them (canonical
            // book-scoped P&L), so live shows the same surfaces as paper.
            equityCurve: d.equityCurve ?? [],
            dailyPnL: d.dailyPnL ?? [],
            dayLossLock: d.dayLossLock ?? null,
            strategies: strats.strategies.map(mapStrategy),
            executions: orders.orders.slice(0, 10).map(mapOrder),
            indices: idx.indices.map(mapIndex),
            news: news.items.slice(0, 6).map(mapNews),
          });
        } else {
          const sum = money as SummaryResponse;
          setLive(undefined);
          setData({
            portfolio: mapPortfolio(sum),
            goal: mapGoal(sum),
            equityCurve: sum.equityCurve.map(p => ({ date: p.date, value: p.corpus })),
            dailyPnL: sum.dailyPnL,
            dayLossLock: sum.dayLossLock ?? null,
            strategies: strats.strategies.map(mapStrategy),
            executions: orders.orders.slice(0, 10).map(mapOrder),
            indices: idx.indices.map(mapIndex),
            news: news.items.slice(0, 6).map(mapNews),
          });
        }
      })
      .catch((e: Error) => !cancelled && setError(e.message || 'Failed to load'))
      .finally(() => {
        busyRef.current = false;          // release BEFORE the cancelled check:
        if (!cancelled) setLoading(false); // an aborted run must not wedge it
      });

    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tick, liveMode]);

  // Auto-refresh: bumps `tick` every POLL_INTERVAL_MS while the tab is
  // visible, so new auto-trader fills surface in the top summary
  // automatically (matches the per-2s LTP polling already in
  // OpenPositionsPanel). Pauses when the tab is hidden + also bumps
  // once on `visibilitychange` so coming back gets fresh data.
  useEffect(() => {
    let id: ReturnType<typeof setInterval> | null = null;
    const start = () => {
      if (id != null) return;
      id = setInterval(() => {
        // Skip the beat if the previous refresh is still running — self-
        // throttling rather than queueing (see POLL_INTERVAL_MS).
        if (!document.hidden && !busyRef.current) setTick(t => t + 1);
      }, liveMode ? LIVE_POLL_INTERVAL_MS : POLL_INTERVAL_MS);
    };
    const stop = () => { if (id != null) { clearInterval(id); id = null; } };
    const onVis = () => {
      if (document.hidden) {
        stop();
      } else {
        // Refresh immediately on return, then resume the interval.
        setTick(t => t + 1);
        start();
      }
    };
    start();
    document.addEventListener('visibilitychange', onVis);
    return () => {
      stop();
      document.removeEventListener('visibilitychange', onVis);
    };
    // `liveMode` matters: the interval is chosen from it, and with an empty dep
    // array a PAPER->LIVE toggle would keep the 3s timer created on mount.
  }, [liveMode]);

  // ── FAST price poll (live only) ─────────────────────────────────────────
  // Overlays tick-fresh LTP / unrealised P&L onto the positions already in
  // state, without re-fetching funds or the position list. Skips while a
  // request is still in flight, so a slow response can never queue up behind
  // itself — the failure mode that hung the page when the whole dashboard was
  // polled at 1s.
  useEffect(() => {
    if (!liveMode) return;
    let cancelled = false;
    let inFlight = false;
    const pull = async () => {
      if (inFlight || document.hidden) return;
      inFlight = true;
      try {
        const r = await itb.get<{ success: boolean; ticks?: LiveTick[]; stream?: StreamStats | null }>(
          '/api/live-sleeve/ticks');
        if (cancelled) return;
        // Heartbeat updates even when there are no positions — the feed being
        // alive is worth showing whether or not you're holding anything.
        if (r?.stream !== undefined) setStream(r.stream ?? null);
        if (!r?.success || !r.ticks?.length) return;
        const bySym = new Map(r.ticks.map(t => [t.sym, t]));
        setLive(prev => {
          if (!prev?.positions?.length) return prev;
          let changed = false;
          const positions = prev.positions.map(p => {
            const t = bySym.get(p.sym);
            if (!t || (t.ltp === p.ltp && t.pnl === p.pnl)) return p;
            changed = true;
            return { ...p, ltp: t.ltp, pnl: t.pnl ?? p.pnl };
          });
          return changed ? { ...prev, positions } : prev;
        });
      } catch {
        /* a dropped price tick is not worth surfacing — the next one follows */
      } finally {
        inFlight = false;
      }
    };
    pull();
    const id = setInterval(pull, LIVE_TICK_INTERVAL_MS);
    return () => { cancelled = true; clearInterval(id); };
  }, [liveMode]);

  return { loading, error, data, live, stream, refresh: () => setTick(t => t + 1) };
}
