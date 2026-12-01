// Performance — the forward-test scorecard. Leads with an HONEST edge verdict
// (is this actually making money, net of cost?), then the equity curve and the
// metrics that matter: win rate, expectancy, profit factor, Sharpe, max drawdown,
// green-day rate. Off /api/performance/report — the same canonical net-of-cost
// P&L as every tile, stamped with a frozen-ruleset fingerprint so a window of
// these numbers is a real forward test, not a moving target.

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import { fmtNum } from '../primitives/format';
import { useAnimatedNumber } from '../primitives/useAnimatedNumber';

interface DayRef { date: string; pnl: number }
interface CurvePoint { date: string; cum_pnl: number }
interface PerfReport {
  ok: boolean;
  window_days: number;
  sessions: number;
  green_days: number;
  green_day_rate_pct: number;
  trades: number;
  win_rate_pct: number;
  net_pnl: number;
  expectancy_per_trade: number;
  avg_win: number;
  avg_loss: number;
  profit_factor: number | null;
  max_drawdown: number;
  max_drawdown_pct_of_corpus: number | null;
  sharpe_annualised: number | null;
  best_day: DayRef | null;
  worst_day: DayRef | null;
  corpus: number;
  ruleset_tag: string;
  equity_curve: CurvePoint[];
  verdict: string;
  note?: string;
}

const signed = (v: number) => `${v >= 0 ? '+' : '−'}₹${fmtNum(Math.abs(v))}`;
const dmy = (iso: string) => {
  const [y, m, d] = iso.split('-');
  const mon = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][Number(m) - 1] || m;
  return `${d} ${mon} ${(y || '').slice(2)}`;
};

// verdict tone: green = proven edge, amber = thin/marginal, red = no edge yet
function verdictTone(net: number, pf: number | null): 'up' | 'warn' | 'down' {
  if (net > 0 && (pf ?? 0) >= 1.3) return 'up';
  if (net > 0) return 'warn';
  return 'down';
}

function CumCurve({ points }: { points: CurvePoint[] }) {
  if (points.length < 2) return null;
  const vals = points.map(p => p.cum_pnl);
  const min = Math.min(0, ...vals), max = Math.max(0, ...vals);
  const W = 300, H = 96, pad = 5;
  const x = (i: number) => pad + i * (W - 2 * pad) / (vals.length - 1);
  const y = (v: number) => pad + (H - 2 * pad) * (1 - (v - min) / ((max - min) || 1));
  const line = vals.map((v, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
  const area = `${line} L${x(vals.length - 1).toFixed(1)},${H - pad} L${x(0).toFixed(1)},${H - pad} Z`;
  const up = vals[vals.length - 1] >= 0;
  const c = up ? 'var(--up, #16a34a)' : 'var(--down, #dc2626)';
  const zeroY = y(0);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" height={H} preserveAspectRatio="none" style={{ display: 'block' }}>
      <defs>
        <linearGradient id="perf-fill" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={c} stopOpacity="0.22" />
          <stop offset="100%" stopColor={c} stopOpacity="0" />
        </linearGradient>
      </defs>
      {/* break-even baseline — above is cumulative profit, below is loss */}
      <line x1={pad} y1={zeroY} x2={W - pad} y2={zeroY} stroke="var(--mute)" strokeDasharray="3 3" strokeWidth="1" opacity="0.5" />
      <path d={area} fill="url(#perf-fill)" />
      <path d={line} fill="none" stroke={c} strokeWidth="1.8" strokeLinejoin="round" />
    </svg>
  );
}

function Metric({ label, value, tone, sub }: { label: string; value: string; tone?: 'up' | 'down' | 'mute'; sub?: string }) {
  const color = tone === 'up' ? 'var(--up, #16a34a)' : tone === 'down' ? 'var(--down, #dc2626)' : 'var(--ink)';
  return (
    <div style={{ padding: '10px 12px', border: '1px solid var(--line)', borderRadius: 10, background: 'var(--card, #fff)' }}>
      <div style={{ fontSize: 10.5, letterSpacing: '0.06em', textTransform: 'uppercase', color: 'var(--mute)' }}>{label}</div>
      <div style={{ fontSize: 18, fontWeight: 700, color, marginTop: 2 }}>{value}</div>
      {sub && <div style={{ fontSize: 10.5, color: 'var(--mute)', marginTop: 1 }}>{sub}</div>}
    </div>
  );
}

const WINDOWS = [7, 30, 90];

export default function DockPerformance({ liveMode = false }: { liveMode?: boolean }) {
  const [days, setDays] = useState(30);
  const [data, setData] = useState<PerfReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const animatedNet = useAnimatedNumber(data?.net_pnl ?? 0);   // count-up headline
  const book = liveMode ? 'live' : 'paper';

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    itb.get<PerfReport & { success: boolean }>(`/api/performance/report?days=${days}&book=${book}`)
      .then(d => { if (!cancelled) { setData(d); setError(''); } })
      .catch(e => !cancelled && setError(e?.message || 'Failed to load performance'))
      .finally(() => !cancelled && setLoading(false));
    return () => { cancelled = true; };
  }, [days, book]);

  const windowBar = (
    <div style={{ display: 'inline-flex', gap: 4, background: 'var(--paper-2)', borderRadius: 8, padding: 3 }}>
      {WINDOWS.map(w => (
        <button key={w} onClick={() => setDays(w)}
          style={{ fontSize: 11.5, fontWeight: 700, padding: '3px 10px', borderRadius: 6, border: 'none', cursor: 'pointer',
            background: days === w ? 'var(--accent, #059669)' : 'transparent',
            color: days === w ? 'var(--accent-ink, #fff)' : 'var(--ink-2)' }}>
          {w}d
        </button>
      ))}
    </div>
  );

  if (loading) return <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>Loading performance…</div>;
  if (error) return <div style={{ padding: 20, color: 'var(--down)', fontSize: 12 }}>{error}</div>;
  if (!data || !data.trades) return (
    <div style={{ padding: '12px 12px 20px', display: 'flex', flexDirection: 'column', gap: 12 }}>
      {windowBar}
      <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>No closed trades in this window yet — the scorecard fills in as trades close.</div>
    </div>
  );

  const tone = verdictTone(data.net_pnl, data.profit_factor);
  const vColor = tone === 'up' ? 'var(--accent)' : tone === 'warn' ? 'var(--warn)' : 'var(--down)';
  const vBg = tone === 'up' ? 'color-mix(in srgb, var(--accent) 10%, transparent)' : tone === 'warn' ? 'color-mix(in srgb, var(--warn) 10%, transparent)' : 'color-mix(in srgb, var(--down) 10%, transparent)';
  const vBorder = tone === 'up' ? 'color-mix(in srgb, var(--accent) 28%, transparent)' : tone === 'warn' ? 'color-mix(in srgb, var(--warn) 28%, transparent)' : 'color-mix(in srgb, var(--down) 28%, transparent)';
  const up = data.net_pnl >= 0;
  const pf = data.profit_factor;

  return (
    <div style={{ padding: '12px 12px 20px', display: 'flex', flexDirection: 'column', gap: 12 }}>
      {/* window switch + book badge + frozen-ruleset fingerprint */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        {windowBar}
        <span style={{ fontSize: 10, fontWeight: 700, letterSpacing: '0.06em', textTransform: 'uppercase',
          color: liveMode ? 'var(--down)' : 'var(--accent)',
          background: liveMode ? 'color-mix(in srgb, var(--down) 10%, transparent)' : 'color-mix(in srgb, var(--accent) 10%, transparent)',
          border: `1px solid ${liveMode ? 'color-mix(in srgb, var(--down) 28%, transparent)' : 'color-mix(in srgb, var(--accent) 28%, transparent)'}`,
          borderRadius: 99, padding: '3px 9px' }}>
          {liveMode ? '● Real money' : 'Paper'}
        </span>
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginTop: -6 }}>
        <span title="Fingerprint of the strategy-defining settings. Constant across a window ⇒ the rules were frozen — a real forward test."
          style={{ marginLeft: 'auto', fontSize: 10.5, color: 'var(--mute)', fontFamily: 'var(--font-mono, monospace)' }}>
          ruleset {data.ruleset_tag}
        </span>
      </div>

      {/* HONEST VERDICT — the whole point */}
      <div style={{ padding: '12px 14px', border: `1px solid ${vBorder}`, borderRadius: 12, background: vBg }}>
        <div style={{ fontSize: 10, fontWeight: 700, letterSpacing: '0.08em', textTransform: 'uppercase', color: vColor }}>
          Edge verdict · {data.sessions} sessions
        </div>
        <div style={{ fontSize: 12.5, fontWeight: 600, color: vColor, marginTop: 4, lineHeight: 1.45 }}>
          {data.verdict}
        </div>
      </div>

      {/* headline net P&L + cumulative curve */}
      <div style={{ padding: '14px 16px', border: '1px solid var(--line)', borderRadius: 12, background: 'var(--card, #fff)' }}>
        <div style={{ fontSize: 11, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>Net P&L · {data.window_days}d · after costs</div>
        <div style={{ fontSize: 28, fontWeight: 800, color: up ? 'var(--up, #16a34a)' : 'var(--down, #dc2626)', lineHeight: 1.1, marginTop: 2 }}>
          {signed(animatedNet)}
        </div>
        <div style={{ fontSize: 12.5, color: 'var(--ink-3, #64748b)', marginTop: 2 }}>
          {data.trades} trades · {data.win_rate_pct}% win · expectancy {signed(data.expectancy_per_trade)}/trade
        </div>
        <CumCurve points={data.equity_curve} />
      </div>

      {/* RISK FIRST */}
      <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--ink-2, #475569)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>Risk</div>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
        <Metric label="Max drawdown" value={data.max_drawdown_pct_of_corpus != null ? `−${Math.abs(data.max_drawdown_pct_of_corpus)}%` : signed(data.max_drawdown)} tone="down" sub={`${signed(data.max_drawdown)} peak-to-trough`} />
        <Metric label="Sharpe (annualised)" value={data.sharpe_annualised != null ? `${data.sharpe_annualised}` : '—'} tone={data.sharpe_annualised != null && data.sharpe_annualised >= 1 ? 'up' : data.sharpe_annualised != null && data.sharpe_annualised < 0 ? 'down' : 'mute'} sub="risk-adjusted return" />
        <Metric label="Green-day rate" value={`${data.green_day_rate_pct}%`} tone={data.green_day_rate_pct >= 60 ? 'up' : 'mute'} sub={`${data.green_days} / ${data.sessions} sessions`} />
        <Metric label="Worst day" value={data.worst_day ? signed(data.worst_day.pnl) : '—'} tone="down" sub={data.worst_day ? dmy(data.worst_day.date) : ''} />
      </div>

      {/* EDGE */}
      <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--ink-2, #475569)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>The edge</div>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
        <Metric label="Profit factor" value={pf == null ? '∞' : `${pf}`} tone={pf != null && pf >= 1.3 ? 'up' : pf != null && pf >= 1 ? 'mute' : 'down'} sub={pf != null && pf < 1 ? 'gross loss > gross win' : 'gross win / gross loss'} />
        <Metric label="Win rate" value={`${data.win_rate_pct}%`} tone="mute" sub={`${data.trades} trades`} />
        <Metric label="Avg win" value={signed(data.avg_win)} tone="up" />
        <Metric label="Avg loss" value={signed(data.avg_loss)} tone="down" />
      </div>

      <div style={{ fontSize: 11, color: 'var(--mute)', lineHeight: 1.5, marginTop: -2 }}>
        Net of costs; every closed trade counts — no cherry-picking. Proven edge (before scaling size): profit factor &gt; 1.3, positive expectancy, and a shallow drawdown. Best day {data.best_day ? signed(data.best_day.pnl) : '—'}.
      </div>
    </div>
  );
}
