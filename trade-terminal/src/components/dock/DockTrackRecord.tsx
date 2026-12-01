// Track Record — the honest, verifiable performance panel. Leads with RISK
// (max drawdown, red days) then the equity curve, then EVERY day green and
// red. Data is the canonical closed-trade truth from /api/track-record — the
// same numbers the win-rate tile shows, so it can never look flattering.

import { useEffect, useState } from 'react';
import { itb, getShareToken } from '../../lib/itbApi';
import { fmtNum } from '../primitives/format';

interface DayPoint { date: string; corpus: number; pnl: number; trades: number; winRate: number; }
interface DayRef { date: string; pnl: number }
interface TrackRecord {
  mode: string;
  period: { start: string | null; end: string | null; tradingDays: number };
  capital: { starting: number; current: number; peak: number };
  returns: { absolute: number; pct: number };
  risk: { maxDrawdownAbs: number; maxDrawdownPct: number; redDays: number; greenDays: number; worstDay: DayRef | null };
  trades: { total: number; wins: number; losses: number; winRatePct: number; avgWin: number; avgLoss: number; expectancy: number; profitFactor: number | null; bestDay: DayRef | null };
  equityCurve: DayPoint[];
  disclaimer: string;
}

const signed = (v: number) => `${v >= 0 ? '+' : '−'}₹${fmtNum(Math.abs(v))}`;
const dmy = (iso: string) => {
  const [y, m, d] = iso.split('-');
  const mon = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][Number(m) - 1] || m;
  return `${d} ${mon} ${(y || '').slice(2)}`;
};

function EquityCurve({ points, start }: { points: DayPoint[]; start: number }) {
  if (points.length < 2) return null;
  const vals = [start, ...points.map(p => p.corpus)];
  const min = Math.min(...vals), max = Math.max(...vals);
  const W = 300, H = 96, pad = 5;
  const x = (i: number) => pad + i * (W - 2 * pad) / (vals.length - 1);
  const y = (v: number) => pad + (H - 2 * pad) * (1 - (v - min) / ((max - min) || 1));
  const line = vals.map((v, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
  const area = `${line} L${x(vals.length - 1).toFixed(1)},${H - pad} L${x(0).toFixed(1)},${H - pad} Z`;
  const up = vals[vals.length - 1] >= start;
  const c = up ? 'var(--up, #16a34a)' : 'var(--down, #dc2626)';
  const baseY = y(start);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" height={H} preserveAspectRatio="none" style={{ display: 'block' }}>
      <defs>
        <linearGradient id="tr-fill" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={c} stopOpacity="0.22" />
          <stop offset="100%" stopColor={c} stopOpacity="0" />
        </linearGradient>
      </defs>
      {/* start-capital baseline — above it is profit, below is loss */}
      <line x1={pad} y1={baseY} x2={W - pad} y2={baseY} stroke="var(--mute)" strokeDasharray="3 3" strokeWidth="1" opacity="0.5" />
      <path d={area} fill="url(#tr-fill)" />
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

export default function DockTrackRecord({ liveMode = false }: { liveMode?: boolean }) {
  const [data, setData] = useState<TrackRecord | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [shareMsg, setShareMsg] = useState('');

  const onShare = async () => {
    try {
      const { path } = await getShareToken();
      const url = `${window.location.origin}/${path}`;   // e.g. https://…/#/card/<token>
      if (navigator.share) {
        await navigator.share({ title: 'My Green Book practice record', url });
        setShareMsg('Shared');
      } else {
        await navigator.clipboard.writeText(url);
        setShareMsg('Link copied ✓');
      }
    } catch {
      setShareMsg('Could not share');
    }
    setTimeout(() => setShareMsg(''), 2500);
  };

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    itb.get<TrackRecord & { success: boolean }>(`/api/track-record?book=${liveMode ? 'live' : 'paper'}`)
      .then(d => { if (!cancelled) setData(d); })
      .catch(e => !cancelled && setError(e?.message || 'Failed to load track record'))
      .finally(() => !cancelled && setLoading(false));
    return () => { cancelled = true; };
  }, [liveMode]);

  if (loading) return <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>Loading track record…</div>;
  if (error) return <div style={{ padding: 20, color: 'var(--down)', fontSize: 12 }}>{error}</div>;
  if (!data || !data.equityCurve.length) return <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>No closed trades yet — the record fills in as trades close.</div>;

  const up = data.returns.absolute >= 0;
  const pf = data.trades.profitFactor;

  return (
    <div style={{ padding: '12px 12px 20px', display: 'flex', flexDirection: 'column', gap: 12 }}>
      {/* honesty badge */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <span style={{ fontSize: 10, fontWeight: 700, letterSpacing: '0.08em', textTransform: 'uppercase',
          color: data.mode === 'live' ? 'var(--down)' : 'var(--info)',
          background: data.mode === 'live' ? 'color-mix(in srgb, var(--down) 10%, transparent)' : 'color-mix(in srgb, var(--info) 10%, transparent)',
          border: `1px solid ${data.mode === 'live' ? 'color-mix(in srgb, var(--down) 28%, transparent)' : 'color-mix(in srgb, var(--info) 25%, transparent)'}`,
          borderRadius: 99, padding: '3px 9px' }}>
          {data.mode === 'live' ? '● Real money · live broker' : 'Paper · verified vs trade log'}
        </span>
        <span style={{ fontSize: 11, color: 'var(--mute)' }}>
          {data.period.start ? `${dmy(data.period.start)} – ${dmy(data.period.end || data.period.start)} · ${data.period.tradingDays} trading days` : ''}
        </span>
        <button onClick={onShare} title="Share an honest snapshot of your record"
          style={{ marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11.5, fontWeight: 700, color: 'var(--accent-text)', background: 'color-mix(in srgb, var(--accent) 10%, transparent)', border: '1px solid color-mix(in srgb, var(--accent) 28%, transparent)', borderRadius: 8, padding: '4px 10px', cursor: 'pointer' }}>
          {shareMsg || '↗ Share'}
        </button>
      </div>

      {/* headline return */}
      <div style={{ padding: '14px 16px', border: '1px solid var(--line)', borderRadius: 12, background: 'var(--card, #fff)' }}>
        <div style={{ fontSize: 11, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>Net return · {data.period.tradingDays}d</div>
        <div style={{ fontSize: 28, fontWeight: 800, color: up ? 'var(--up, #16a34a)' : 'var(--down, #dc2626)', lineHeight: 1.1, marginTop: 2 }}>
          {up ? '+' : '−'}{Math.abs(data.returns.pct)}%
        </div>
        <div style={{ fontSize: 12.5, color: 'var(--ink-3, #64748b)', marginTop: 2 }}>
          {signed(data.returns.absolute)} on ₹{fmtNum(data.capital.starting)} start · now ₹{fmtNum(data.capital.current)}
        </div>
        <EquityCurve points={data.equityCurve} start={data.capital.starting} />
      </div>

      {/* RISK FIRST */}
      <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--ink-2, #475569)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>Risk</div>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
        <Metric label="Max drawdown" value={`−${data.risk.maxDrawdownPct}%`} tone="down" sub={`−₹${fmtNum(data.risk.maxDrawdownAbs)} peak-to-trough`} />
        <Metric label="Worst day" value={data.risk.worstDay ? signed(data.risk.worstDay.pnl) : '—'} tone="down" sub={data.risk.worstDay ? dmy(data.risk.worstDay.date) : ''} />
        <Metric label="Green / red days" value={`${data.risk.greenDays} / ${data.risk.redDays}`} tone="mute" sub={`${data.period.tradingDays} sessions`} />
        <Metric label="Best day" value={data.trades.bestDay ? signed(data.trades.bestDay.pnl) : '—'} tone="up" sub={data.trades.bestDay ? dmy(data.trades.bestDay.date) : ''} />
      </div>

      {/* EDGE */}
      <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--ink-2, #475569)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>The edge</div>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
        <Metric label="Win rate" value={`${data.trades.winRatePct}%`} tone="mute" sub={`${data.trades.wins}W / ${data.trades.losses}L · ${data.trades.total} trades`} />
        <Metric label="Profit factor" value={pf == null ? '∞' : `${pf}`} tone={pf != null && pf >= 1 ? 'up' : 'down'} sub={pf != null && pf < 1 ? 'gross loss > gross win' : 'gross win / gross loss'} />
        <Metric label="Avg win" value={signed(data.trades.avgWin)} tone="up" />
        <Metric label="Avg loss" value={signed(data.trades.avgLoss)} tone="down" />
      </div>
      <div style={{ fontSize: 11, color: 'var(--mute)', lineHeight: 1.5, marginTop: -2 }}>
        Expectancy {signed(data.trades.expectancy)} per trade. A low win rate can still profit when avg win &gt; avg loss — and it can lose when it doesn't. No cherry-picking: every closed trade counts.
      </div>

      {/* DAILY RECORD */}
      <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--ink-2, #475569)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>Every day</div>
      <table className="tbl">
        <thead><tr>
          <th>Date</th>
          <th style={{ textAlign: 'right' }}>Trades</th>
          <th style={{ textAlign: 'right' }}>Win %</th>
          <th style={{ textAlign: 'right' }}>P&L</th>
          <th style={{ textAlign: 'right' }}>Corpus</th>
        </tr></thead>
        <tbody>
          {[...data.equityCurve].reverse().map(d => (
            <tr key={d.date}>
              <td>{dmy(d.date)}</td>
              <td className="num">{d.trades}</td>
              <td className="num">{d.winRate}%</td>
              <td className={`num chg ${d.pnl >= 0 ? 'up' : 'down'}`}>{signed(d.pnl)}</td>
              <td className="num">₹{fmtNum(d.corpus)}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <div style={{ fontSize: 10.5, color: 'var(--mute)', lineHeight: 1.5, borderTop: '1px solid var(--line)', paddingTop: 10 }}>
        {data.disclaimer}
      </div>
    </div>
  );
}
