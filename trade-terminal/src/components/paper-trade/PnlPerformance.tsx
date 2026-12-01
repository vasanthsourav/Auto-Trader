// P&L performance — CHARTS FIRST (2026-09-29, operator: "make the p&L
// performance with full of charts, graphs to show and less number datas").
//
// The old P&L view was a wall of figures. Everything here is derived from data
// the dashboard already loads (`equityCurve`, `dailyPnL`) — no new endpoint, no
// extra polling — and every panel answers one question a trader actually asks:
//
//   Equity curve   — is the account going up?
//   Drawdown       — how deep does it get, and am I in one now?
//   Day mix        — is the book winning often, or winning big?
//
// Each chart carries at most two numbers. The detail lives in "Today's summary"
// below, which is where a row-by-row log belongs.
import { useMemo } from 'react';
import EquityCurve from '../primitives/EquityCurve';
import { fmtCcy } from '../primitives/format';

interface DailyPoint { date: string; pnl: number }
interface EquityPoint { date: string; value: number }

interface Props {
  equityCurve: EquityPoint[];
  dailyPnL: DailyPoint[];
}

const UP = 'var(--up, #047857)';
const DOWN = 'var(--down, #BE123C)';

/** A panel with a declared rank.
 *
 *  `tier` is the whole point: the dashboard used to be one column of identical
 *  boxes, so nothing looked more important than anything else. 'primary' is the
 *  chart you came for, 'quiet' is the context around it. See .pt-section--*. */
function Card({ title, hint, tier = 'quiet', span, children }: {
  title: string; hint?: string;
  tier?: 'primary' | 'quiet';
  span?: boolean;
  children: React.ReactNode;
}) {
  return (
    <div className={`pt-section pt-section--${tier}${span ? ' pt-span-2' : ''}`}>
      <div className="pt-section-head">
        <h3>{title}</h3>
        {hint && <span style={{ fontSize: 12, color: 'var(--mute)' }}>{hint}</span>}
      </div>
      <div className="pt-section-body" style={{ padding: '12px 14px 10px' }}>
        {children}
      </div>
    </div>
  );
}

/** Big figure + label. Colour is passed in because "good" is not always green:
 *  a drawdown of 0% is good, a return of 0% is not. */
function Metric({ k, v, tone, sm }: {
  k: string; v: string; tone?: string; sm?: boolean;
}) {
  return (
    <div className="pt-metric">
      <span className="k">{k}</span>
      <span className={`v${sm ? ' sm' : ''}`} style={tone ? { color: tone } : undefined}>{v}</span>
    </div>
  );
}

/** Peak-to-trough drawdown at every point, as a negative percentage. */
function drawdownSeries(values: number[]): number[] {
  let peak = -Infinity;
  return values.map((v) => {
    peak = Math.max(peak, v);
    if (!Number.isFinite(peak) || peak === 0) return 0;
    return ((v - peak) / Math.abs(peak)) * 100;
  });
}

export default function PnlPerformance({ equityCurve, dailyPnL }: Props) {
  const eq = useMemo(() => (equityCurve || []).filter((p) => Number.isFinite(p?.value)), [equityCurve]);
  const days = useMemo(() => (dailyPnL || []).filter((d) => Number.isFinite(d?.pnl)), [dailyPnL]);

  const values = eq.map((p) => p.value);
  const labels = eq.map((p) => p.date);
  const dd = useMemo(() => drawdownSeries(values), [values]);
  const maxDD = dd.length ? Math.min(...dd) : 0;
  const currentDD = dd.length ? dd[dd.length - 1] : 0;

  const wins = days.filter((d) => d.pnl > 0);
  const losses = days.filter((d) => d.pnl < 0);
  const avgWin = wins.length ? wins.reduce((a, d) => a + d.pnl, 0) / wins.length : 0;
  const avgLoss = losses.length ? losses.reduce((a, d) => a + d.pnl, 0) / losses.length : 0;
  // The ratio that decides whether a win rate is enough. Shown because a book
  // can win most days and still lose — this book has done exactly that.
  const rr = avgLoss ? Math.abs(avgWin / avgLoss) : 0;
  const winPct = days.length ? (wins.length / days.length) * 100 : 0;

  if (!eq.length && !days.length) {
    return <Card title="P&L performance"><span style={{ color: 'var(--mute)' }}>
      No P&amp;L history yet.</span></Card>;
  }

  const net = values.length ? values[values.length - 1] - values[0] : 0;

  return (
    /* Grid, not a stack: the equity curve anchors a full-width row, drawdown and
       day-mix pair up beneath it. Panels reflow to one column under ~700px. */
    <div className="pt-grid">
      {eq.length > 1 && (
        <Card title="Equity curve" tier="primary" span hint={`${eq.length} days`}>
          {/* The headline numbers sit ON the primary card rather than in a
              separate strip — one less box, and the figure is next to the shape
              that explains it. */}
          <div style={{ display: 'flex', gap: 28, flexWrap: 'wrap', marginBottom: 10 }}>
            <Metric k="Net" v={fmtCcy(net)} tone={net >= 0 ? UP : DOWN} />
            <Metric k="Current" v={fmtCcy(values[values.length - 1])} />
            <Metric k="Peak" v={fmtCcy(Math.max(...values))} sm />
          </div>
          <EquityCurve data={values} labels={labels} height={200}
                       formatValue={(v) => fmtCcy(v)} />
        </Card>
      )}

      {dd.length > 1 && (
        <Card title="Drawdown"
              hint={`deepest ${maxDD.toFixed(1)}%`}>
          <div style={{ display: 'flex', gap: 28, marginBottom: 10 }}>
            <Metric k="Now" v={`${currentDD.toFixed(1)}%`}
                    tone={currentDD < -0.05 ? DOWN : UP} />
            <Metric k="Deepest" v={`${maxDD.toFixed(1)}%`} sm />
          </div>
          {/* Area below zero. Drawdown is always <= 0, so the chart hangs from
              the top edge — the shape reads as "how far underwater" without
              needing an axis. */}
          <svg viewBox={`0 0 800 120`} preserveAspectRatio="none"
               style={{ width: '100%', height: 120, display: 'block' }}>
            <defs>
              <linearGradient id="ddFill" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={DOWN} stopOpacity="0.28" />
                <stop offset="100%" stopColor={DOWN} stopOpacity="0.02" />
              </linearGradient>
            </defs>
            {(() => {
              const min = Math.min(-1, ...dd);
              const x = (i: number) => (i / Math.max(1, dd.length - 1)) * 800;
              const y = (v: number) => (v / min) * 110;   // 0 at top
              const line = dd.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join('');
              return (
                <>
                  <path d={`${line}L800,0L0,0Z`} fill="url(#ddFill)" />
                  <path d={line} fill="none" stroke={DOWN} strokeWidth="1.5" />
                  <line x1="0" y1="0" x2="800" y2="0" stroke="var(--line)" strokeWidth="1" />
                </>
              );
            })()}
          </svg>
        </Card>
      )}

      {days.length > 0 && (
        <Card title="Day mix" hint={`${wins.length}W / ${losses.length}L`}>
          <div style={{ display: 'flex', gap: 28, marginBottom: 10 }}>
            <Metric k="Win rate" v={`${winPct.toFixed(0)}%`} />
            <Metric k="Win : loss" v={`${rr.toFixed(2)}`}
                    tone={rr >= 1 ? UP : DOWN} sm />
          </div>
          {/* Win rate as a bar, and avg win vs avg loss as opposing bars — the
              two facts that together say whether the edge is real. A high win
              rate next to a short green bar is the classic trap. */}
          <div style={{ display: 'grid', gap: 14 }}>
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between',
                            fontSize: 11, color: 'var(--mute)', marginBottom: 4 }}>
                <span>win rate</span><strong style={{ color: 'var(--ink)' }}>{winPct.toFixed(0)}%</strong>
              </div>
              <div style={{ height: 10, borderRadius: 999, background: 'var(--chip)', overflow: 'hidden' }}>
                <div style={{ width: `${Math.max(0, Math.min(100, winPct))}%`, height: '100%',
                              background: UP, borderRadius: 999 }} />
              </div>
            </div>
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between',
                            fontSize: 11, color: 'var(--mute)', marginBottom: 4 }}>
                <span>avg win vs avg loss</span>
                <strong style={{ color: rr >= 1 ? UP : DOWN }}>{rr.toFixed(2)} : 1</strong>
              </div>
              {(() => {
                const scale = Math.max(Math.abs(avgWin), Math.abs(avgLoss)) || 1;
                return (
                  <div style={{ display: 'grid', gap: 4 }}>
                    <div style={{ height: 10, borderRadius: 999, background: 'var(--chip)' }}>
                      <div style={{ width: `${(Math.abs(avgWin) / scale) * 100}%`, height: '100%',
                                    background: UP, borderRadius: 999 }} />
                    </div>
                    <div style={{ height: 10, borderRadius: 999, background: 'var(--chip)' }}>
                      <div style={{ width: `${(Math.abs(avgLoss) / scale) * 100}%`, height: '100%',
                                    background: DOWN, borderRadius: 999 }} />
                    </div>
                  </div>
                );
              })()}
            </div>
          </div>
        </Card>
      )}
    </div>
  );
}
