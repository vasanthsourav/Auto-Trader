// Discipline leaderboard — ranks traders on risk control + consistency +
// edge, NOT raw returns. On-brand: rewards the behaviour we teach, the
// inverse of returns-chasing leaderboards. Others are anonymised.

import { useEffect, useState } from 'react';
import { getLeaderboard, type Leaderboard, type LeaderRow } from '../../lib/itbApi';

function medal(rank: number): string {
  return rank === 1 ? '🥇' : rank === 2 ? '🥈' : rank === 3 ? '🥉' : `#${rank}`;
}

function RowView({ r }: { r: LeaderRow }) {
  return (
    <div style={{
      display: 'grid', gridTemplateColumns: '38px 1fr auto', alignItems: 'center', gap: 10,
      padding: '9px 12px', borderRadius: 10,
      background: r.isMe ? 'color-mix(in srgb, var(--accent) 9%, transparent)' : 'transparent',
      border: `1px solid ${r.isMe ? 'color-mix(in srgb, var(--accent) 30%, transparent)' : 'var(--line)'}`,
      marginBottom: 6,
    }}>
      <div style={{ fontSize: 15, fontWeight: 800, textAlign: 'center', color: 'var(--ink-2, #334155)' }}>{medal(r.rank)}</div>
      <div style={{ minWidth: 0 }}>
        <div style={{ fontWeight: r.isMe ? 800 : 600, fontSize: 13, color: r.isMe ? 'var(--accent)' : 'var(--ink)' }}>
          {r.handle}
        </div>
        <div style={{ fontSize: 10.5, color: 'var(--mute)', marginTop: 1 }}>
          risk {r.riskControl}% · consistency {r.consistency}% · DD -{r.drawdownPct}% · {r.winRatePct}% win · {r.trades} trades
        </div>
      </div>
      <div style={{ textAlign: 'right' }}>
        <div style={{ fontSize: 18, fontWeight: 800, color: 'var(--ink)' }}>{r.score}</div>
        <div style={{ fontSize: 9.5, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>discipline</div>
      </div>
    </div>
  );
}

export default function DockLeaderboard() {
  const [data, setData] = useState<Leaderboard | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true); setFailed(false);
    getLeaderboard()
      .then(d => { if (!cancelled) setData(d); })
      .catch(() => { if (!cancelled) setFailed(true); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [tick]);

  if (loading) return <div style={{ padding: 14, color: 'var(--mute)', fontSize: 12 }}>Loading the leaderboard…</div>;
  if (failed || !data) return (
    <div style={{ padding: 14, fontSize: 12, color: 'var(--mute)' }}>
      Couldn’t load the leaderboard.{' '}
      <button onClick={() => setTick(t => t + 1)} style={{ color: 'var(--accent-text)', background: 'none', border: 'none', fontWeight: 700, cursor: 'pointer', padding: 0 }}>Retry</button>
    </div>
  );

  const youOutside = data.you && !data.top.some(r => r.isMe);

  return (
    <div style={{ padding: '12px 12px 18px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
        <span style={{ fontSize: 16 }}>🏆</span>
        <b style={{ fontSize: 13.5 }}>Discipline leaderboard</b>
      </div>
      <div style={{ fontSize: 11, color: 'var(--mute)', marginBottom: 12, lineHeight: 1.4 }}>
        {data.basis}
      </div>

      {data.total === 0
        ? <div style={{ fontSize: 12, color: 'var(--mute)' }}>No ranked traders yet — a trader needs a handful of closed trades to appear. Keep practising and you’ll show up here.</div>
        : data.top.map(r => <RowView key={r.rank} r={r} />)}

      {youOutside && data.you && (
        <>
          <div style={{ textAlign: 'center', color: 'var(--mute)', fontSize: 11, margin: '4px 0 6px' }}>· · ·</div>
          <RowView r={data.you} />
        </>
      )}
    </div>
  );
}
