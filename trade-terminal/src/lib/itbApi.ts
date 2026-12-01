// India Trade Brain (paper-trade backend) HTTP client.
//
// All requests go through the Vite dev proxy at `/itb/*`, which injects
// `X-Service-Token` server-side from `india-trade-brain-backend-py/.env.dev`.
// This client only attaches `X-Samco-UID`, read from the Samco session that
// `lib/auth.ts` stored in localStorage after the user signed in.


const BASE = '/itb';

function readSamcoUid(): string {
  const stored = localStorage.getItem('USER_DATA');
  if (!stored) return '';
  try {
    const parsed = JSON.parse(stored);
    return parsed?.acctId || '';
  } catch {
    return '';
  }
}

export class ItbApiError extends Error {
  status: number;
  body: string;
  constructor(status: number, body: string, message?: string) {
    super(message || `ITB ${status}`);
    this.status = status;
    this.body = body;
  }
}

export async function itbFetch<T = unknown>(
  path: string,
  init?: RequestInit & { json?: unknown },
): Promise<T> {
  const uid = readSamcoUid();
  if (!uid) throw new ItbApiError(401, '', 'No Samco session — sign in first');

  const headers = new Headers(init?.headers);
  headers.set('X-Samco-UID', uid);
  let body = init?.body;
  if (init?.json !== undefined) {
    headers.set('Content-Type', 'application/json');
    body = JSON.stringify(init.json);
  }

  const url = path.startsWith('/') ? `${BASE}${path}` : `${BASE}/${path}`;
  const res = await fetch(url, { ...init, headers, body });
  const text = await res.text();
  if (!res.ok) throw new ItbApiError(res.status, text);
  return text ? (JSON.parse(text) as T) : (undefined as T);
}

export const itb = {
  get: <T = unknown>(p: string) => itbFetch<T>(p),
  post: <T = unknown>(p: string, json?: unknown) => itbFetch<T>(p, { method: 'POST', json }),
  del:  <T = unknown>(p: string) => itbFetch<T>(p, { method: 'DELETE' }),
};

// ── Shareable, honest track-record card ─────────────────────────────
export interface ShareCardData {
  mode: string;
  winRatePct: number;
  trades: number;
  maxDrawdownPct: number;
  returnPct: number;
  greenDays: number;
  redDays: number;
  tradingDays: number;
  start: string | null;
  end: string | null;
}

// The signed token for the caller's own public card (requires a session).
export async function getShareToken(): Promise<{ token: string; path: string }> {
  return itb.get<{ token: string; path: string }>('/api/share/token');
}

// ── Trade post-mortem ("explain the loss") for a closed trade ───────
export interface TradePostmortem {
  ai: boolean;
  win: boolean;
  setup: string;
  outcome: string;
  lesson: string;
  upsell?: string | null;
}
export async function getTradePostmortem(tradeId: string | number): Promise<TradePostmortem> {
  return itb.get<TradePostmortem>(`/api/trades/${encodeURIComponent(tradeId)}/postmortem`);
}

// ── Discipline leaderboard (risk control + consistency, not raw returns) ──
export interface LeaderRow {
  rank: number;
  handle: string;
  isMe: boolean;
  score: number;
  riskControl: number;
  consistency: number;
  drawdownPct: number;
  winRatePct: number;
  trades: number;
}
export interface Leaderboard {
  basis: string;
  you: LeaderRow | null;
  total: number;
  top: LeaderRow[];
}
export async function getLeaderboard(): Promise<Leaderboard> {
  return itb.get<Leaderboard>('/api/leaderboard');
}

// ── Streaks & goals ─────────────────────────────────────────────────
export interface Streaks {
  currentStreak: number;
  bestStreak: number;
  greenDays: number;
  tradingDays: number;
  consistencyPct: number;
  goal: number;
  goalProgress: number;
  message: string;
}
export async function getStreaks(): Promise<Streaks> {
  return itb.get<Streaks>('/api/streaks');
}

// ── Path to live money (earn live by your record) ───────────────────
export interface LiveReadiness {
  productEnabled: boolean;
  userOptedIn: boolean;
  recordProven: boolean;
  sessions: number;
  greenRate: number | null;
  needSessions: number;
  needGreenRate: number;
  live: boolean;
}
export async function getLiveReadiness(): Promise<LiveReadiness> {
  return itb.get<LiveReadiness>('/api/account/live');
}

// ── AI portfolio chat (coach over your own data) ────────────────────
export interface ChatMsg { role: 'user' | 'assistant'; content: string; }
export async function coachChat(message: string, history: ChatMsg[]): Promise<{ answer: string }> {
  return itb.post<{ answer: string }>('/api/coach/chat', { message, history });
}

// Pre-trade second opinion (grounded in your edge map) before a manual trade.
export interface PreTrade {
  verdict: 'go' | 'caution' | 'neutral';
  note: string;
  winRate: number | null;
}
export async function getPreTrade(symbol: string, side: string): Promise<PreTrade> {
  return itb.get<PreTrade>(`/api/coach/pre-trade?symbol=${encodeURIComponent(symbol)}&side=${encodeURIComponent(side)}`);
}

// ── Live-trade toggle + broker connection (REAL MONEY) ──────────────
export interface LiveStatus {
  toggleOn: boolean;
  masterEnabled: boolean;
  authorised: boolean;
  brokerConnected: boolean;
  brokerHint?: string | null;
  dryRun: boolean;
  effectiveLive: boolean;
  canToggle: boolean;
  reason: string;
}
export async function connectBroker(accessToken: string): Promise<LiveStatus & { success: boolean; reason?: string }> {
  return itb.post('/api/live/connect', { accessToken });
}
export async function disconnectBroker(): Promise<LiveStatus> {
  return itb.post<LiveStatus>('/api/live/disconnect');
}

// PUBLIC — no session needed, so anyone (even without an account) can view
// a shared card. Uses a plain fetch, not itbFetch (which requires a uid).
export async function getShareCard(token: string): Promise<ShareCardData | null> {
  const url = `${BASE}/api/share/card/${encodeURIComponent(token)}`;
  try {
    const res = await fetch(url);
    if (!res.ok) return null;
    const j = (await res.json()) as { card?: ShareCardData };
    return j?.card ?? null;
  } catch {
    return null;
  }
}

// AI "why this trade" for a position — gated by the Managed AI add-on.
// Non-subscribers get { ai:false, upsell } instead of an explanation.
export interface PositionExplain {
  ai: boolean; why?: string; strategy?: string; upsell?: string;
}
export async function explainPosition(positionId: string): Promise<PositionExplain> {
  return itb.post<PositionExplain>('/api/positions/explain', { positionId });
}

// ─── Per-position hold/exit advisory ────────────────────────────────────
// Unlike explainPosition (LLM, paid add-on, on demand), this is deterministic,
// free and returned for every open position on every poll. It exists because
// 63% of closed live positions were exited by hand outside the system: users
// override what they can't see a reason for.

export type AdviceVerdict = 'HOLD' | 'TRIM' | 'EXIT';
export type AdviceTone = 'good' | 'bad' | 'neutral';

export interface AdviceReason {
  tone: AdviceTone;
  text: string;
  source?: string;
}

export interface PositionAdvice {
  positionId: string;
  symbol: string;
  verdict: AdviceVerdict;
  headline: string;
  confidence: number;
  reasons: AdviceReason[];
  evaluatedAt?: string;
}

export async function getPositionsAdvice(): Promise<PositionAdvice[]> {
  const r = await itb.get<{ advice: PositionAdvice[] }>('/api/positions/advice');
  return r.advice ?? [];
}

// AI enrichment on top of the advisory. Separate endpoint and a much slower
// poll: the advice panel refreshes every 3s, and putting a model call on that
// path would bill the user's AI budget hundreds of times an hour to regenerate
// an unchanged paragraph. Empty result is normal (no AI key, budget spent).

export interface ResearchHeadline {
  title: string;
  source: string;
  score?: number;
  published?: string;
}

export interface PositionResearch {
  positionId: string;
  narrative: string;
  newsBearing: 'supports' | 'contradicts' | 'neutral' | 'none';
  headlines: ResearchHeadline[];
  ai: boolean;
}

// ─── News-evidence trade report ─────────────────────────────────────────
// The strategy is news-driven, so "which headline made us take this trade?" is
// the product, not a debug detail. Positions persist their full driver set at
// entry (live_positions.drivers_json); this reads it back.

export interface TradeDriver {
  title?: string;
  source?: string;
  score?: number | null;
  published?: string;
}

export interface TradeReportRow {
  id: number;
  symbol: string;
  side?: string;
  qty?: number;
  entry?: number | null;
  exit?: number | null;
  pnl?: number | null;
  status?: string;
  exitReason?: string | null;
  openedAt?: string | null;
  closedAt?: string | null;
  whySummary?: string | null;
  driversAvailable: boolean;
  newsDrivers: TradeDriver[];
  priceActionDrivers: TradeDriver[];
  relatedNewsNow: TradeDriver[];
}

export interface TradeReport {
  summary: { trades: number; newsLed: number; priceActionLed: number; driversMissing: number };
  trades: TradeReportRow[];
}

export async function getTradesReport(): Promise<TradeReport> {
  const r = await itb.get<TradeReport>('/api/trades/report');
  return { summary: r.summary ?? { trades: 0, newsLed: 0, priceActionLed: 0, driversMissing: 0 },
           trades: r.trades ?? [] };
}

export async function getPositionsResearch(): Promise<PositionResearch[]> {
  const r = await itb.get<{ research: PositionResearch[] }>('/api/positions/research');
  return r.research ?? [];
}

// ─── samco3 surface (used by the Paper Trade search bar) ────────────────

export interface SamcoSearchRow {
  sn?: string;        // short name (display)
  tsym?: string;      // trading symbol (e.g. RELIANCE-EQ)
  sym?: string;       // raw symbol token
  exc?: string;       // exchange (NSE / BSE / NFO / BFO)
  inst?: string;      // instrument (Equity / Index / Index Option / …)
  isin?: string;
  lot?: number;
}

export async function samcoSearch(q: string, limit = 20): Promise<SamcoSearchRow[]> {
  if (!q?.trim()) return [];
  const r = await itb.get<{ success: boolean; results: SamcoSearchRow[] }>(
    `/api/samco3/search?q=${encodeURIComponent(q.trim())}&limit=${limit}`,
  );
  return r.results ?? [];
}

export interface SamcoQuote {
  symbol: string; token?: string; exchange?: string;
  ltp: number; change: number; changePct: number;
  prevClose?: number; open?: number; high?: number; low?: number; volume?: number;
}

export async function samcoQuote(symbol: string): Promise<SamcoQuote | null> {
  const r = await itb.get<{ success: boolean; quote: SamcoQuote }>(
    `/api/samco3/quote?symbol=${encodeURIComponent(symbol)}`,
  );
  return r.quote && r.quote.ltp ? r.quote : null;
}

export async function samcoExpiries(symbol: string, instrument = 'Index Option'): Promise<string[]> {
  const r = await itb.get<{ success: boolean; expiries: string[] }>(
    `/api/samco3/expiries?symbol=${encodeURIComponent(symbol)}&instrument=${encodeURIComponent(instrument)}`,
  );
  return r.expiries ?? [];
}

export interface OptionChainStrike {
  strPrc: number;       // strike price
  atm?: boolean;
  // CE side
  ceSym?: string; ceLtp?: number; ceIv?: number; ceOi?: number; ceVol?: number;
  // PE side
  peSym?: string; peLtp?: number; peIv?: number; peOi?: number; peVol?: number;
  lot?: number;
}

interface RawLeg {
  sym?: string;
  ltp?: string | number;
  iv?: string | number;
  oi?: string | number;
  vol?: string | number;
  lTQ?: string | number;
}

interface RawChainRow {
  // Samco's actual response keys the strike as `prc`. Accept the older
  // names too in case the upstream shape ever shifts.
  prc?: string | number;
  strPrc?: string | number;
  strikePrice?: string | number;
  atm?: boolean;
  ce?: RawLeg; pe?: RawLeg;
  lot?: string | number;
}

interface RawChainEnvelope {
  strPr?: RawChainRow[];       // actual Samco wrapper
  strikes?: RawChainRow[];     // hypothetical alternate
  pcr?: string | number;
}

export async function samcoOptionChain(symbol: string, expiry: string): Promise<OptionChainStrike[]> {
  const r = await itb.get<{ success: boolean; chain: RawChainEnvelope | RawChainRow[] }>(
    `/api/samco3/option-chain?symbol=${encodeURIComponent(symbol)}&expiry=${encodeURIComponent(expiry)}`,
  );
  const raw: RawChainRow[] = Array.isArray(r.chain)
    ? r.chain
    : (r.chain?.strPr ?? r.chain?.strikes ?? []);
  const toNum = (v: unknown): number | undefined => {
    if (v === null || v === undefined || v === '') return undefined;
    const n = Number(v); return Number.isFinite(n) ? n : undefined;
  };
  return raw.map((row): OptionChainStrike => ({
    strPrc: toNum(row.prc ?? row.strPrc ?? row.strikePrice) ?? 0,
    atm: !!row.atm,
    lot: toNum(row.lot),
    ceSym: row.ce?.sym,
    ceLtp: toNum(row.ce?.ltp),
    ceIv: toNum(row.ce?.iv),
    ceOi: toNum(row.ce?.oi),
    ceVol: toNum(row.ce?.vol ?? row.ce?.lTQ),
    peSym: row.pe?.sym,
    peLtp: toNum(row.pe?.ltp),
    peIv: toNum(row.pe?.iv),
    peOi: toNum(row.pe?.oi),
    peVol: toNum(row.pe?.vol ?? row.pe?.lTQ),
  })).filter(s => s.strPrc > 0);
}

export async function placeEquityOrder(body: {
  symbol: string; side: 'BUY' | 'SELL'; qty: number;
  product?: 'CNC' | 'MIS'; order_type?: 'MARKET' | 'LIMIT'; price?: number;
}): Promise<{ orderNumber?: string; status?: string }> {
  return itb.post('/api/equity/order', body);
}

export async function placeOptionOrder(body: {
  symbol: string; side: 'BUY' | 'SELL'; qty: number;
  exchange?: 'NFO' | 'BFO'; product?: 'MIS' | 'NRML';
  order_type?: 'MARKET' | 'LIMIT'; price?: number;
}): Promise<{ orderNumber?: string; status?: string }> {
  return itb.post('/api/samco3/option-order', body);
}

// ─── Samco reco-category stats (recows.example.invalid proxy) ────────────────

export interface SamcoRecoCategory {
  id: number;
  category_name: string;
  strategy_id: number;
  total_recos: number;
  open_recos: number;
  closed_recos: number;
  total_profit_recos: number;
  total_loss_recos: number;
  win_rate_pct: number | null;
  average_gains_pct: number | null;
  annualized_average_gains_pct: number | null;
  average_holding_period: number | null;
  open_profit_recos: number;
  open_loss_recos: number;
  closed_profit_recos: number;
  closed_loss_recos: number;
  total_avg_profit_pct: number | null;
  total_avg_loss_pct: number | null;
  open_avg_profit_pct: number | null;
  open_avg_loss_pct: number | null;
  closed_avg_profit_pct: number | null;
  closed_avg_loss_pct: number | null;
}

export interface SamcoRecoStatsResp {
  ok: boolean;
  categories: SamcoRecoCategory[];
  rowCnt: number;
  window: { startDate: string; endDate: string };
  upstreamTimestamp?: string;
  error?: string;
}

export async function getSamcoRecoStats(opts?: {
  daysBack?: number; pageNo?: number; pageSize?: number;
}): Promise<SamcoRecoStatsResp> {
  const q = new URLSearchParams();
  if (opts?.daysBack != null)  q.set('days_back',  String(opts.daysBack));
  if (opts?.pageNo != null)    q.set('page_no',    String(opts.pageNo));
  if (opts?.pageSize != null)  q.set('page_size',  String(opts.pageSize));
  const qs = q.toString();
  return itb.get<SamcoRecoStatsResp>(
    `/api/samco/recos/category-stats${qs ? `?${qs}` : ''}`,
  );
}

// ─── Samco reco mutations ─────────────────────────────────────────────
//
// Backend handlers in paper-trade-api return MOCK spec-shape responses
// today (carrying `mock: true`). When Samco ships the real upstream
// APIs the handler bodies swap; these client signatures stay valid
// because the response shape mirrors the production contract from
// SAMCO_STRATEGIES_API_REQUIREMENTS.md sections 4.10-4.12.

export interface SamcoRecoActionResp {
  success: boolean;
  recoId: number;
  mock?: boolean;
  // Entry/exit shape
  entryOrderId?: string;
  exitOrderId?: string;
  orderType?: string;
  exitType?: string;
  filledQty?: number;
  fillPrice?: number;
  status?: string;
  realisedPnlInr?: number;
  enteredAt?: string;
  exitedAt?: string;
  // Revise / update shape
  previousSl?: number;
  newSl?: number;
  previousTarget?: number;
  newTarget?: number;
  changes?: { sl?: { previous: number; new: number };
              target?: { previous: number; new: number } };
  reason?: string;
  updatedAt?: string;
  // Legacy placeholder fields (kept so older callers don't break)
  ok?: boolean;
  placeholder?: boolean;
  action?: string;
  target?: unknown;
  message?: string;
}

export async function updateSamcoReco(
  recoId: number, payload: Record<string, unknown>,
): Promise<SamcoRecoActionResp> {
  return itb.post<SamcoRecoActionResp>(
    `/api/samco/recos/${recoId}/update`, payload,
  );
}

// Take the entry trade on a reco — qty + order type from the dashboard
// "Entry" button. Mock today; real Samco order-place call later.
export async function enterSamcoReco(
  recoId: number,
  payload: { qty: number; orderType?: 'MARKET' | 'LIMIT'; limitPrice?: number },
): Promise<SamcoRecoActionResp> {
  return itb.post<SamcoRecoActionResp>(
    `/api/samco/recos/${recoId}/entry`, payload,
  );
}

// ─── Per-strategy capital budget (BRD 4.2.3) ──────────────────────────
//
// Sets a strategy's allocation mode + value via the existing
// POST /api/allocation/{strategy_id} endpoint. Auto-trader reads this
// at fire-time (entry.place_entry § 3.5) to size lots in fixed_rupee
// mode: qty = floor(remaining_envelope / per_lot_cost). The id passed
// here is the numeric DB id (strip the "s" prefix from PTStrategy.id).
export interface AllocationSnapshot {
  success: boolean;
  total_capital?: number;
  reserve_pct?: number;
  reserve_rupee?: number;
  strategies: Array<{
    id: number; name: string; status: string;
    mode: 'fixed_rupee' | 'percent' | 'equal_weight';
    value: number;
    envelope_rupee: number; envelope_pct: number;
    envelope_used: number; envelope_remaining: number; envelope_used_pct: number;
  }>;
}

export async function setStrategyBudget(
  strategyId: number,
  payload: { mode: 'fixed_rupee' | 'percent' | 'equal_weight'; value: number; reason?: string },
): Promise<AllocationSnapshot> {
  return itb.post<AllocationSnapshot>(
    `/api/allocation/${strategyId}`, payload,
  );
}

// Set / clear the per-strategy total deployment cap. Independent of
// the per-trade budget — works alongside fixed_rupee + percent modes.
// ``total_budget: null`` clears the cap; new entries then only have
// to clear the per-trade limit (if set) and the buying-power gate.
export async function setStrategyTotalBudget(
  strategyId: number,
  payload: { total_budget: number | null; reason?: string },
): Promise<AllocationSnapshot> {
  return itb.post<AllocationSnapshot>(
    `/api/allocation/${strategyId}/total-budget`, payload,
  );
}

// ── Referral program (#10) ────────────────────────────────────────────────
export interface ReferralStats {
  code: string;
  path: string;          // "#/join/<code>"
  referredCount: number;
  rewardMonths: number;
  blurb: string;
}

export async function getReferral(): Promise<ReferralStats> {
  return itb.get<ReferralStats>('/api/referral');
}

export interface ReferralClaimResult {
  success: boolean;
  ok?: boolean;
  reason?: string;
  reward?: string;
}

export async function claimReferral(code: string): Promise<ReferralClaimResult> {
  return itb.post<ReferralClaimResult>('/api/referral/claim', { code });
}

// ── Shadow track record (#5 — agentic-strategy backtest) ──────────────────
export interface ShadowGateRow {
  gate: string; n: number; refusedWinRate: number; avgPnlPct: number;
}
export interface ShadowRecord {
  strategyId: number;
  days: number;
  hasData: boolean;
  note?: string;
  dayFrom?: string;
  dayTo?: string;
  resolved?: number;
  wins?: number;
  losses?: number;
  winRate?: number;
  avgWinPct?: number;
  avgLossPct?: number;
  expectancyPct?: number;
  takenWinRate?: number;
  takenN?: number;
  shadowWinRate?: number;
  shadowN?: number;
  gateValue?: number;
  equityCurve?: Array<{ date: string; dailyPct: number; cumulativePct: number }>;
  byGate?: ShadowGateRow[];
}
export interface ShadowRecordResp {
  success: boolean;
  strategyType: string;
  canCandleBacktest: boolean;
  record: ShadowRecord;
}

export async function getShadowRecord(strategyId: string | number, days = 30): Promise<ShadowRecordResp> {
  return itb.get<ShadowRecordResp>(`/api/strategies/${strategyId}/shadow-record?days=${days}`);
}
