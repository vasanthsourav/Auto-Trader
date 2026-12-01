// End-of-day report. Pulls /api/daily-summary which today returns the same
// closed-trade list as /api/summary plus a rolled-up stats block scoped to
// today (or the last trading day if no trades today). Useful as a "today
// review" header card.

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import { fmtCcy } from '../primitives/format';

interface DSummary {
  trades: number; wins: number; losses: number; winRate: number;
  totalPnl: number; avgPnl: number; bestPnl: number; worstPnl: number;
}

interface DSResponse {
  date: string;
  summary: DSummary;
  trades: Array<{
    symbol: string; side: string; qty: number;
    entry: number; exitPrice: number; pnl: number;
    exitReason?: string; exitTime?: string;
  }>;
}

// `liveMode` is REQUIRED (2026-07-31). This fetched the paper endpoint
// unconditionally, so the LIVE dashboard showed practice numbers — a -Rs 5,525
// paper day, with paper MFO symbols in the exit list — as "Today's summary"
// directly under the real positions.
export default function DailySummary({ liveMode = false }: { liveMode?: boolean }) {
  const [data, setData] = useState<DSResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setData(null);                      // don't show the other book while refetching
    itb.get<DSResponse>(`/api/daily-summary?book=${liveMode ? 'live' : 'paper'}`)
      .then(d => { if (!cancelled) setData(d); })
      .catch((e: Error) => { if (!cancelled) setError(e.message); });
    return () => { cancelled = true; };
  }, [liveMode]);

  if (error) return null; // fail-quiet — this is supplementary
  if (!data) return null;

  const { summary, trades, date } = data;
  const isToday = trades.length > 0;
  const win = summary.totalPnl >= 0;

  return (
    <div className="pt-section" style={{ marginBottom: 16 }}>
      <div className="pt-section-head">
        <h3>Today's summary</h3>
        <span style={{ fontSize: 11, color: 'var(--mute)', fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"' }}>
          {date}{!isToday && ' · no closed trades today'}
        </span>
      </div>
      {/* BENTO (2026-08-03) — 5 tracks, not 4, so the headline tile can span two.
          In a bento grid the SIZE of a tile is what ranks it, which is why
          Today's P&L is the only double-width one. */}
      <div style={{ padding: 16, display: 'grid', gridTemplateColumns: 'repeat(5, 1fr)', gap: 12 }}>
        <Tile label={isToday ? "Today's P&L" : 'Latest P&L'}
              value={(win ? '+' : '') + fmtCcy(summary.totalPnl)}
              hero
              color={win ? 'var(--up)' : summary.totalPnl < 0 ? 'var(--down)' : 'var(--ink)'} />
        <Tile label="Trades" value={String(summary.trades)} sub={`${summary.wins}W / ${summary.losses}L`} />
        <Tile label="Win rate" value={`${summary.winRate.toFixed(1)}%`} />
        <Tile label="Best / Worst"
              value={(summary.bestPnl >= 0 ? '+' : '') + fmtCcy(summary.bestPnl)}
              sub={(summary.worstPnl >= 0 ? '+' : '') + fmtCcy(summary.worstPnl)} />
      </div>
      {trades.length > 0 && (
        <div style={{ padding: '0 16px 16px' }}>
          <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', marginBottom: 6, fontWeight: 500 }}>
            Today's exits
          </div>
          <table className="tbl">
            <thead>
              <tr>
                <th>Time</th><th>Symbol</th><th>Side</th>
                <th style={{ textAlign: 'right' }}>Qty</th>
                <th style={{ textAlign: 'right' }}>Entry → Exit</th>
                <th>Reason</th>
                <th style={{ textAlign: 'right' }}>P&amp;L</th>
              </tr>
            </thead>
            <tbody>
              {trades.map((t, i) => {
                const tw = t.pnl >= 0;
                return (
                  <tr key={i}>
                    <td style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--mute)', fontFeatureSettings: '"tnum"' }}>{t.exitTime?.slice(11, 16) ?? '—'}</td>
                    <td style={{ fontWeight: 500 }}>{t.symbol}</td>
                    <td style={{ color: t.side === 'BUY' ? 'var(--up)' : 'var(--down)', fontSize: 12, fontWeight: 500 }}>{t.side}</td>
                    <td className="num">{t.qty}</td>
                    <td className="num">{t.entry} → {t.exitPrice}</td>
                    <td style={{ fontSize: 11, color: 'var(--mute)' }}>{t.exitReason ?? ''}</td>
                    <td className="num" style={{ color: tw ? 'var(--up)' : 'var(--down)' }}>
                      {tw ? '+' : ''}{fmtCcy(t.pnl)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Tile({ label, value, sub, color, hero }: {
  label: string; value: string; sub?: string; color?: string; hero?: boolean;
}) {
  return (
    // Bento tile: a flat card on the neutral ground, defined by a hairline and a
    // soft shadow rather than a fill difference. var(--card) keeps dark correct.
    <div style={{
      gridColumn: hero ? 'span 2' : undefined,
      padding: hero ? '14px 16px' : 12, borderRadius: 12,
      background: 'var(--card)', border: '1px solid var(--line)',
      boxShadow: '0 1px 2px rgba(16,24,40,.06)',
      display: 'flex', flexDirection: 'column', justifyContent: 'center',
    }}>
      <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', fontWeight: 500 }}>{label}</div>
      <div style={{ fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"', fontSize: hero ? 28 : 18, fontWeight: hero ? 600 : 500, letterSpacing: hero ? '-.02em' : undefined, marginTop: 4, color: color || 'var(--ink)' }}>{value}</div>
      {sub && <div style={{ fontSize: 11, color: 'var(--mute)', marginTop: 2, fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"' }}>{sub}</div>}
    </div>
  );
}
