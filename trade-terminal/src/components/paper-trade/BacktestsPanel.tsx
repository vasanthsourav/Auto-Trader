// Backtests panel — lives inside StrategyDetail. Lists existing runs from
// /api/strategies/{id}/backtests, launches new ones (POST /api/strategies/{id}/backtest,
// runs synchronously per backend Phase 2 design), and on click loads the
// per-run trade list from /api/backtests/{bid}/trades for an inline drawer.

import { useCallback, useEffect, useState } from 'react';
import EquityCurve from '../primitives/EquityCurve';
import { itb, getShadowRecord, type ShadowRecordResp } from '../../lib/itbApi';
import { fmtCcy, fmtNum, fmtPct } from '../primitives/format';

interface Backtest {
  id: number;
  strategy_id: number;
  strategy_name: string;
  status: 'queued' | 'running' | 'done' | 'failed';
  start_date: string;
  end_date: string;
  initial_capital: number;
  total_pnl: number | null;
  total_pnl_pct: number | null;
  cagr_pct: number | null;
  sharpe: number | null;
  max_drawdown_pct: number | null;
  win_rate_pct: number | null;
  trade_count: number | null;
  equity_curve: Array<{ date: string; equity: number }> | null;
  error_message: string | null;
  created_at: string;
  finished_at?: string | null;
}

interface BacktestTrade {
  id: number; symbol: string; side: string;
  qty: number; entry_price: number; exit_price: number;
  entry_time: string; exit_time: string;
  exit_reason: string; pnl: number;
}

const TODAY = new Date().toISOString().slice(0, 10);
const MONTH_AGO = (() => {
  const d = new Date(); d.setMonth(d.getMonth() - 1);
  return d.toISOString().slice(0, 10);
})();

export default function BacktestsPanel({ strategyUiId }: { strategyUiId: string }) {
  const numeric = strategyUiId.startsWith('s') ? strategyUiId.slice(1) : strategyUiId;
  const [runs, setRuns] = useState<Backtest[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [start, setStart] = useState(MONTH_AGO);
  const [end, setEnd] = useState(TODAY);
  const [capital, setCapital] = useState('100000');
  const [slippage, setSlippage] = useState('0.05');
  const [busy, setBusy] = useState(false);
  const [openId, setOpenId] = useState<number | null>(null);
  const [shadow, setShadow] = useState<ShadowRecordResp | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const r = await itb.get<{ backtests: Backtest[] }>(`/api/strategies/${numeric}/backtests`);
      setRuns(r.backtests ?? []);
    } catch (e) {
      setError((e as Error).message);
    }
  }, [numeric]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    let cancelled = false;
    getShadowRecord(numeric, 30)
      .then(r => { if (!cancelled) setShadow(r); })
      .catch(() => { if (!cancelled) setShadow(null); });
    return () => { cancelled = true; };
  }, [numeric]);

  // Agentic strategies have no rule-set to replay over candles — their honest
  // record is the live shadow book. Only rule-set strategies get the form.
  const canCandle = shadow ? shadow.canCandleBacktest : true;

  async function launch() {
    if (!start || !end || busy) return;
    setBusy(true); setError(null);
    try {
      await itb.post(`/api/strategies/${numeric}/backtest`, {
        start_date: start,
        end_date: end,
        initial_capital: Number(capital) || 100000,
        slippage_pct: Number(slippage) || 0.05,
      });
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div style={{ padding: 12, display: 'flex', flexDirection: 'column', gap: 12 }}>
      {/* Live shadow track record — the agent's REAL out-of-sample results. */}
      {shadow?.record?.hasData && <ShadowRecordCard rec={shadow.record} />}

      {canCandle ? (
        <>
          {/* Candle-replay launch form (rule-set strategies only) */}
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr 1fr', gap: 8 }}>
            <Field label="Start"><input type="date" value={start} onChange={e => setStart(e.target.value)} style={inputStyle} /></Field>
            <Field label="End"><input type="date" value={end} onChange={e => setEnd(e.target.value)} style={inputStyle} /></Field>
            <Field label="Capital (₹)"><input value={capital} onChange={e => setCapital(e.target.value)} style={inputStyle} /></Field>
            <Field label="Slippage %"><input value={slippage} onChange={e => setSlippage(e.target.value)} style={inputStyle} /></Field>
          </div>
          <button
            className="btn-primary"
            onClick={launch}
            disabled={busy || !start || !end}
            style={{ fontSize: 12, padding: '6px 12px', alignSelf: 'flex-start' }}
          >
            {busy ? 'Running backtest…' : 'Run backtest'}
          </button>
        </>
      ) : (
        <div style={{ fontSize: 11, color: 'var(--mute)', lineHeight: 1.55,
                      padding: 10, border: '1px dashed var(--line)', borderRadius: 8 }}>
          This is an <strong style={{ color: 'var(--ink)' }}>agentic strategy</strong> — it reacts to live
          news, momentum and an AI judge, so there's no fixed rule-set to replay over historical candles.
          Its honest out-of-sample record is the <strong style={{ color: 'var(--ink)' }}>live shadow book</strong>
          {shadow?.record?.hasData ? ' shown above' : ' — it builds over the next few live sessions'}:
          every signal the agent actually saw, on real prices, resolved to a real win or loss.
        </div>
      )}

      {error && <div style={{ fontSize: 11, color: 'var(--down)' }}>{error}</div>}

      {/* History table — only the candle-replay path has runs to list. */}
      {!canCandle && (!runs || runs.length === 0)
        ? null
        : !runs
        ? <div style={{ fontSize: 12, color: 'var(--mute)' }}>Loading runs…</div>
        : runs.length === 0
          ? <div style={{ fontSize: 12, color: 'var(--mute)' }}>No backtests run yet — launch one above.</div>
          : (
            <div>
              <table className="tbl">
                <thead>
                  <tr>
                    <th>Window</th>
                    <th style={{ textAlign: 'right' }}>P&amp;L</th>
                    <th style={{ textAlign: 'right' }}>Return</th>
                    <th style={{ textAlign: 'right' }}>Sharpe</th>
                    <th style={{ textAlign: 'right' }}>DD</th>
                    <th style={{ textAlign: 'right' }}>Win%</th>
                    <th style={{ textAlign: 'right' }}>Trades</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.map(b => {
                    const win = (b.total_pnl ?? 0) >= 0;
                    return (
                      <>
                        <tr
                          key={b.id}
                          onClick={() => setOpenId(openId === b.id ? null : b.id)}
                          style={{ cursor: 'pointer' }}
                        >
                          <td style={{ fontFamily: 'var(--font-mono)', fontSize: 11, fontFeatureSettings: '"tnum"' }}>
                            {b.start_date} → {b.end_date}
                          </td>
                          <td className="num" style={{ color: win ? 'var(--up)' : 'var(--down)' }}>
                            {b.total_pnl == null ? '—' : (win ? '+' : '') + fmtCcy(b.total_pnl)}
                          </td>
                          <td className="num" style={{ color: win ? 'var(--up)' : 'var(--down)' }}>
                            {b.total_pnl_pct == null ? '—' : fmtPct(b.total_pnl_pct)}
                          </td>
                          <td className="num">{b.sharpe == null ? '—' : b.sharpe.toFixed(2)}</td>
                          <td className="num" style={{ color: 'var(--down)' }}>{b.max_drawdown_pct == null ? '—' : `-${b.max_drawdown_pct.toFixed(2)}%`}</td>
                          <td className="num">{b.win_rate_pct == null ? '—' : `${b.win_rate_pct.toFixed(0)}%`}</td>
                          <td className="num">{b.trade_count ?? 0}</td>
                          <td><span className={`strat-tag ${b.status === 'done' ? 'live' : b.status === 'failed' ? 'paused' : 'paper'}`}>{b.status}</span></td>
                        </tr>
                        {openId === b.id && (
                          <tr key={`${b.id}-detail`}>
                            <td colSpan={8} style={{ padding: 0, background: 'var(--paper-2)' }}>
                              <BacktestDetail bt={b} />
                            </td>
                          </tr>
                        )}
                      </>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
    </div>
  );
}

function BacktestDetail({ bt }: { bt: Backtest }) {
  const [trades, setTrades] = useState<BacktestTrade[] | null>(null);
  useEffect(() => {
    let cancelled = false;
    itb.get<{ trades: BacktestTrade[] }>(`/api/backtests/${bt.id}/trades?limit=200`)
      .then(r => { if (!cancelled) setTrades(r.trades ?? []); })
      .catch(() => { if (!cancelled) setTrades([]); });
    return () => { cancelled = true; };
  }, [bt.id]);

  const equityValues = (bt.equity_curve ?? []).map(p => p.equity);
  const equityLabels = (bt.equity_curve ?? []).map(p => p.date);

  return (
    <div style={{ padding: 12, display: 'flex', flexDirection: 'column', gap: 12 }}>
      {bt.error_message && <div style={{ fontSize: 11, color: 'var(--down)' }}>{bt.error_message}</div>}

      {equityValues.length > 0 && (
        <div>
          <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', marginBottom: 6 }}>
            Equity curve · {bt.initial_capital ? fmtCcy(bt.initial_capital) : '—'} starting
          </div>
          <EquityCurve data={equityValues} labels={equityLabels} height={120} />
        </div>
      )}

      <div>
        <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', marginBottom: 6 }}>
          Trades · {trades?.length ?? 0}
        </div>
        {!trades
          ? <div style={{ fontSize: 12, color: 'var(--mute)' }}>Loading…</div>
          : trades.length === 0
            ? <div style={{ fontSize: 12, color: 'var(--mute)' }}>No trades.</div>
            : (
              <table className="tbl">
                <thead>
                  <tr>
                    <th>Date</th><th>Symbol</th><th>Side</th>
                    <th style={{ textAlign: 'right' }}>Qty</th>
                    <th style={{ textAlign: 'right' }}>Entry</th>
                    <th style={{ textAlign: 'right' }}>Exit</th>
                    <th>Reason</th>
                    <th style={{ textAlign: 'right' }}>P&amp;L</th>
                  </tr>
                </thead>
                <tbody>
                  {trades.slice(0, 30).map(t => {
                    const win = t.pnl >= 0;
                    return (
                      <tr key={t.id}>
                        <td style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--mute)' }}>{t.exit_time?.slice(0, 16).replace('T', ' ')}</td>
                        <td>{t.symbol}</td>
                        <td style={{ color: t.side === 'BUY' ? 'var(--up)' : 'var(--down)', fontSize: 12, fontWeight: 500 }}>{t.side}</td>
                        <td className="num">{t.qty}</td>
                        <td className="num">{fmtNum(t.entry_price)}</td>
                        <td className="num">{fmtNum(t.exit_price)}</td>
                        <td style={{ fontSize: 11, color: 'var(--mute)' }}>{t.exit_reason}</td>
                        <td className="num" style={{ color: win ? 'var(--up)' : 'var(--down)' }}>
                          {win ? '+' : ''}₹{fmtNum(Math.abs(t.pnl), 0)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
      </div>
    </div>
  );
}

function ShadowRecordCard({ rec }: { rec: NonNullable<ShadowRecordResp['record']> }) {
  const curve = (rec.equityCurve ?? []).map(p => p.cumulativePct);
  const labels = (rec.equityCurve ?? []).map(p => p.date);
  const wr = rec.winRate ?? 0;
  const exp = rec.expectancyPct ?? 0;
  const gv = rec.gateValue ?? 0;
  return (
    <div style={{ border: '1px solid var(--line)', borderRadius: 10, padding: 12,
                  background: 'var(--card)', display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, flexWrap: 'wrap' }}>
        <span style={{ fontSize: 11, fontWeight: 600, letterSpacing: '0.05em', textTransform: 'uppercase', color: 'var(--mute)' }}>
          Live track record
        </span>
        <span style={{ fontSize: 10, color: 'var(--mute)' }}>
          {rec.dayFrom} → {rec.dayTo} · {rec.resolved} resolved signals
        </span>
      </div>
      <div style={{ fontSize: 11, color: 'var(--mute)', lineHeight: 1.5, marginTop: -4 }}>
        Every signal the agent saw on live prices, resolved to a real win or loss — no curve-fitting.
      </div>

      {/* Headline stats */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 8 }}>
        <Stat label="Win rate" value={`${wr.toFixed(0)}%`} tone={wr >= 55 ? 'up' : wr >= 45 ? 'neutral' : 'down'} />
        <Stat label="Expectancy / trade" value={`${exp >= 0 ? '+' : ''}${exp.toFixed(1)}%`} tone={exp >= 0 ? 'up' : 'down'} />
        <Stat label="Avg win" value={`+${(rec.avgWinPct ?? 0).toFixed(0)}%`} tone="up" />
        <Stat label="Avg loss" value={`${(rec.avgLossPct ?? 0).toFixed(0)}%`} tone="down" />
      </div>

      {curve.length > 1 && (
        <div>
          <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', marginBottom: 6 }}>
            Cumulative return · sum of outcomes (% of premium per trade)
          </div>
          <EquityCurve data={curve} labels={labels} height={110} />
        </div>
      )}

      {/* Gate discipline: did the live picks beat what the gates refused? */}
      <div style={{ fontSize: 11, color: 'var(--mute)', lineHeight: 1.5 }}>
        Live-taken picks: <strong style={{ color: 'var(--ink)' }}>{(rec.takenWinRate ?? 0).toFixed(0)}%</strong> win ({rec.takenN})
        {' · '}refused (shadow): <strong style={{ color: 'var(--ink)' }}>{(rec.shadowWinRate ?? 0).toFixed(0)}%</strong> win ({rec.shadowN})
        {' · '}gate edge: <strong style={{ color: gv >= 0 ? 'var(--up)' : 'var(--down)' }}>{gv >= 0 ? '+' : ''}{gv.toFixed(0)}%</strong>
      </div>

      {(rec.byGate ?? []).length > 0 && (
        <div>
          <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', marginBottom: 4 }}>
            What each gate refused — and whether it would have won
          </div>
          <table className="tbl">
            <thead>
              <tr><th>Gate</th><th style={{ textAlign: 'right' }}>Refused</th><th style={{ textAlign: 'right' }}>Would-win%</th><th style={{ textAlign: 'right' }}>Avg P&amp;L</th></tr>
            </thead>
            <tbody>
              {(rec.byGate ?? []).map(g => (
                <tr key={g.gate}>
                  <td style={{ fontSize: 12 }}>{g.gate}</td>
                  <td className="num">{g.n}</td>
                  <td className="num" style={{ color: g.refusedWinRate > 55 ? 'var(--down)' : 'var(--mute)' }}>
                    {g.refusedWinRate.toFixed(0)}%
                  </td>
                  <td className="num" style={{ color: g.avgPnlPct >= 0 ? 'var(--up)' : 'var(--down)' }}>
                    {g.avgPnlPct >= 0 ? '+' : ''}{g.avgPnlPct.toFixed(0)}%
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 4, lineHeight: 1.45 }}>
            A gate refusing trades that mostly <em>would have won</em> (high would-win%) may be too tight.
          </div>
        </div>
      )}
    </div>
  );
}

function Stat({ label, value, tone }: { label: string; value: string; tone: 'up' | 'down' | 'neutral' }) {
  const color = tone === 'up' ? 'var(--up)' : tone === 'down' ? 'var(--down)' : 'var(--ink)';
  return (
    <div style={{ border: '1px solid var(--line)', borderRadius: 8, padding: '8px 10px' }}>
      <div style={{ fontSize: 9, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>{label}</div>
      <div style={{ fontSize: 16, fontWeight: 600, color, fontFeatureSettings: '"tnum"', marginTop: 2 }}>{value}</div>
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', marginBottom: 4, fontWeight: 500 }}>{label}</div>
      {children}
    </div>
  );
}

const inputStyle: React.CSSProperties = {
  width: '100%', height: 30, padding: '0 8px',
  border: '1px solid var(--line)', borderRadius: 'var(--radius-xs)',
  background: 'var(--paper-2)', color: 'var(--ink)',
  fontSize: 12, outline: 'none', boxSizing: 'border-box',
};
