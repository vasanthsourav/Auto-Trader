import { useState } from 'react';
import EquityCurve from '../primitives/EquityCurve';
import Icon from '../primitives/Icon';
import { fmtNum, fmtPct } from '../primitives/format';
import { type PTTrade } from './data';
import { useStrategyDetail, pauseStrategy, resumeStrategy, deleteStrategy, tickStrategy, type TickResult, type TickOptions } from './useStrategyDetail';
import BacktestsPanel from './BacktestsPanel';

interface Props {
  strategyId: string;
  onBack: () => void;
}

export default function StrategyDetail({ strategyId, onBack }: Props) {
  const [vizMode, setVizMode] = useState<'chart' | 'calendar'>('chart');
  const [tradeTab, setTradeTab] = useState<'trades' | 'orderbook'>('trades');
  const [toggling, setToggling] = useState(false);
  const [ticking, setTicking] = useState(false);
  const [tickResult, setTickResult] = useState<TickResult | null>(null);
  const [tickError, setTickError] = useState<string | null>(null);
  const [scanMode, setScanMode] = useState<'saved' | 'nifty50' | 'custom'>('saved');
  const [customSymbols, setCustomSymbols] = useState('');
  const [deleting, setDeleting] = useState(false);

  const { loading, error, data, refresh, signalFilter, setSignalFilter } = useStrategyDetail(strategyId);

  if (loading && !data) {
    return (
      <div className="sd-page">
        <div className="sd-back" onClick={onBack}><Icon name="chevL" size={14} /> Back to dashboard</div>
        <div style={{ padding: 24, color: 'var(--mute)', fontSize: 13 }}>Loading strategy…</div>
      </div>
    );
  }
  if (error || !data) {
    return (
      <div className="sd-page">
        <div className="sd-back" onClick={onBack}><Icon name="chevL" size={14} /> Back to dashboard</div>
        <div style={{ padding: 24, color: 'var(--down)', fontSize: 13 }}>{error || 'Strategy not found.'}</div>
      </div>
    );
  }

  const s = data.strategy;
  const trades = data.trades;
  const signals = data.signals;
  const equityData = data.equityCurve;
  const ftRunning = s.status === 'live';
  const up = s.pnl >= 0;

  async function toggle() {
    if (toggling) return;
    setToggling(true);
    try {
      if (ftRunning) await pauseStrategy(strategyId);
      else await resumeStrategy(strategyId);
      refresh();
    } catch (e) {
      console.error('toggle failed', e);
    } finally {
      setToggling(false);
    }
  }

  async function deleteIt() {
    if (deleting) return;
    if (!confirm(`Delete strategy "${s.name}"? It will be removed from your list. Historical backtests will still be visible elsewhere.`)) return;
    setDeleting(true);
    try {
      await deleteStrategy(strategyId);
      onBack();
    } catch (e) {
      console.error('delete failed', e);
      alert(`Failed to delete: ${(e as Error).message}`);
    } finally {
      setDeleting(false);
    }
  }

  async function tickNow() {
    if (ticking) return;
    setTicking(true);
    setTickError(null);
    setTickResult(null);
    const opts: TickOptions = {};
    if (scanMode === 'nifty50') opts.universePreset = 'nifty50';
    else if (scanMode === 'custom') {
      const list = customSymbols
        .split(/[\s,]+/)
        .map(s => s.trim().toUpperCase())
        .filter(Boolean);
      if (list.length === 0) {
        setTickError('Custom scan needs at least one symbol.');
        setTicking(false);
        return;
      }
      opts.universe = list;
    }
    try {
      const r = await tickStrategy(strategyId, opts);
      setTickResult(r);
      refresh();
    } catch (e) {
      setTickError((e as Error).message);
    } finally {
      setTicking(false);
    }
  }

  return (
    <div className="sd-page">
      <div className="sd-back" onClick={onBack}>
        <Icon name="chevL" size={14} /> Back to dashboard
      </div>

      <div className="sd-header">
        <div className="left">
          <h2>{s.name}</h2>
          <div className="tags">
            <span className={`strat-tag ${s.status}`}>{s.status}</span>
            <span className="strat-tag" style={{ background: 'var(--paper-2)', color: 'var(--ink-3)' }}>{s.type}</span>
            <span style={{ fontSize: 12, color: 'var(--mute)' }}>Since {s.since}</span>
          </div>
          <div className="desc">{s.desc}</div>
        </div>
        <div className="right" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          {/* Live on/off switch — flips strategy.status between active and
              paused. When active, the 5-min cron places paper BUY/SELL
              during market hours; when paused, nothing fires. */}
          <label
            style={{
              display: 'inline-flex', alignItems: 'center', gap: 8,
              padding: '4px 10px', borderRadius: 'var(--radius-xs)',
              background: 'var(--paper-2)', border: '1px solid var(--line)',
              cursor: toggling ? 'wait' : 'pointer', fontSize: 12,
              userSelect: 'none', opacity: toggling ? 0.6 : 1,
            }}
            onClick={() => { if (!toggling) toggle(); }}
            title={ftRunning
              ? 'Forward test is ON — strategy will scan during market hours.'
              : 'Forward test is OFF — click to resume.'}
          >
            <span style={{
              width: 28, height: 16, borderRadius: 99,
              background: ftRunning ? 'var(--up)' : 'var(--mute)',
              position: 'relative', transition: 'background 0.15s',
            }}>
              <span style={{
                position: 'absolute', top: 2, left: ftRunning ? 14 : 2,
                width: 12, height: 12, borderRadius: '50%',
                background: 'var(--paper)', transition: 'left 0.15s',
              }} />
            </span>
            <span style={{ fontWeight: 500, color: ftRunning ? 'var(--up)' : 'var(--ink-3)' }}>
              {toggling ? '…' : ftRunning ? 'Live' : 'Off'}
            </span>
          </label>
          <button
            className="btn-secondary"
            style={{ fontSize: 12, padding: '6px 12px', color: 'var(--down)', borderColor: 'var(--down)' }}
            onClick={deleteIt}
            disabled={deleting}
            title="Soft-delete this strategy. Backtests are preserved; the row is hidden from the list."
          >
            {deleting ? 'Deleting…' : 'Delete'}
          </button>
        </div>
      </div>

      <div className="sd-stats">
        <div className="sd-stat">
          <div className="k">Total P&amp;L</div>
          <div className="v" style={{ color: up ? 'var(--up)' : 'var(--down)' }}>{up ? '+' : ''}₹{fmtNum(Math.abs(s.pnl), 0)}</div>
        </div>
        <div className="sd-stat">
          <div className="k">CAGR</div>
          <div className="v" style={{ color: s.cagr >= 0 ? 'var(--up)' : 'var(--down)' }}>{s.cagr >= 0 ? '+' : ''}{s.cagr}%</div>
        </div>
        <div className="sd-stat">
          <div className="k">Sharpe</div>
          <div className="v">{s.sharpe.toFixed(2)}</div>
        </div>
        <div className="sd-stat">
          <div className="k">Max drawdown</div>
          <div className="v" style={{ color: 'var(--down)' }}>{s.maxDD}%</div>
        </div>
        <div className="sd-stat">
          <div className="k">Win rate</div>
          <div className="v">{s.winRate}%</div>
        </div>
        <div className="sd-stat">
          <div className="k">Trades</div>
          <div className="v">{s.won}W / {s.lost}L</div>
        </div>
      </div>

      <div className="sd-body">
        <div className="sd-left">
          <div className="pt-section">
            <div className="pt-section-head">
              <h3>Equity curve</h3>
              <div className="pt-toggle">
                <button className={vizMode === 'chart' ? 'on' : ''} onClick={() => setVizMode('chart')}>Chart</button>
                <button className={vizMode === 'calendar' ? 'on' : ''} onClick={() => setVizMode('calendar')}>Calendar</button>
              </div>
            </div>
            <div className="pt-section-body">
              {vizMode === 'chart' ? (
                <div style={{ padding: '12px 16px' }}>
                  <EquityCurve data={equityData} labels={data.equityLabels} height={180} />
                  <div style={{ display: 'flex', gap: 16, marginTop: 8, fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--mute)' }}>
                    <span>Capital: ₹{fmtNum(s.capital, 0)}</span>
                    <span>Current: ₹{fmtNum(s.capital + s.pnl, 0)}</span>
                    {s.pnlPct === null
                      ? <span title="Return % needs a capital base — this strategy has none set">Return: —</span>
                      : <span style={{ color: up ? 'var(--up)' : 'var(--down)' }}>Return: {up ? '+' : ''}{fmtPct(s.pnlPct)}</span>}
                  </div>
                </div>
              ) : (
                <SDCalendar dailyPnL={data.dailyPnL} />
              )}
            </div>
          </div>

          <div className="pt-section">
            <div className="pt-section-head">
              <div style={{ display: 'flex', gap: 0 }}>
                {(['trades', 'orderbook'] as const).map(t => (
                  <button
                    key={t}
                    onClick={() => setTradeTab(t)}
                    style={{
                      padding: '0 12px', fontSize: 13, fontWeight: 500,
                      color: tradeTab === t ? 'var(--accent)' : 'var(--ink-3)',
                      borderBottom: tradeTab === t ? '2px solid var(--accent)' : '2px solid transparent',
                      background: 'none', cursor: 'pointer',
                    }}
                  >
                    {t === 'trades' ? 'Trade log' : 'Simulated order book'}
                  </button>
                ))}
              </div>
            </div>
            <div className="pt-section-body">
              {tradeTab === 'trades'
                ? <SDTradeLog trades={trades} />
                : <SDOrderBook openPositions={data.openPositions} closedTrades={trades} />}
            </div>
          </div>

          <div className="pt-section">
            <div className="pt-section-head">
              <h3>Backtests</h3>
              <span style={{ fontSize: 12, color: 'var(--mute)' }}>Historical replay of these rules</span>
            </div>
            <BacktestsPanel strategyUiId={strategyId} />
          </div>
        </div>

        <div className="sd-right">
          <div className="pt-section">
            <div className="pt-section-head"><h3>Forward testing</h3></div>
            <div className="ft-panel">
              <div className="ft-status">
                <span className={`indicator ${ftRunning ? 'active' : 'inactive'}`} />
                <span style={{ fontSize: 13, fontWeight: 500 }}>{ftRunning ? 'Running' : 'Stopped'}</span>
                {s.forwardTest.since && (
                  <span style={{ fontSize: 11, color: 'var(--mute)', marginLeft: 'auto' }}>Since {s.forwardTest.since}</span>
                )}
              </div>
              {/* Scan-universe picker — controls which symbols the next
                  Tick scans. Saved = the symbol the strategy was built on;
                  Nifty 50 = curated 39-stock NSE large-cap list; Custom =
                  user-entered comma/space-separated tickers. */}
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 10 }}>
                <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', fontWeight: 500 }}>
                  Scan universe
                </div>
                <div className="pt-toggle" style={{ width: '100%' }}>
                  {(['saved', 'nifty50', 'custom'] as const).map(m => (
                    <button
                      key={m}
                      className={scanMode === m ? 'on' : ''}
                      onClick={() => setScanMode(m)}
                      style={{ flex: 1, textAlign: 'center', fontSize: 11 }}
                    >
                      {m === 'saved' ? 'Saved' : m === 'nifty50' ? 'Nifty 50' : 'Custom'}
                    </button>
                  ))}
                </div>
                {scanMode === 'custom' && (
                  <input
                    value={customSymbols}
                    onChange={e => setCustomSymbols(e.target.value)}
                    placeholder="RELIANCE, TCS, HDFCBANK, INFY"
                    style={{
                      height: 30, padding: '0 8px',
                      border: '1px solid var(--line)', borderRadius: 'var(--radius-xs)',
                      background: 'var(--paper-2)', color: 'var(--ink)',
                      fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"',
                      fontSize: 12, outline: 'none', boxSizing: 'border-box',
                    }}
                  />
                )}
                <div style={{ fontSize: 10, color: 'var(--mute)' }}>
                  {scanMode === 'saved' && 'Scans only the symbol the strategy was created on.'}
                  {scanMode === 'nifty50' && 'Scans 39 large-cap NSE stocks (TCS, INFY, RELIANCE, HDFCBANK, …).'}
                  {scanMode === 'custom' && 'Comma- or space-separated NSE tickers (e.g. RELIANCE, TCS).'}
                </div>
              </div>

              <div className="ft-controls">
                {ftRunning ? (
                  <button className="btn-secondary" style={{ fontSize: 12, padding: '6px 12px' }} onClick={toggle} disabled={toggling}>{toggling ? '…' : 'Pause'}</button>
                ) : (
                  <button className="btn-primary" style={{ fontSize: 12, padding: '6px 12px' }} onClick={toggle} disabled={toggling}>
                    {toggling ? '…' : s.forwardTest.since ? 'Resume' : 'Start forward test'}
                  </button>
                )}
                <button
                  className="btn-secondary"
                  style={{ fontSize: 12, padding: '6px 12px' }}
                  onClick={tickNow}
                  disabled={ticking || !ftRunning}
                  title={ftRunning
                    ? 'Run one forward-test tick now: fetch latest bars, evaluate the rule, place paper BUY/SELL if conditions fire.'
                    : 'Resume the strategy first.'}
                >
                  {ticking ? 'Scanning…' : 'Tick now'}
                </button>
              </div>

              {(tickResult || tickError) && (
                <div style={{
                  margin: '8px 0 12px',
                  padding: 10,
                  borderRadius: 'var(--radius-xs)',
                  background: tickError ? 'color-mix(in srgb, var(--down) 8%, var(--paper))' : 'var(--paper-2)',
                  border: tickError ? '1px solid var(--down)' : '1px solid var(--line)',
                  fontSize: 11,
                }}>
                  {tickError && <div style={{ color: 'var(--down)' }}>{tickError}</div>}
                  {tickResult && (
                    <div>
                      <div style={{ fontWeight: 500, marginBottom: 6 }}>
                        Tick · evaluated {tickResult.evaluated} symbol{tickResult.evaluated === 1 ? '' : 's'}
                      </div>
                      {tickResult.entered.length > 0 && (
                        <div style={{ color: 'var(--up)' }}>
                          ✓ Entered: {tickResult.entered.join(', ')}
                        </div>
                      )}
                      {tickResult.exited.length > 0 && (
                        <div style={{ color: 'var(--down)' }}>
                          ✓ Exited: {tickResult.exited.join(', ')}
                        </div>
                      )}
                      {tickResult.entered.length === 0 && tickResult.exited.length === 0 && (
                        <div style={{ color: 'var(--mute)' }}>
                          No fires. {tickResult.skipped.slice(0, 3).map(s => `${s.symbol}: ${s.reason}`).join(' · ')}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}

              {/* Clickable buckets — filter the Signal log below. */}
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 8, marginBottom: 12 }}>
                {([
                  { id: 'all',      label: 'Signals',  value: s.forwardTest.signals,                              color: undefined },
                  { id: 'executed', label: 'Executed', value: s.forwardTest.executed,                             color: 'var(--up)' },
                  { id: 'skipped',  label: 'Skipped',  value: s.forwardTest.signals - s.forwardTest.executed,     color: undefined },
                ] as const).map(t => {
                  const active = signalFilter === t.id;
                  return (
                    <button
                      key={t.id}
                      onClick={() => setSignalFilter(t.id)}
                      title={active ? 'Active filter — click another to switch' : `Click to show ${t.label.toLowerCase()} signals only`}
                      style={{
                        padding: 8, borderRadius: 'var(--radius-xs)',
                        background: active ? 'var(--paper)' : 'var(--paper-2)',
                        textAlign: 'center',
                        border: active ? '1px solid var(--accent)' : '1px solid transparent',
                        cursor: 'pointer', font: 'inherit',
                      }}
                    >
                      <div style={{ fontSize: 10, color: active ? 'var(--accent)' : 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', fontWeight: 500 }}>{t.label}</div>
                      <div style={{ fontFamily: 'var(--font-mono)', fontSize: 18, fontWeight: 500, color: t.color ?? 'var(--ink)', fontFeatureSettings: '"tnum"' }}>{t.value}</div>
                    </button>
                  );
                })}
              </div>

              {s.forwardTest.pendingSignal && (
                <div style={{ padding: 10, borderRadius: 'var(--radius-sm)', background: 'var(--accent-tint)', border: '1px solid var(--accent)', fontSize: 12, marginBottom: 12, display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--accent)', animation: 'spin 2s linear infinite' }} />
                  <span style={{ fontWeight: 500, color: 'var(--accent-text)' }}>Pending signal:</span>
                  <span style={{ fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"' }}>{s.forwardTest.pendingSignal}</span>
                </div>
              )}

              <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
                <div style={{ fontSize: 12, fontWeight: 500, color: 'var(--ink-3)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                  Signal log{signalFilter !== 'all' && ` · ${signalFilter}`}
                </div>
                {signals[0]?.firedAt && (
                  <span
                    style={{ fontSize: 10, color: 'var(--mute)', fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"' }}
                    title={`Last signal fired at ${signals[0].date} ${signals[0].time}`}
                  >
                    last fired {fmtAgo(signals[0].firedAt)}
                  </span>
                )}
                {signalFilter !== 'all' && (
                  <button
                    onClick={() => setSignalFilter('all')}
                    style={{ marginLeft: 'auto', fontSize: 10, padding: '2px 8px', background: 'none', border: '1px solid var(--line)', borderRadius: 4, color: 'var(--ink-3)', cursor: 'pointer' }}
                  >
                    clear filter
                  </button>
                )}
              </div>
              <div className="ft-signal-log">
                {signals.map(sig => (
                  <div className="ft-signal" key={sig.id}>
                    <div className="time">{sig.date}<br />{sig.time}</div>
                    <div className="sig">{sig.signal}</div>
                    <div>
                      <div style={{ fontSize: 10, color: 'var(--mute)', marginBottom: 1 }}>{sig.action}</div>
                      <div
                        className="result"
                        style={{ color: sig.result.includes('+') ? 'var(--up)' : sig.result.includes('-') ? 'var(--down)' : 'var(--ink-3)' }}
                      >
                        {sig.result}
                      </div>
                    </div>
                  </div>
                ))}
                {signals.length === 0 && (
                  <div style={{ fontSize: 12, color: 'var(--mute)', padding: '8px 0' }}>
                    {signalFilter === 'all' ? 'No forward-test signals yet.' : `No ${signalFilter} signals.`}
                  </div>
                )}
              </div>
            </div>
          </div>

          <div className="pt-section">
            <div className="pt-section-head"><h3>Rules</h3></div>
            <pre style={{ margin: 0, padding: 16, fontSize: 11, fontFamily: 'var(--font-mono)', color: 'var(--ink-2)', whiteSpace: 'pre-wrap', wordBreak: 'break-word', maxHeight: 260, overflow: 'auto' }}>
{s.desc ? s.desc + '\n\n' : ''}Type: {s.type}
Capital: ₹{fmtNum(s.capital, 0)}
            </pre>
          </div>
        </div>
      </div>
    </div>
  );
}

function fmtAgo(iso: string): string {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return '';
  const secs = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (secs < 60) return `${secs}s ago`;
  const mins = Math.round(secs / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.round(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.round(hrs / 24)}d ago`;
}

interface DailyCell { date: string; pnl: number; trades: number }
function SDCalendar({ dailyPnL }: { dailyPnL: DailyCell[] }) {
  if (dailyPnL.length === 0) {
    return <div style={{ padding: 24, color: 'var(--mute)', fontSize: 12 }}>No closed trades yet.</div>;
  }
  const months = new Map<string, DailyCell[]>();
  for (const d of dailyPnL) {
    const k = d.date.slice(0, 7);
    const arr = months.get(k) ?? [];
    arr.push(d);
    months.set(k, arr);
  }
  const [monthKey, rows] = [...months.entries()].sort().pop()!;
  const monthLabel = new Date(monthKey + '-01').toLocaleDateString('en-IN', { month: 'long', year: 'numeric' });
  const first = new Date(monthKey + '-01');
  const startOffset = (first.getDay() + 6) % 7;
  const byDay = new Map(rows.map(r => [Number(r.date.slice(8, 10)), r]));
  const daysInMonth = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate();
  const cells: Array<{ day: number; row: DailyCell | undefined } | null> = [];
  for (let i = 0; i < startOffset; i++) cells.push(null);
  for (let day = 1; day <= daysInMonth; day++) cells.push({ day, row: byDay.get(day) });
  const days = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

  return (
    <div>
      <div style={{ padding: '8px 16px 0', fontSize: 12, fontWeight: 500, color: 'var(--ink-2)' }}>{monthLabel}</div>
      <div className="pt-cal">
        {days.map(d => <div className="pt-cal-day" key={d}>{d}</div>)}
        {cells.map((c, i) => {
          if (!c) return <div key={i} />;
          const pnl = c.row?.pnl ?? 0;
          const cls = pnl > 0 ? 'pos' : pnl < 0 ? 'neg' : 'zero';
          return (
            <div key={i} className={`pt-cal-cell ${cls}`}>
              <span className="d">{c.day}</span>
              <span className="v">{!c.row || pnl === 0 ? '—' : (pnl > 0 ? '+' : '') + fmtNum(pnl, 0)}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function SDTradeLog({ trades }: { trades: PTTrade[] }) {
  if (trades.length === 0) {
    return <div style={{ padding: 16, fontSize: 13, color: 'var(--mute)', textAlign: 'center' }}>No trades recorded yet.</div>;
  }
  return (
    <table className="tbl">
      <thead>
        <tr>
          <th>Date</th><th>Symbol</th><th>Side</th>
          <th style={{ textAlign: 'right' }}>Qty</th>
          <th style={{ textAlign: 'right' }}>Entry</th>
          <th style={{ textAlign: 'right' }}>Exit</th>
          <th style={{ textAlign: 'right' }}>P&amp;L</th>
          <th>Status</th>
        </tr>
      </thead>
      <tbody>
        {trades.map(t => (
          <tr key={t.id}>
            <td style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--mute)', fontFeatureSettings: '"tnum"' }}>{t.date}</td>
            <td style={{ fontWeight: 500 }}>{t.sym}</td>
            <td style={{ color: t.side === 'BUY' ? 'var(--up)' : 'var(--down)', fontWeight: 500, fontSize: 12 }}>{t.side}</td>
            <td className="num">{t.qty}</td>
            <td className="num">{fmtNum(t.entry)}</td>
            <td className="num">{t.exit ? fmtNum(t.exit) : '—'}</td>
            <td className="num" style={{ color: t.pnl >= 0 ? 'var(--up)' : 'var(--down)' }}>
              {t.pnl >= 0 ? '+' : ''}₹{fmtNum(Math.abs(t.pnl), 0)}
            </td>
            <td>
              <span className={`strat-tag ${t.status === 'open' ? 'paper' : 'live'}`}>{t.status}</span>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function SDOrderBook({ openPositions, closedTrades }: { openPositions: PTTrade[]; closedTrades: PTTrade[] }) {
  const openTrades = openPositions;
  return (
    <div style={{ padding: 16 }}>
      <div style={{ fontSize: 12, fontWeight: 500, color: 'var(--ink-3)', marginBottom: 8, textTransform: 'uppercase', letterSpacing: '0.04em' }}>Open positions</div>
      {openTrades.length > 0 ? openTrades.map(t => (
        <div key={t.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 10px', borderRadius: 'var(--radius-xs)', background: 'var(--paper-2)', marginBottom: 6 }}>
          <div>
            <span style={{ fontWeight: 500 }}>{t.sym}</span>
            <span style={{ color: t.side === 'BUY' ? 'var(--up)' : 'var(--down)', marginLeft: 8, fontSize: 11, fontWeight: 500 }}>{t.side}</span>
          </div>
          <div style={{ textAlign: 'right' }}>
            <div style={{ fontFamily: 'var(--font-mono)', fontSize: 12, fontFeatureSettings: '"tnum"' }}>{t.qty} × ₹{fmtNum(t.entry)}</div>
            <div style={{ fontFamily: 'var(--font-mono)', fontSize: 11, fontFeatureSettings: '"tnum"', color: t.pnl >= 0 ? 'var(--up)' : 'var(--down)' }}>
              {t.pnl >= 0 ? '+' : ''}₹{fmtNum(Math.abs(t.pnl), 0)} unrealised
            </div>
          </div>
        </div>
      )) : (
        <div style={{ fontSize: 12, color: 'var(--mute)', padding: '8px 0' }}>No open positions.</div>
      )}

      <div style={{ fontSize: 12, fontWeight: 500, color: 'var(--ink-3)', marginTop: 16, marginBottom: 8, textTransform: 'uppercase', letterSpacing: '0.04em' }}>
        Filled orders ({closedTrades.length})
      </div>
      {closedTrades.slice(0, 5).map(t => (
        <div key={t.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '6px 0', borderBottom: '1px solid var(--line)', fontSize: 12 }}>
          <div>
            <span style={{ fontWeight: 500 }}>{t.sym}</span>
            <span style={{ color: 'var(--mute)', marginLeft: 6 }}>{t.date}</span>
          </div>
          <div style={{ fontFamily: 'var(--font-mono)', fontSize: 11, fontFeatureSettings: '"tnum"', color: t.pnl >= 0 ? 'var(--up)' : 'var(--down)' }}>
            {t.pnl >= 0 ? '+' : ''}₹{fmtNum(Math.abs(t.pnl), 0)}
          </div>
        </div>
      ))}
      <div style={{ fontSize: 11, color: 'var(--mute)', marginTop: 8, fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"' }}>
        Slippage model: 0.1% per fill · No partial fills
      </div>
    </div>
  );
}
