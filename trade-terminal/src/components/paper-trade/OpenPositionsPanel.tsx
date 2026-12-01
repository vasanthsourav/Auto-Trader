// Open positions on the paper desk — combined view of F&O paper positions
// (from /api/positions) AND equity paper holdings (from /api/holdings).
// Tab toggle lets the user switch between segments. Each row exposes a
// one-click Close button that places the opposite-side market order via
// /api/equity/order (equity) or /api/samco3/option-order (F&O).
//
// The Folio dock on the right shows broker-side Samco holdings (live
// account). This panel is paper-trade-only — strategies / manual orders
// landed via this dashboard end up here.

import { Fragment, useCallback, useEffect, useState } from 'react';
import { itb, explainPosition, type PositionExplain, getTradePostmortem, type TradePostmortem,
         getPositionsAdvice, type PositionAdvice,
         getPositionsResearch, type PositionResearch,
         getTradesReport, type TradeReport } from '../../lib/itbApi';
import PayoffChart from './PayoffChart';
import { fmtCcy, fmtNum, fmtPct } from '../primitives/format';

// MCX commodity futures are BUY=LONG / SELL=SHORT (no CE/PE). Options carry
// CE/PE in their symbol. Render an unambiguous direction so a futures row
// doesn't look like a blank option.
function dirLabel(symbol?: string, exchange?: string, side?: string): string {
  const s = (symbol || '').toUpperCase();
  const sd = (side || '').toUpperCase();
  const isOption = s.endsWith('CE') || s.endsWith('PE');
  if ((exchange || '').toUpperCase() === 'MCX' || !isOption) {
    return `${sd} · ${sd === 'BUY' ? 'LONG' : 'SHORT'}`;
  }
  return `${sd} ${s.endsWith('CE') ? 'CE' : 'PE'}`;
}

// Direction as a polished pill — green for long/buy-CE, red for short/sell-PE.
function DirBadge({ symbol, exchange, side }: { symbol?: string; exchange?: string; side?: string }) {
  const s = (symbol || '').toUpperCase();
  const sd = (side || '').toUpperCase();
  const isOption = s.endsWith('CE') || s.endsWith('PE');
  const up = (exchange || '').toUpperCase() === 'MCX' || !isOption
    ? sd === 'BUY'
    : s.endsWith('CE');
  return (
    <span style={{
      display: 'inline-flex', alignItems: 'center',
      padding: '2px 8px', borderRadius: 999, fontSize: 11, fontWeight: 700,
      letterSpacing: '0.02em', whiteSpace: 'nowrap',
      color: up ? 'var(--up)' : 'var(--down)',
      background: up ? 'color-mix(in srgb, var(--up) 14%, transparent)'
                     : 'color-mix(in srgb, var(--down) 14%, transparent)',
      border: `1px solid ${up ? 'color-mix(in srgb, var(--up) 30%, transparent)'
                              : 'color-mix(in srgb, var(--down) 30%, transparent)'}`,
    }}>{dirLabel(symbol, exchange, side)}</span>
  );
}

type Tab = 'fno' | 'spreads' | 'equity' | 'closed' | 'report';

// Credit-spread rows from /api/spreads — the sleeve built for the 90%
// goal was invisible in the dashboard until 2026-07-03.
interface SpreadRow {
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

interface FnoPosition {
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
  // Set when qty is not a whole multiple of the lot — part of the position has
  // already been booked by the partial-target rule. See QtyLotsCell.
  partiallyBooked?: boolean | null;
  lotFraction?: number | null;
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

interface EquityHolding {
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

interface ClosedTrade {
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
  partiallyBooked?: boolean | null;
  lotFraction?: number | null;
  entry: number;
  exitPrice: number;
  entryTime?: string;
  exitTime?: string;
  exitReason?: string;     // SL_HIT | TARGET_HIT | TRAIL_HIT | KILL_ALL | MANUAL_EXIT | ...
  pnl: number;
}

export default function OpenPositionsPanel({ onCountsChange }: {
  onCountsChange?: (counts: { fno: number; equity: number; closed: number; spreads?: number }) => void;
} = {}) {
  const [tab, setTab] = useState<Tab>('fno');
  const [fno, setFno] = useState<FnoPosition[] | null>(null);
  const [eq, setEq] = useState<EquityHolding[] | null>(null);
  const [closed, setClosed] = useState<ClosedTrade[] | null>(null);
  const [spreadsOpen, setSpreadsOpen] = useState<SpreadRow[] | null>(null);
  const [spreadsClosed, setSpreadsClosed] = useState<SpreadRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [cash, setCash] = useState<{ locked: number; available_cash: number; current_corpus: number; open_positions: number } | null>(null);
  // Hold/exit advisory, keyed by positionId. Fetched alongside positions so the
  // verdict updates on the same 3s cadence as the LTP it is derived from.
  const [advice, setAdvice] = useState<Record<string, PositionAdvice>>({});
  // AI narrative, on its own slow cadence — see the research endpoint's note.
  const [research, setResearch] = useState<Record<string, PositionResearch>>({});
  // News-evidence report — loaded only when its tab is opened.
  const [report, setReport] = useState<TradeReport | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [p, h, sp, adv] = await Promise.all([
        itb.get<{ positions: FnoPosition[]; cash?: { locked: number; available_cash: number; current_corpus: number; open_positions: number } }>('/api/positions'),
        itb.get<{ holdings: EquityHolding[] }>('/api/holdings'),
        itb.get<{ open: SpreadRow[]; closedToday: SpreadRow[] }>('/api/spreads')
          .catch(() => ({ open: [], closedToday: [] })),
        // Advisory is supplementary: never let it fail the whole panel.
        getPositionsAdvice().catch(() => [] as PositionAdvice[]),
      ]);
      setAdvice(Object.fromEntries((adv ?? []).map(a => [a.positionId, a])));
      // /api/positions returns BOTH open positions AND today's closed
      // trades in one array. Split them: open rows go to the F&O tab,
      // closed rows (status==='CLOSED', qty===0) go to the Closed tab.
      // The Closed tab is implicitly today-only because the backend's
      // _todays_closed query filters by DATE(exit_time) = today IST.
      const all = p.positions ?? [];
      const fnoArr = all.filter(x => (x.status !== 'CLOSED') && Math.abs(x.qty ?? 0) > 0);
      const closedArr: ClosedTrade[] = all
        .filter(x => x.status === 'CLOSED')
        .map(x => ({
          id: x.id ?? `${x.symbol}-${x.exitTime ?? ''}`,
          symbol: x.symbol,
          displaySymbol: x.displaySymbol,
          exchange: x.exchange,
          product: x.product,
          side: x.side ?? '—',
          qty: x.openQty ?? x.qty ?? 0,
          lotSize: x.lotSize,
          lots: x.lots,
          partiallyBooked: x.partiallyBooked,
          lotFraction: x.lotFraction,
          entry: x.entry ?? 0,
          exitPrice: x.exitPrice ?? x.ltp ?? 0,
          entryTime: x.entryTime,
          exitTime: x.exitTime,
          exitReason: x.exitReason,
          pnl: x.realised ?? x.pnl ?? 0,
        }));
      const eqArr = (h.holdings ?? []).filter(x => (x.qty ?? 0) > 0);
      setFno(fnoArr);
      setEq(eqArr);
      setClosed(closedArr);
      setCash(p.cash ?? null);
      setSpreadsOpen(sp.open ?? []);
      setSpreadsClosed(sp.closedToday ?? []);
      onCountsChange?.({
        fno: fnoArr.length, equity: eqArr.length,
        closed: closedArr.length + (sp.closedToday?.length ?? 0),
        spreads: sp.open?.length ?? 0,
      });
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  // AI narrative refreshes every 3 MINUTES, not every 3 seconds. The service
  // caches on (positionId, verdict) so an unchanged position costs nothing;
  // this cadence exists so a verdict flip surfaces reasonably promptly without
  // billing the user's AI budget for a paragraph that hasn't changed.
  useEffect(() => {
    const pull = () => {
      if (document.hidden) return;
      getPositionsResearch()
        .then(rs => setResearch(Object.fromEntries(rs.map(r => [r.positionId, r]))))
        .catch(() => { /* enrichment is optional; advisory stands alone */ });
    };
    pull();
    const id = setInterval(pull, 180000);
    return () => clearInterval(id);
  }, []);

  // Poll every 3 s while the tab is visible so LTPs and unrealised P&L
  // update live (no WebSocket from Samco's GraphQL; the server enriches
  // each fetch with fresh LTPs from the monitor, refreshed every 5s).
  // When the user tabs away we pause polling to spare the backend.
  useEffect(() => {
    load();
    let id: ReturnType<typeof setInterval> | null = null;
    const start = () => {
      if (id != null) return;
      id = setInterval(() => {
        if (!document.hidden) load();
      }, 3000);
    };
    const stop = () => { if (id != null) { clearInterval(id); id = null; } };
    const onVis = () => { document.hidden ? stop() : start(); };
    start();
    document.addEventListener('visibilitychange', onVis);
    return () => {
      stop();
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [load]);

  async function closeEquity(h: EquityHolding) {
    if (busyId) return;
    const qty = (h.qty ?? 0);
    if (qty <= 0) return;
    if (!confirm(`Sell ${qty} × ${h.symbol} at market? (paper trade)`)) return;
    setBusyId(`eq-${h.id}`); setError(null);
    try {
      await itb.post('/api/equity/order', {
        symbol: h.symbol, side: 'SELL', qty,
        product: h.product || 'CNC', order_type: 'MARKET', exchange: h.exchange || 'NSE',
      });
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId(null);
    }
  }

  async function closeFno(p: FnoPosition) {
    if (busyId) return;
    const qty = Math.abs(p.qty ?? 0);
    if (qty <= 0) return;
    const oppSide = (p.side || 'BUY').toUpperCase() === 'BUY' ? 'SELL' : 'BUY';
    if (!confirm(`${oppSide} ${qty} × ${p.symbol} at market? (paper trade)`)) return;
    setBusyId(`fno-${p.symbol}`); setError(null);
    try {
      await itb.post('/api/samco3/option-order', {
        symbol: p.symbol, side: oppSide, qty,
        exchange: p.exchange || 'NFO', product: p.product || 'MIS',
      });
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId(null);
    }
  }

  const fnoCount = fno?.length ?? 0;
  const eqCount = eq?.length ?? 0;
  const closedCount = closed?.length ?? 0;
  const spreadCount = spreadsOpen?.length ?? 0;
  // Number() everywhere — MySQL DECIMAL fields arrive as STRINGS over
  // JSON ("501.90"); naive + produced "Realised: ₹NaN" (2026-07-03).
  const spreadClosedPnl = (spreadsClosed ?? []).reduce((a, s) => a + (Number(s.pnl) || 0), 0);
  const totalRealised = (closed ?? []).reduce((a, t) => a + (Number(t.pnl) || 0), 0) + spreadClosedPnl;

  const TABS: { id: Tab; label: string; count: number }[] = [
    { id: 'fno',     label: 'F&O',     count: fnoCount },
    { id: 'spreads', label: 'Spreads', count: spreadCount },
    { id: 'equity',  label: 'Equity',  count: eqCount },
    { id: 'closed',  label: 'Closed',  count: closedCount + (spreadsClosed?.length ?? 0) },
    { id: 'report',  label: 'Why we traded', count: report?.summary.trades ?? 0 },
  ];

  // "How much is in the market right now" — capital tied up in open trades
  // (backend-computed margin/premium) + the defined worst-case risk of the
  // open spread book, and what's still free to deploy.
  const deployed = Number(cash?.locked ?? 0);
  const available = Number(cash?.available_cash ?? 0);
  const spreadRisk = (spreadsOpen ?? []).reduce((a, s) => a + (Number(s.max_loss) || 0), 0);

  return (
    <div>
      {(deployed > 0 || spreadRisk > 0 || available > 0) && (
        <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap', alignItems: 'baseline', padding: '11px 16px', borderBottom: '1px solid var(--line)', fontSize: 12 }}>
          <span title="Capital currently tied up in your open positions (premium + margin)">
            <b style={{ fontSize: 14 }}>{fmtCcy(deployed)}</b> <span style={{ color: 'var(--mute)' }}>deployed in {cash?.open_positions ?? fnoCount} open trade{(cash?.open_positions ?? fnoCount) === 1 ? '' : 's'}</span>
          </span>
          {spreadRisk > 0 && (
            <span title="Worst-case loss if every open spread hit its max loss — spreads are defined-risk">
              <b style={{ fontSize: 14, color: 'var(--down)' }}>{fmtCcy(spreadRisk)}</b> <span style={{ color: 'var(--mute)' }}>max spread risk</span>
            </span>
          )}
          <span style={{ marginLeft: 'auto', color: 'var(--mute)' }}>
            {fmtCcy(available)} <span style={{ opacity: 0.8 }}>available</span>
          </span>
        </div>
      )}
      {/* Tabs — combined count per segment + closed-trades log. */}
      <div style={{ display: 'flex', gap: 4, padding: '8px 16px 0', borderBottom: '1px solid var(--line)' }}>
        {TABS.map(t => (
          <button
            key={t.id}
            onClick={() => {
              setTab(t.id);
              if (t.id === 'report') {
                getTradesReport().then(setReport).catch(() => setReport(null));
              }
            }}
            style={{
              padding: '6px 12px', fontSize: 12,
              fontWeight: tab === t.id ? 600 : 500,
              color: tab === t.id ? 'var(--ink)' : 'var(--ink-3)',
              borderBottom: tab === t.id ? '2px solid var(--ink)' : '2px solid transparent',
              marginBottom: -1, background: 'none', cursor: 'pointer',
            }}
          >
            {t.label} ({t.count})
          </button>
        ))}
        {/* Aggregate realised P&L — sits on the right edge of the tab
            bar so the user always sees their cumulative closed-trade
            outcome regardless of which tab is active. */}
        {closedCount > 0 && (
          <span style={{
            marginLeft: 'auto', alignSelf: 'center',
            fontSize: 11, fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"',
            color: totalRealised >= 0 ? 'var(--up)' : 'var(--down)',
            fontWeight: 500,
          }}>
            Realised: {totalRealised >= 0 ? '+' : ''}{fmtCcy(totalRealised)}
          </span>
        )}
      </div>

      {error && <div style={{ padding: 12, fontSize: 11, color: 'var(--down)' }}>{error}</div>}

      {tab === 'fno' && <FnoTable rows={fno} busyId={busyId} onClose={closeFno} advice={advice} research={research} />}
      {/* Spreads tab shows OPEN only — closed spreads live in the Closed
          tab with everything else (they appeared in both until 2026-07-03). */}
      {tab === 'spreads' && <SpreadsTable open={spreadsOpen} />}
      {tab === 'equity' && <EquityTable rows={eq} busyId={busyId} onClose={closeEquity} />}
      {tab === 'report' && <TradeReportPanel r={report} />}
      {tab === 'closed' && (
        <ClosedTable totalPnl={totalRealised} rows={closed === null ? null : [
          ...closed,
          // Closed SPREADS belong in this table too — the tab count
          // includes them, so the rows must as well (user caught the
          // "Closed (3) but 2 rows" mismatch, 2026-07-03).
          ...(spreadsClosed ?? []).map((s): ClosedTrade => ({
            id: `spread-${s.id}`,
            symbol: `${s.underlying} ${s.type === 'bull_put' ? 'Bull Put' : s.type === 'bear_call' ? 'Bear Call' : 'Iron Condor'}${s.legsText ? ' · ' + s.legsText : ''}`,
            side: 'SPREAD',
            qty: Number(s.lots) || 0,
            lots: Number(s.lots) || null,
            entry: Number(s.credit) || 0,
            exitPrice: 0,
            entryTime: s.entry_time,
            exitTime: s.exit_time,
            exitReason: s.exit_reason,
            pnl: Number(s.pnl) || 0,
          })),
        ]} />
      )}
    </div>
  );
}

// Credit-spread book — OPEN spreads only; closed ones live in the Closed
// tab with every other exit. Read-only: exits are the engine's job
// (profit-take 50% credit / stop 2× / expiry sweep).
function SpreadsTable({ open }: {
  open: SpreadRow[] | null;
}) {
  const [whyOpen, setWhyOpen] = useState<string | null>(null);
  const [payoffOpen, setPayoffOpen] = useState<string | null>(null);
  const [whyData, setWhyData] = useState<Record<string, PositionExplain & { loading?: boolean }>>({});
  const toggleWhy = async (id: string) => {
    if (whyOpen === id) { setWhyOpen(null); return; }
    setWhyOpen(id);
    if (!whyData[id]) {
      setWhyData(d => ({ ...d, [id]: { ai: true, loading: true } }));
      try {
        const r = await explainPosition(`spread:${id}`);
        setWhyData(d => ({ ...d, [id]: r }));
      } catch {
        setWhyData(d => ({ ...d, [id]: { ai: true, why: 'Could not load the explanation right now.' } }));
      }
    }
  };
  const label = (t: string) =>
    t === 'bull_put' ? 'Bull Put' : t === 'bear_call' ? 'Bear Call'
    : t === 'iron_condor' ? 'Iron Condor' : t;
  // MySQL DECIMALs serialize as strings — coerce before any math/format.
  const n = (v: unknown) => Number(v) || 0;
  if ((open?.length ?? 0) === 0) {
    return <div style={{ padding: 16, fontSize: 12, color: 'var(--mute)' }}>
      No open spreads right now. The sleeve opens defined-risk credit spreads
      from index signals and regime scans inside its entry windows; today's
      closed ones are in the Closed tab.
    </div>;
  }
  return (
    <table className="tbl">
      <thead>
        <tr>
          <th>SPREAD</th><th className="num">LOTS</th><th className="num">CREDIT</th>
          <th className="num">MAX P/L</th><th>BREAKEVEN</th><th className="num">P&amp;L</th><th>STATUS</th>
        </tr>
      </thead>
      <tbody>
        {(open ?? []).map(s => {
          const sid = String(s.id);
          return (
          <Fragment key={`o-${sid}`}>
          <tr>
            <td>
              <strong>{s.underlying}</strong> {label(s.type)} <span style={{ color: 'var(--mute)', fontSize: 10 }}>{s.expiry}</span>
              {s.legsText && (
                <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 2, whiteSpace: 'nowrap' }}>{s.legsText}</div>
              )}
            </td>
            <td className="num">{n(s.lots)}</td>
            <td className="num">{n(s.credit).toFixed(2)}</td>
            <td className="num" style={{ fontSize: 11 }}>
              <span style={{ color: 'var(--up)' }}>+{Math.round(n(s.max_profit))}</span>
              {' / '}
              <span style={{ color: 'var(--down)' }}>−{Math.round(n(s.max_loss))}</span>
            </td>
            <td className="mono" style={{ fontSize: 11 }}>{s.breakevens || '—'}</td>
            <td className="num" style={{ color: n(s.unrealised) >= 0 ? 'var(--up)' : 'var(--down)' }}>
              {n(s.unrealised) >= 0 ? '+' : ''}{fmtCcy(n(s.unrealised))}
            </td>
            <td>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                <span style={{ fontSize: 10, fontWeight: 600, color: 'var(--info)' }}>OPEN</span>
                <button className="btn-secondary" style={{ fontSize: 10, padding: '2px 8px' }}
                  onClick={() => setPayoffOpen(p => p === sid ? null : sid)} title="Payoff at expiry">
                  {payoffOpen === sid ? 'Hide' : '📈 Payoff'}
                </button>
                <button className="btn-secondary" style={{ fontSize: 10, padding: '2px 8px' }}
                  onClick={() => toggleWhy(sid)} title="Why did the engine open this spread?">
                  {whyOpen === sid ? 'Hide' : 'Why?'}
                </button>
              </div>
            </td>
          </tr>
          {payoffOpen === sid && (
            <tr>
              <td colSpan={7} style={{ padding: '8px 14px 14px', background: 'var(--paper-2)' }}>
                <PayoffChart type={s.type} breakevens={s.breakevens}
                  maxProfit={n(s.max_profit)} maxLoss={n(s.max_loss)} />
              </td>
            </tr>
          )}
          {whyOpen === sid && (
            <tr>
              <td colSpan={7} style={{ padding: '4px 12px 12px', background: 'var(--paper-2)' }}>
                {(() => {
                  const w = whyData[sid];
                  if (!w || w.loading) return <span style={{ fontSize: 12, color: 'var(--mute)' }}>Thinking…</span>;
                  if (w.ai === false) return (
                    <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start', padding: '8px 10px', borderRadius: 10, border: '1px solid var(--accent-border)', background: 'var(--accent-tint)' }}>
                      <span style={{ fontSize: 15 }}>🔒</span>
                      <div style={{ fontSize: 12, color: 'var(--ink-2)', lineHeight: 1.5 }}>{w.upsell}</div>
                    </div>
                  );
                  return (
                    <div style={{ fontSize: 12.5, color: 'var(--ink)', lineHeight: 1.55, display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                      <span style={{ fontSize: 13 }}>🤖</span>
                      <div>{w.strategy && <span style={{ fontWeight: 600 }}>{w.strategy}: </span>}{w.why}</div>
                    </div>
                  );
                })()}
              </td>
            </tr>
          )}
          </Fragment>
          );
        })}
      </tbody>
    </table>
  );
}

// Two-line qty cell: "N lots" prominent + "(Q contracts)" muted below.
// Falls back to a plain qty when lotSize wasn't recorded (legacy rows
// pre-2026-05-25 lack the lot_size column). Used in both the open-
// positions table and the closed-trades table.
function QtyLotsCell({ qty, lotSize, lots, partiallyBooked, lotFraction }: {
  qty: number;
  lotSize?: number | null;
  lots?: number | null;
  // The caller has been passing these two since partial booking shipped; they
  // were simply never declared, which is what broke `npm run build`. A row that
  // has booked half is materially different from one that has not, so show it
  // rather than dropping the information on the floor.
  partiallyBooked?: boolean | null;
  lotFraction?: number | null;
}) {
  const part = partiallyBooked ? (
    <div style={{ fontSize: 10, color: 'var(--accent, #9a6b00)', fontWeight: 700 }}>
      part-booked{lotFraction ? ` · ${lotFraction} left` : ''}
    </div>
  ) : null;
  if (!lotSize || !lots) {
    return <td className="num">{qty}{part}</td>;
  }
  return (
    <td className="num">
      <div style={{ fontWeight: 600 }}>{lots} lot{lots === 1 ? '' : 's'}</div>
      <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 1 }}>
        ×{lotSize} = {qty}
      </div>
      {part}
    </td>
  );
}

function FnoTable({ rows, busyId, onClose, advice, research }: {
  rows: FnoPosition[] | null;
  busyId: string | null;
  onClose: (p: FnoPosition) => void;
  advice: Record<string, PositionAdvice>;
  research: Record<string, PositionResearch>;
}) {
  // AI "why this trade" — expands a plain-English explanation per position
  // (gated server-side by the Managed AI add-on; non-subscribers see an upsell).
  const [whyOpen, setWhyOpen] = useState<string | null>(null);
  const [whyData, setWhyData] = useState<Record<string, PositionExplain & { loading?: boolean }>>({});
  const toggleWhy = async (p: FnoPosition) => {
    const id = String(p.id ?? p.symbol);
    if (whyOpen === id) { setWhyOpen(null); return; }
    setWhyOpen(id);
    if (!whyData[id]) {
      setWhyData(d => ({ ...d, [id]: { ai: true, loading: true } }));
      try {
        const r = await explainPosition(String(p.id ?? ''));
        setWhyData(d => ({ ...d, [id]: r }));
      } catch {
        setWhyData(d => ({ ...d, [id]: { ai: true, why: 'Could not load the explanation right now.' } }));
      }
    }
  };
  if (rows === null) return <Row>Loading…</Row>;
  if (rows.length === 0) return <Row>No open F&O positions. Open one from the option chain or via the chat agent.</Row>;
  return (
    <table className="tbl">
      <thead>
        <tr>
          <th>Symbol</th>
          <th>Side</th>
          <th style={{ textAlign: 'right' }}>Qty</th>
          <th style={{ textAlign: 'right' }}>Entry</th>
          <th style={{ textAlign: 'right' }}>LTP</th>
          <th style={{ textAlign: 'right' }}>SL / Target</th>
          <th style={{ textAlign: 'right' }}>Unrealised</th>
          <th />
        </tr>
      </thead>
      <tbody>
        {rows.map(p => {
          const u = p.unrealised ?? 0;
          const win = u >= 0;
          // API doesn't ship unrealised_pct — compute from entry × qty.
          const invested = (p.entry ?? 0) * (p.qty ?? 0);
          const uPct = invested > 0 ? (u / invested) * 100 : null;
          const rowId = String(p.id ?? p.symbol);
          return (
            <Fragment key={rowId}>
            <tr>
              <td style={{ fontWeight: 500 }}>
                {p.displaySymbol || p.symbol}
                {p.exchange && p.exchange !== 'NFO' && (
                  <span
                    title={`Traded on ${p.exchange}`}
                    style={{
                      fontSize: 9, fontWeight: 700,
                      marginLeft: 6, padding: '1px 5px',
                      borderRadius: 4, letterSpacing: '0.04em',
                      background: p.exchange === 'MCX'
                        ? 'color-mix(in oklab, var(--accent, #e35b2d) 18%, transparent)'
                        : 'var(--paper-2)',
                      color: p.exchange === 'MCX' ? 'var(--accent, #e35b2d)' : 'var(--mute)',
                    }}
                  >{p.exchange}</span>
                )}
              </td>
              <td><DirBadge symbol={p.symbol} exchange={p.exchange} side={p.side} /></td>
              <QtyLotsCell qty={p.qty} lotSize={p.lotSize} lots={p.lots} />
              <td className="num">{p.entry != null ? fmtNum(p.entry) : '—'}</td>
              <td className="num">
                {p.ltp != null ? fmtNum(p.ltp) : '—'}
                {p.ltp_source === 'intrinsic' && (
                  <span title="Samco isn't quoting this contract — value estimated from underlying spot (intrinsic only, no time premium)"
                    style={{ fontSize: 9, padding: '0 4px', marginLeft: 4, borderRadius: 99, background: 'var(--accent-tint)', color: 'var(--ink)' }}>
                    est
                  </span>
                )}
                {p.ltp_source === 'stale' && (
                  <span title="No live quote available — showing cached value from order time"
                    style={{ fontSize: 9, padding: '0 4px', marginLeft: 4, borderRadius: 99, background: 'var(--paper-2)', color: 'var(--mute)' }}>
                    stale
                  </span>
                )}
              </td>
              <td className="num" style={{ fontSize: 11, lineHeight: 1.4 }}>
                {/* SL stack — base SL above, trail SL below (when active).
                    Trail SL appears in green when active because it
                    locks in profit; the base SL line dims to grey so
                    the active line is what catches the eye. */}
                <div style={{ color: p.trailActive ? 'var(--mute)' : 'inherit' }}>
                  {p.sl != null ? `SL ${fmtNum(p.sl)}` : '—'}
                </div>
                {p.trailSL != null && p.trailActive && (
                  <div style={{ color: 'var(--up)', fontWeight: 500 }}>
                    Trail {fmtNum(p.trailSL)}
                  </div>
                )}
                <div>
                  {p.target != null ? `TGT ${fmtNum(p.target)}` : ''}
                </div>
                {p.peakLTP != null && p.peakLTP !== p.entry && (
                  <div style={{ color: 'var(--mute)', fontSize: 10 }}>
                    peak {fmtNum(p.peakLTP)}
                  </div>
                )}
              </td>
              <td className="num" style={{ color: win ? 'var(--up)' : 'var(--down)' }}>
                {win ? '+' : ''}{fmtCcy(u)}
                {uPct != null && <span style={{ fontSize: 10, marginLeft: 4 }}>{fmtPct(uPct)}</span>}
              </td>
              <td>
                <div style={{ display: 'flex', gap: 6, justifyContent: 'flex-end' }}>
                  <button
                    className="btn-secondary"
                    style={{ fontSize: 10, padding: '2px 8px' }}
                    onClick={() => toggleWhy(p)}
                    title="Why did the engine open this trade?"
                  >{whyOpen === rowId ? 'Hide' : 'Why?'}</button>
                  <button
                    className="btn-secondary"
                    style={{ fontSize: 10, padding: '2px 8px' }}
                    disabled={busyId === `fno-${p.symbol}`}
                    onClick={() => onClose(p)}
                  >{busyId === `fno-${p.symbol}` ? '…' : 'Close'}</button>
                </div>
              </td>
            </tr>
            {advice[rowId] && (
              <tr>
                <td colSpan={8} style={{ padding: '0 12px 10px' }}>
                  <PositionAdviceBlock a={advice[rowId]} r={research[rowId]} />
                </td>
              </tr>
            )}
            {whyOpen === rowId && (
              <tr>
                <td colSpan={8} style={{ padding: '4px 12px 12px', background: 'var(--paper-2)' }}>
                  {(() => {
                    const w = whyData[rowId];
                    if (!w || w.loading) return <span style={{ fontSize: 12, color: 'var(--mute)' }}>Thinking…</span>;
                    if (w.ai === false) return (
                      <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start', padding: '8px 10px', borderRadius: 10, border: '1px solid var(--accent-border)', background: 'var(--accent-tint)' }}>
                        <span style={{ fontSize: 15 }}>🔒</span>
                        <div style={{ fontSize: 12, color: 'var(--ink-2)', lineHeight: 1.5 }}>{w.upsell}</div>
                      </div>
                    );
                    return (
                      <div style={{ fontSize: 12.5, color: 'var(--ink)', lineHeight: 1.55, display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                        <span style={{ fontSize: 13 }}>🤖</span>
                        <div>{w.strategy && <span style={{ fontWeight: 600 }}>{w.strategy}: </span>}{w.why}</div>
                      </div>
                    );
                  })()}
                </td>
              </tr>
            )}
            </Fragment>
          );
        })}
      </tbody>
    </table>
  );
}

/**
 * The hold/exit advisory shown under every open position.
 *
 * Always visible rather than behind a "Why?" click, and deliberately so: 63% of
 * closed live positions were exited by hand outside the system. A reason the
 * user has to go looking for is a reason they act without. The verdict is the
 * headline; the reasons underneath are what make it trustworthy rather than
 * oracular — every line is derived from a value the engine actually holds.
 */
function PositionAdviceBlock({ a, r }: { a: PositionAdvice; r?: PositionResearch }) {
  const palette: Record<string, { fg: string; bg: string; label: string }> = {
    HOLD: { fg: 'var(--up, #0b7a5e)',   bg: 'color-mix(in oklab, var(--up, #0b7a5e) 12%, transparent)',   label: 'HOLD' },
    TRIM: { fg: 'var(--warn, #a8730a)', bg: 'color-mix(in oklab, var(--warn, #a8730a) 14%, transparent)', label: 'TAKE PART' },
    EXIT: { fg: 'var(--down, #b8352c)', bg: 'color-mix(in oklab, var(--down, #b8352c) 12%, transparent)', label: 'EXIT' },
  };
  const v = palette[a.verdict] ?? palette.HOLD;
  const dot = (tone: string) =>
    tone === 'good' ? 'var(--up, #0b7a5e)'
      : tone === 'bad' ? 'var(--down, #b8352c)'
      : 'var(--mute, #6b7686)';
  return (
    <div style={{
      border: '1px solid var(--rule, #e3e7ee)', borderRadius: 10,
      padding: '9px 12px', background: 'var(--paper-2)',
      display: 'flex', gap: 12, alignItems: 'flex-start',
    }}>
      <span style={{
        flex: '0 0 auto', fontSize: 10, fontWeight: 800, letterSpacing: '.06em',
        padding: '3px 8px', borderRadius: 6, color: v.fg, background: v.bg,
        whiteSpace: 'nowrap',
      }}>{v.label}</span>
      <div style={{ minWidth: 0 }}>
        <div style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink)', marginBottom: 4 }}>
          {a.headline}
          <span style={{ fontWeight: 500, color: 'var(--mute)', marginLeft: 8, fontSize: 11 }}>
            {a.confidence}% confidence
          </span>
        </div>
        <ul style={{ margin: 0, padding: 0, listStyle: 'none', display: 'grid', gap: 3 }}>
          {a.reasons.map((r, i) => (
            <li key={i} style={{
              fontSize: 11.5, lineHeight: 1.5, color: 'var(--ink-2, #3f4a5c)',
              display: 'flex', gap: 7, alignItems: 'baseline',
            }}>
              <span aria-hidden style={{
                flex: '0 0 auto', width: 5, height: 5, borderRadius: '50%',
                background: dot(r.tone), transform: 'translateY(-1px)',
              }} />
              <span>{r.text}</span>
            </li>
          ))}
        </ul>
        {r?.narrative && (
          <div style={{
            marginTop: 8, paddingTop: 8,
            borderTop: '1px dashed var(--rule, #e3e7ee)',
          }}>
            <div style={{
              fontSize: 11.5, lineHeight: 1.55, color: 'var(--ink-2, #3f4a5c)',
              display: 'flex', gap: 7, alignItems: 'flex-start',
            }}>
              <span aria-hidden style={{ fontSize: 12, flex: '0 0 auto' }}>🤖</span>
              <span>{r.narrative}</span>
            </div>
            {r.headlines?.length > 0 && (
              // The sources the narrative was built from. Shown so the user can
              // check the claim rather than take it on trust — the entire point
              // of the feature is confidence that survives scrutiny.
              <ul style={{
                margin: '6px 0 0 19px', padding: 0, listStyle: 'none',
                display: 'grid', gap: 2,
              }}>
                {r.headlines.slice(0, 3).map((h, i) => (
                  <li key={i} style={{ fontSize: 10.5, color: 'var(--mute, #6b7686)', lineHeight: 1.45 }}>
                    {h.source && <span style={{ fontWeight: 600 }}>{h.source}: </span>}{h.title}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

/**
 * "Why we traded" — the news evidence behind each of today's live trades.
 *
 * The strategy is news-driven, so the headline that caused a trade IS the
 * product. Signals carried a `drivers` array in memory and it was discarded at
 * entry, leaving only a 500-char summary; positions now persist the full set and
 * this renders it.
 *
 * Trades opened before that change show "evidence not recorded" rather than a
 * reconstructed rationale — a plausible-looking but invented reason next to a
 * real trade is precisely the thing this feature exists to prevent.
 */
function TradeReportPanel({ r }: { r: TradeReport | null }) {
  if (r === null) return <Row>Loading report…</Row>;
  if (!r.trades.length) return <Row>No live trades today.</Row>;
  const s = r.summary;
  const chip = (label: string, value: number, tone: 'good' | 'mute' | 'warn') => (
    <span style={{
      fontSize: 11, fontWeight: 600, padding: '4px 9px', borderRadius: 999,
      color: tone === 'good' ? 'var(--up, #0b7a5e)' : tone === 'warn' ? 'var(--warn, #a8730a)' : 'var(--mute)',
      background: tone === 'good'
        ? 'color-mix(in oklab, var(--up, #0b7a5e) 12%, transparent)'
        : tone === 'warn'
          ? 'color-mix(in oklab, var(--warn, #a8730a) 14%, transparent)'
          : 'var(--paper-2)',
    }}>{label} {value}</span>
  );
  return (
    <div style={{ padding: '10px 12px', display: 'grid', gap: 10 }}>
      <div style={{ display: 'flex', gap: 7, flexWrap: 'wrap', alignItems: 'center' }}>
        {chip('Trades', s.trades, 'mute')}
        {chip('News-led', s.newsLed, s.newsLed > 0 ? 'good' : 'mute')}
        {chip('Price-action-led', s.priceActionLed, 'mute')}
        {s.driversMissing > 0 && chip('Evidence missing', s.driversMissing, 'warn')}
      </div>

      {r.trades.map(t => (
        <div key={t.id} style={{
          border: '1px solid var(--rule, #e3e7ee)', borderRadius: 10,
          padding: '10px 12px', background: 'var(--paper-2)',
        }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
            <span style={{ fontWeight: 600, fontSize: 13 }}>
              {t.symbol}
              <span style={{ fontWeight: 500, color: 'var(--mute)', marginLeft: 8, fontSize: 11 }}>
                {t.side} {t.qty} @ {t.entry ?? '—'}
                {t.status === 'CLOSED' && t.exit != null && ` → ${t.exit}`}
              </span>
            </span>
            {t.pnl != null && (
              <span style={{
                fontWeight: 700, fontSize: 13, fontVariantNumeric: 'tabular-nums',
                color: t.pnl >= 0 ? 'var(--up, #0b7a5e)' : 'var(--down, #b8352c)',
              }}>{t.pnl >= 0 ? '+' : ''}{t.pnl.toLocaleString('en-IN')}</span>
            )}
          </div>

          {t.whySummary && (
            <div style={{ fontSize: 12, color: 'var(--ink)', marginTop: 6, lineHeight: 1.5 }}>
              {t.whySummary}
            </div>
          )}

          {!t.driversAvailable && (
            <div style={{ fontSize: 11, color: 'var(--mute)', marginTop: 6, fontStyle: 'italic' }}>
              Evidence not recorded — this trade opened before per-trade driver
              capture. Not reconstructed.
            </div>
          )}

          {t.newsDrivers.length > 0 && (
            <DriverList label="News that drove it" items={t.newsDrivers} strong />
          )}
          {t.priceActionDrivers.length > 0 && (
            <DriverList label="Price action" items={t.priceActionDrivers} />
          )}
          {t.relatedNewsNow.length > 0 && (
            <DriverList label="Headlines on this name now (context, not the entry reason)"
                        items={t.relatedNewsNow} />
          )}
        </div>
      ))}
    </div>
  );
}

function DriverList({ label, items, strong }: {
  label: string;
  items: { title?: string; source?: string; score?: number | null; published?: string }[];
  strong?: boolean;
}) {
  return (
    <div style={{ marginTop: 8 }}>
      <div style={{
        fontSize: 9.5, fontWeight: 700, letterSpacing: '.07em', textTransform: 'uppercase',
        color: strong ? 'var(--accent, #1f4fd8)' : 'var(--mute)', marginBottom: 4,
      }}>{label}</div>
      <ul style={{ margin: 0, padding: 0, listStyle: 'none', display: 'grid', gap: 3 }}>
        {items.slice(0, 5).map((d, i) => (
          <li key={i} style={{ fontSize: 11.5, lineHeight: 1.5, color: 'var(--ink-2, #3f4a5c)' }}>
            {d.source && <span style={{ fontWeight: 600 }}>{d.source}: </span>}
            {d.title}
            {d.score != null && (
              <span style={{
                marginLeft: 6, fontSize: 10, fontVariantNumeric: 'tabular-nums',
                color: d.score >= 0 ? 'var(--up, #0b7a5e)' : 'var(--down, #b8352c)',
              }}>({d.score >= 0 ? '+' : ''}{Number(d.score).toFixed(1)})</span>
            )}
            {d.published && (
              <span style={{ marginLeft: 6, fontSize: 10, color: 'var(--mute)' }}>{d.published}</span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

function EquityTable({ rows, busyId, onClose }: {
  rows: EquityHolding[] | null;
  busyId: string | null;
  onClose: (h: EquityHolding) => void;
}) {
  if (rows === null) return <Row>Loading…</Row>;
  if (rows.length === 0) return <Row>No equity holdings. Place a buy from the chart or chat.</Row>;
  return (
    <table className="tbl">
      <thead>
        <tr>
          <th>Symbol</th>
          <th>Product</th>
          <th style={{ textAlign: 'right' }}>Qty</th>
          <th style={{ textAlign: 'right' }}>Avg</th>
          <th style={{ textAlign: 'right' }}>LTP</th>
          <th style={{ textAlign: 'right' }}>P&amp;L</th>
          <th style={{ textAlign: 'right' }}>%</th>
          <th />
        </tr>
      </thead>
      <tbody>
        {rows.map(h => {
          const win = (h.pnl ?? 0) >= 0;
          return (
            <tr key={h.id}>
              <td style={{ fontWeight: 500 }}>{h.symbol}</td>
              <td style={{ fontSize: 11, color: 'var(--ink-2)' }}>
                {h.product}{h.t1_qty ? ` · T1:${h.t1_qty}` : ''}
              </td>
              <td className="num">{h.qty}</td>
              <td className="num">{h.avg_price != null ? fmtNum(h.avg_price) : '—'}</td>
              <td className="num">{h.ltp != null ? fmtNum(h.ltp) : '—'}</td>
              <td className="num" style={{ color: win ? 'var(--up)' : 'var(--down)' }}>
                {h.pnl == null ? '—' : (win ? '+' : '') + fmtCcy(h.pnl)}
              </td>
              <td className="num" style={{ color: win ? 'var(--up)' : 'var(--down)' }}>
                {h.pnl_pct == null ? '—' : fmtPct(h.pnl_pct)}
              </td>
              <td>
                <button
                  className="btn-secondary"
                  style={{ fontSize: 10, padding: '2px 8px' }}
                  disabled={busyId === `eq-${h.id}` || (h.qty ?? 0) <= 0}
                  onClick={() => onClose(h)}
                >{busyId === `eq-${h.id}` ? '…' : 'Sell'}</button>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function Row({ children }: { children: React.ReactNode }) {
  return <div style={{ padding: 16, fontSize: 12, color: 'var(--mute)' }}>{children}</div>;
}

// Closed trades — paper_trades rows (positions that have exited). One
// row per closed trade with its realised P&L; footer shows the running
// total + win/loss counts. Sorted newest exit first by the API.
function LessonCard({ d }: { d: TradePostmortem }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, fontSize: 12.5, maxWidth: 640 }}>
      <div><b>Setup:</b> {d.setup}</div>
      <div><b>What happened:</b> {d.outcome}</div>
      <div style={{
        padding: '9px 11px', borderRadius: 9, lineHeight: 1.5,
        background: d.win ? 'color-mix(in srgb, var(--accent) 8%, transparent)' : 'color-mix(in srgb, var(--down) 6%, transparent)',
        border: `1px solid ${d.win ? 'color-mix(in srgb, var(--accent) 25%, transparent)' : 'color-mix(in srgb, var(--down) 20%, transparent)'}`,
      }}>
        <span style={{ marginRight: 6 }}>{d.ai ? '🤖' : '🎓'}</span>{d.lesson}
      </div>
      {d.upsell && <div style={{ fontSize: 11, color: '#047857' }}>🔒 {d.upsell}</div>}
    </div>
  );
}

function ClosedTable({ rows, totalPnl }: {
  rows: ClosedTrade[] | null;
  totalPnl: number;
}) {
  const [openLesson, setOpenLesson] = useState<string | number | null>(null);
  const [pm, setPm] = useState<Record<string, TradePostmortem>>({});
  const [loadingId, setLoadingId] = useState<string | number | null>(null);

  const toggleLesson = useCallback(async (id: string | number) => {
    if (openLesson === id) { setOpenLesson(null); return; }
    setOpenLesson(id);
    if (!pm[String(id)]) {
      setLoadingId(id);
      try {
        const r = await getTradePostmortem(id);
        setPm(p => ({ ...p, [String(id)]: r }));
      } catch { /* leave undefined → "no lesson" */ }
      finally { setLoadingId(null); }
    }
  }, [openLesson, pm]);

  if (rows === null) return <Row>Loading…</Row>;
  if (rows.length === 0) return <Row>No closed trades today. Positions that exit during today's session (SL hit, target hit, manual close) land here with realised P&L until the desk rolls over at IST midnight.</Row>;
  const wins = rows.filter(r => (r.pnl || 0) > 0).length;
  const losses = rows.filter(r => (r.pnl || 0) < 0).length;
  return (
    <>
      <table className="tbl">
        <thead>
          <tr>
            <th>Symbol</th>
            <th>Side</th>
            <th style={{ textAlign: 'right' }}>Qty</th>
            <th style={{ textAlign: 'right' }}>Entry</th>
            <th style={{ textAlign: 'right' }}>Exit</th>
            <th>Reason</th>
            <th>Exited</th>
            <th style={{ textAlign: 'right' }}>Realised P&amp;L</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(t => {
            const win = (t.pnl ?? 0) >= 0;
            // Pct return on invested capital (entry × qty). Useful sanity
            // check vs absolute P&L — a small position can show a big
            // rupee number that's actually a tiny percentage.
            const invested = (t.entry || 0) * (t.qty || 0);
            const pct = invested > 0 ? ((t.pnl || 0) / invested) * 100 : null;
            // exit_time is stored UTC-naive; treat as UTC and render in IST
            // (was showing the raw UTC string, e.g. 05:34 instead of 11:04 IST).
            const _et = t.exitTime || '';
            const exitedAt = _et
              ? new Date(/[Z+]/.test(_et) ? _et : _et + 'Z').toLocaleString('en-IN', {
                  timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short',
                  hour: '2-digit', minute: '2-digit', hour12: false })
              : '—';
            return (
              <Fragment key={t.id}>
              <tr>
                <td style={{ fontWeight: 500 }}>{t.displaySymbol || t.symbol}</td>
                <td><DirBadge symbol={t.symbol} exchange={t.exchange} side={t.side} /></td>
                <QtyLotsCell qty={t.qty} lotSize={t.lotSize} lots={t.lots}
                             partiallyBooked={t.partiallyBooked} lotFraction={t.lotFraction} />
                <td className="num">{fmtNum(t.entry)}</td>
                <td className="num">{fmtNum(t.exitPrice)}</td>
                <td>
                  <span style={{
                    fontSize: 10, padding: '1px 6px', borderRadius: 99,
                    background: 'var(--paper-2)', color: 'var(--ink-2)',
                    fontWeight: 500, textTransform: 'uppercase', letterSpacing: '0.04em',
                  }}>
                    {t.exitReason || '—'}
                  </span>
                </td>
                <td style={{ fontSize: 11, color: 'var(--mute)', fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"' }}>
                  {exitedAt}
                </td>
                <td className="num" style={{ color: win ? 'var(--up)' : 'var(--down)' }}>
                  <div>
                    {win ? '+' : ''}{fmtCcy(t.pnl)}
                    {pct != null && (
                      <span style={{ fontSize: 10, marginLeft: 4, color: 'var(--mute)' }}>
                        {fmtPct(pct)}
                      </span>
                    )}
                  </div>
                  <button onClick={() => toggleLesson(t.id)} title="AI trade post-mortem — setup, what happened, the lesson"
                    style={{ marginTop: 4, fontSize: 10, fontWeight: 700, color: 'var(--accent-text)', background: 'color-mix(in srgb, var(--accent) 10%, transparent)', border: '1px solid color-mix(in srgb, var(--accent) 28%, transparent)', borderRadius: 6, padding: '2px 8px', cursor: 'pointer' }}>
                    {openLesson === t.id ? '× Close' : '🎓 Lesson'}
                  </button>
                </td>
              </tr>
              {openLesson === t.id && (
                <tr>
                  <td colSpan={8} style={{ padding: '4px 12px 14px', background: 'var(--paper-2)' }}>
                    {loadingId === t.id
                      ? <div style={{ fontSize: 12, color: 'var(--mute)' }}>Analysing the trade…</div>
                      : pm[String(t.id)]
                        ? <LessonCard d={pm[String(t.id)]} />
                        : <div style={{ fontSize: 12, color: 'var(--mute)' }}>No lesson available for this trade.</div>}
                  </td>
                </tr>
              )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
      {/* Footer — running total + win/loss breakdown. Mirrors the
          aggregate badge in the tab bar so the number is visible both
          while scanning rows and while comparing tabs. */}
      <div style={{
        display: 'flex', alignItems: 'center', gap: 12,
        padding: '10px 16px', borderTop: '1px solid var(--line)',
        background: 'var(--paper-2)',
      }}>
        <span style={{ fontSize: 11, color: 'var(--ink-3)', textTransform: 'uppercase', letterSpacing: '0.04em', fontWeight: 500 }}>
          Total realised
        </span>
        <span style={{
          fontSize: 14, fontWeight: 600, fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"',
          color: totalPnl >= 0 ? 'var(--up)' : 'var(--down)',
        }}>
          {totalPnl >= 0 ? '+' : ''}{fmtCcy(totalPnl)}
        </span>
        <span style={{ fontSize: 11, color: 'var(--mute)', marginLeft: 'auto' }}>
          {rows.length} trade{rows.length === 1 ? '' : 's'} · <span style={{ color: 'var(--up)' }}>{wins}W</span> / <span style={{ color: 'var(--down)' }}>{losses}L</span>
        </span>
      </div>
    </>
  );
}
