/**
 * Admin · P&L performance — the monthly calendar, per user.
 *
 * Reuses `PTCalendar` verbatim rather than drawing a second grid: the operator
 * already reads that layout on their own dashboard (Saturday far-left, Sunday
 * far-right, Mon-Fri as one uninterrupted trading block), and a differently
 * shaped calendar in the admin portal would be a new thing to learn for no gain.
 *
 * WHAT A CALENDAR IS GOOD AT, and what it hides. It answers "which DAYS hurt"
 * instantly — clusters, streaks, and the one square that ate the month are all
 * visible without reading a number. What it cannot show is whether a red day
 * was bad luck or a bad system, so the summary above it carries day-level
 * win rate and the best/worst squares by name: on the paper book only 29.8% of
 * days are green, which is the sort of fact a grid of colours makes you feel
 * but never quite states.
 *
 * THE TWO BOOKS ARE SEPARATE by default. Paper measures the strategy, live
 * measures the money; summing them produces a number that answers neither
 * question. "Both" exists because the operator sometimes wants the household
 * total, and it is an explicit choice rather than the default.
 */
import { useCallback, useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import PTCalendar, { type DailyCell } from '../paper-trade/PTCalendar';
import '../../styles/admin.css';

interface DayRef { date: string; pnl: number; trades: number }
interface Summary {
  net: number; tradingDays: number; greenDays: number; redDays: number;
  dayWinPct: number | null; avgDay: number; trades: number;
  bestDay: DayRef | null; worstDay: DayRef | null;
}
interface Resp {
  success: boolean; book: string; account: string; days: number;
  daily: DailyCell[]; summary: Summary;
}

const inr = (n: number) =>
  `${n < 0 ? '-' : ''}₹${Math.abs(Math.round(n)).toLocaleString('en-IN')}`;
const dirClass = (n?: number | null) =>
  n == null ? 'a-flat' : n > 0 ? 'a-up' : n < 0 ? 'a-down' : 'a-flat';

function Tile({ label, value, cls, tint, hero, title }: {
  label: string; value: string; cls?: string; tint?: string;
  hero?: boolean; title?: string;
}) {
  return (
    <div className={`a-tile ${tint ? `a-tile--${tint}` : ''}`}
         title={title} style={{ cursor: title ? 'help' : undefined }}>
      <div className="a-tile-label">{label}</div>
      <div className={`${hero ? 'a-hero' : 'a-tile-value'} ${cls || ''}`}>{value}</div>
    </div>
  );
}

export default function AdminPnl({ token }: { token: string }) {
  const [accounts, setAccounts] = useState<string[]>([]);
  const [account, setAccount] = useState('');
  const [book, setBook] = useState<'paper' | 'live' | 'both'>('paper');
  const [days, setDays] = useState(180);
  const [data, setData] = useState<Resp | null>(null);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    itb.get<{ accounts: { uid: string }[] }>(
      `/api/admin/accounts?deep=false&adminToken=${encodeURIComponent(token)}`)
      .then((r) => setAccounts((r.accounts || []).map((a) => a.uid)))
      .catch(() => { /* the filter is optional — never block the page on it */ });
  }, [token]);

  const load = useCallback(async () => {
    setBusy(true); setErr('');
    try {
      setData(await itb.get<Resp>(
        `/api/admin/pnl-calendar?book=${book}&days=${days}`
        + `&target=${encodeURIComponent(account)}`
        + `&adminToken=${encodeURIComponent(token)}`));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally { setBusy(false); }
  }, [token, account, book, days]);

  useEffect(() => { void load(); }, [load]);

  const s = data?.summary;
  const pill = (active: boolean): React.CSSProperties => ({
    font: 'inherit', fontSize: 12, fontWeight: 600, cursor: 'pointer',
    padding: '6px 13px', borderRadius: 10,
    color: active ? '#fff' : 'var(--a-ink-2)',
    background: active ? 'var(--a-brand)' : 'var(--a-surface)',
    border: `1px solid ${active ? 'var(--a-brand)' : 'var(--a-line)'}`,
  });

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        {(['paper', 'live', 'both'] as const).map((b) => (
          <button key={b} onClick={() => setBook(b)} style={pill(book === b)}>
            {b === 'paper' ? 'Paper book' : b === 'live' ? 'Real money' : 'Both'}
          </button>
        ))}
        <span style={{ width: 8 }} />
        <select className="a-select" value={account}
                onChange={(e) => setAccount(e.target.value)}>
          <option value="">All accounts</option>
          {accounts.map((a) => <option key={a} value={a}>{a}</option>)}
        </select>
        <select className="a-select" value={days}
                onChange={(e) => setDays(Number(e.target.value))}>
          {[60, 90, 180, 365].map((d) => <option key={d} value={d}>Last {d} days</option>)}
        </select>
        <button className="a-btn" onClick={() => void load()} disabled={busy}>
          {busy ? 'Loading…' : 'Refresh'}
        </button>
      </div>

      {err && (
        <div className="a-card a-card--down">
          <span className="a-status"><i className="a-dot a-dot--critical" />{err}</span>
        </div>
      )}

      {s && (
        <div className={`a-card ${s.net >= 0 ? 'a-card--up' : 'a-card--down'}`}>
          <div className="a-tiles">
            <Tile label={`${book} net · ${data?.account}`} value={inr(s.net)}
                  cls={dirClass(s.net)} hero tint={s.net >= 0 ? 'up' : 'down'} />
            <Tile label="trading days" value={String(s.tradingDays)} tint="c4" />
            <Tile label="green days" value={String(s.greenDays)} cls="a-up" tint="c3" />
            <Tile label="red days" value={String(s.redDays)} cls="a-down" tint="c2" />
            <Tile label="day win rate"
                  value={s.dayWinPct != null ? `${s.dayWinPct}%` : '—'} tint="c1"
                  title="share of trading days that finished green — not the per-trade win rate" />
            <Tile label="avg day" value={inr(s.avgDay)} cls={dirClass(s.avgDay)} tint="c6" />
            <Tile label="trades" value={String(s.trades)} tint="c5" />
          </div>
          {(s.bestDay || s.worstDay) && (
            <div className="a-muted" style={{ marginTop: 10, fontSize: 11.5, lineHeight: 1.5 }}>
              {s.bestDay && (
                <>Best day <b className="a-up">{s.bestDay.date}</b> {inr(s.bestDay.pnl)}
                  {' '}({s.bestDay.trades} trades)</>
              )}
              {s.bestDay && s.worstDay && ' · '}
              {s.worstDay && (
                <>Worst day <b className="a-down">{s.worstDay.date}</b> {inr(s.worstDay.pnl)}
                  {' '}({s.worstDay.trades} trades)</>
              )}
            </div>
          )}
        </div>
      )}

      <div className="a-card">
        <div className="a-sectionhead">
          P&amp;L performance · {book === 'live' ? 'real money' : book} ·{' '}
          {data?.account === 'all' ? 'all accounts' : data?.account}
        </div>
        {data && data.daily.length > 0
          ? <PTCalendar dailyPnL={data.daily} />
          : <div className="a-muted" style={{ padding: '18px 2px' }}>
              {busy ? 'Loading…' : 'No closed trades in this window.'}
            </div>}
      </div>
    </div>
  );
}
