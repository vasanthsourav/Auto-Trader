import { useMemo, useState } from 'react';
import { fmtNum } from '../primitives/format';

// Monthly P&L calendar — Saturday far-left, Sunday far-right, Mon–Fri as one
// uninterrupted trading block in the middle (user directive 2026-07-03).
// Extracted verbatim from PaperTradeDashboard.tsx (2026-07-21 file split) —
// behaviour unchanged.

export interface DailyCell {
  date: string;
  pnl: number;
  trades: number;
  wins?: number;
  losses?: number;
  winRate?: number;
}

export default function PTCalendar({ dailyPnL }: { dailyPnL: DailyCell[] }) {
  // Weekend at the EDGES (user directive 2026-07-03): Saturday far left,
  // Sunday far right, Mon–Fri as one uninterrupted trading block in the
  // middle. A row is a Mon-start week; its Saturday (end of that week)
  // renders leftmost and its Sunday rightmost.
  const days = ['Sat', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sun'];
  // Group rows by ISO YYYY-MM, then place day-cells at explicit [row, col].
  // useMemo so hook order stays stable across renders even when dailyPnL
  // transitions from [] (initial fetch) to populated — earlier version
  // had a conditional `useState` after an early-return, which violated
  // the rules of hooks and silently broke the whole P&L performance card.
  const { months, monthKeys } = useMemo(() => {
    const map = new Map<string, DailyCell[]>();
    for (const d of dailyPnL) {
      const m = d.date.slice(0, 7);
      const list = map.get(m) ?? [];
      list.push(d);
      map.set(m, list);
    }
    return { months: map, monthKeys: [...map.keys()].sort() };
  }, [dailyPnL]);
  const latestMonth = monthKeys.length > 0 ? monthKeys[monthKeys.length - 1] : '';
  const [monthKey, setMonthKey] = useState<string>(latestMonth);
  // If the data set's latest month moves past our selection (next month,
  // EOD rollover, etc.) snap to the newest month so the user always lands
  // on the freshest data on first paint.
  const effectiveMonthKey = monthKey || latestMonth;
  if (monthKeys.length === 0) {
    return <div style={{ padding: 24, color: 'var(--mute)', fontSize: 12 }}>No closed trades yet.</div>;
  }
  const idx = monthKeys.indexOf(effectiveMonthKey);
  const rows = months.get(effectiveMonthKey) ?? [];
  const monthLabel = new Date(effectiveMonthKey + '-01').toLocaleDateString('en-IN', { month: 'long', year: 'numeric' });
  const first = new Date(effectiveMonthKey + '-01');
  const byDay = new Map(rows.map(r => [Number(r.date.slice(8, 10)), r]));
  const daysInMonth = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate();
  // Explicit placement: dates don't flow linearly in a Sat|Mon–Fri|Sun
  // grid, so compute each date's (weekRow, column) directly. Week rows
  // are Monday-start; a week's Saturday sits in col 0, Sunday in col 6.
  const mondayOffset = (first.getDay() + 6) % 7; // Mon=0 … Sun=6
  const numRows = Math.ceil((mondayOffset + daysInMonth) / 7);
  const cells: Array<{ day: number; row: DailyCell | undefined } | null> =
    Array(numRows * 7).fill(null);
  const COL: Record<number, number> = { 6: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 0: 6 }; // getDay → column
  for (let day = 1; day <= daysInMonth; day++) {
    const dow = new Date(first.getFullYear(), first.getMonth(), day).getDay();
    const weekRow = Math.floor((mondayOffset + day - 1) / 7);
    cells[weekRow * 7 + COL[dow]] = { day, row: byDay.get(day) };
  }

  // Month-level totals so the header tells the user how the month went
  // at a glance (P&L + win-rate across all trade days in this month).
  let mPnl = 0, mWins = 0, mLosses = 0, mTrades = 0;
  for (const r of rows) {
    mPnl += r.pnl ?? 0;
    mWins += r.wins ?? 0;
    mLosses += r.losses ?? 0;
    mTrades += r.trades ?? 0;
  }
  const mDecided = mWins + mLosses;
  const mWinRate = mDecided > 0 ? (mWins / mDecided) * 100 : 0;
  const mPnlClass = mPnl > 0 ? 'pos' : mPnl < 0 ? 'neg' : 'zero';
  const mPnlColor = mPnl > 0 ? 'var(--up)' : mPnl < 0 ? 'var(--down)' : 'var(--mute)';

  return (
    <div>
      <div style={{
        padding: '10px 16px 4px', display: 'flex', alignItems: 'center',
        justifyContent: 'space-between', gap: 12, flexWrap: 'wrap',
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <button
            className="pt-cal-nav"
            disabled={idx <= 0}
            onClick={() => idx > 0 && setMonthKey(monthKeys[idx - 1])}
            aria-label="Previous month"
            style={navBtn(idx <= 0)}
          >‹</button>
          <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink)' }}>{monthLabel}</div>
          <button
            className="pt-cal-nav"
            disabled={idx >= monthKeys.length - 1}
            onClick={() => idx < monthKeys.length - 1 && setMonthKey(monthKeys[idx + 1])}
            aria-label="Next month"
            style={navBtn(idx >= monthKeys.length - 1)}
          >›</button>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 14, fontSize: 12 }}>
          <span style={{ color: 'var(--mute)' }}>
            Win rate <strong style={{ color: 'var(--ink)' }}>{mDecided > 0 ? `${mWinRate.toFixed(1)}%` : '—'}</strong>
            {mDecided > 0 && <span style={{ color: 'var(--mute)' }}> ({mWins}W / {mLosses}L)</span>}
          </span>
          <span style={{ color: 'var(--mute)' }}>
            Net <strong className={mPnlClass} style={{ color: mPnlColor }}>
              {mPnl === 0 ? '—' : (mPnl > 0 ? '+' : '') + fmtNum(mPnl, 0)}
            </strong>
            <span style={{ color: 'var(--mute)' }}> · {mTrades} trades</span>
          </span>
        </div>
      </div>
      <div className="pt-cal">
        {days.map(d => (
          <div className={`pt-cal-day ${d === 'Sat' || d === 'Sun' ? 'wkend' : ''}`} key={d}>{d}</div>
        ))}
        {cells.map((c, i) => {
          if (!c) return <div key={i} />;
          const isWeekend = i % 7 === 0 || i % 7 === 6; // Sat (left) / Sun (right)
          const pnl = c.row?.pnl ?? 0;
          const cls = (pnl > 0 ? 'pos' : pnl < 0 ? 'neg' : 'zero')
            + (isWeekend && !c.row ? ' wkend' : '');
          const wins = c.row?.wins ?? 0;
          const losses = c.row?.losses ?? 0;
          const decided = wins + losses;
          const wr = c.row?.winRate ?? (decided > 0 ? (wins / decided) * 100 : 0);
          const trades = c.row?.trades ?? 0;
          const dateStr = c.row?.date ?? `${effectiveMonthKey}-${String(c.day).padStart(2, '0')}`;
          const title = c.row
            ? `${dateStr}\n₹${pnl.toLocaleString()} · ${trades} trade${trades === 1 ? '' : 's'}` +
              (decided > 0 ? `\nWin rate ${wr.toFixed(0)}% (${wins}W / ${losses}L)` : '')
            : dateStr;
          return (
            <div key={i} className={`pt-cal-cell ${cls}`} title={title}>
              <span className="d">{c.day}</span>
              <span className="v">{!c.row || pnl === 0 ? '—' : (pnl > 0 ? '+' : '') + fmtNum(pnl, 0)}</span>
              {decided > 0 && (
                <span className="wr">{wr.toFixed(0)}% · {wins}/{decided}</span>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

function navBtn(disabled: boolean): React.CSSProperties {
  return {
    border: '1px solid var(--line)', background: 'transparent',
    color: disabled ? 'var(--mute)' : 'var(--ink)',
    width: 22, height: 22, borderRadius: 6, lineHeight: '20px',
    fontSize: 14, cursor: disabled ? 'not-allowed' : 'pointer',
    opacity: disabled ? 0.4 : 1, padding: 0,
  };
}
