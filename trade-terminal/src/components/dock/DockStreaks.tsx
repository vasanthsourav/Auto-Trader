// Streaks & goals — a small habit-formation card: consecutive green days,
// best run, consistency, and a streak goal. Reinforces the discipline story.

import { useEffect, useState } from 'react';
import { getStreaks, type Streaks } from '../../lib/itbApi';

export default function DockStreaks() {
  const [d, setD] = useState<Streaks | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    getStreaks()
      .then(r => { if (!cancelled) setD(r); })
      .catch(() => {})
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, []);

  if (loading) return <div style={{ padding: 14, color: 'var(--mute)', fontSize: 12 }}>Loading streaks…</div>;
  if (!d) return null;

  const pct = d.goal ? Math.min(100, (d.goalProgress / d.goal) * 100) : 0;

  return (
    <div style={{ padding: '12px 12px 4px' }}>
      <div style={{
        borderRadius: 14, padding: 16,
        background: 'linear-gradient(160deg, color-mix(in srgb, var(--warn) 8%, transparent), color-mix(in srgb, var(--warn) 2%, transparent))',
        border: '1px solid color-mix(in srgb, var(--warn) 20%, transparent)',
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
          <span style={{ fontSize: 16 }}>🔥</span>
          <b style={{ fontSize: 13.5 }}>Streak</b>
        </div>

        <div style={{ display: 'flex', alignItems: 'baseline', gap: 10 }}>
          <div style={{ fontSize: 40, fontWeight: 900, lineHeight: 1, color: d.currentStreak > 0 ? 'var(--warn)' : 'var(--mute)' }}>
            {d.currentStreak}
          </div>
          <div style={{ fontSize: 12.5, color: 'var(--ink-2, #475569)' }}>
            green day{d.currentStreak === 1 ? '' : 's'} in a row
          </div>
        </div>

        <p style={{ margin: '8px 0 12px', fontSize: 12, color: 'var(--ink-2, #475569)', lineHeight: 1.45 }}>
          {d.message}
        </p>

        {/* goal progress */}
        <div style={{ fontSize: 10.5, color: 'var(--mute)', display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
          <span>Streak goal</span><span>{d.goalProgress}/{d.goal}</span>
        </div>
        <div style={{ height: 7, borderRadius: 99, background: 'var(--paper-2, #f1f5f9)', overflow: 'hidden' }}>
          <div style={{ width: `${pct}%`, height: '100%', background: 'var(--warn)', borderRadius: 99, transition: 'width 0.3s' }} />
        </div>

        <div style={{ display: 'flex', gap: 16, marginTop: 12, fontSize: 11, color: 'var(--mute)' }}>
          <span>Best <b style={{ color: 'var(--ink)' }}>{d.bestStreak}</b></span>
          <span>Green days <b style={{ color: 'var(--ink)' }}>{d.greenDays}/{d.tradingDays}</b></span>
          <span>Consistency <b style={{ color: 'var(--ink)' }}>{d.consistencyPct}%</b></span>
        </div>
      </div>
    </div>
  );
}
