// Weekly AI coaching card — the analyst's per-user edge map turned into a
// warm "here's what to practise next" note. Rule-based for everyone; a
// personal AI narrative for Managed-AI subscribers. Practice, not advice.

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';

interface Insight { factor: string; winRate: number; n: number; text: string }
interface Weekly {
  ai: boolean;
  week: { netPnl: number; trades: number; winRatePct: number; greenDays: number; days: number };
  strengths: Insight[];
  focus: Insight[];
  narrative: string;
  upsell: string | null;
}

export default function DockCoach() {
  const [data, setData] = useState<Weekly | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [tick, setTick] = useState(0);   // bump to retry

  useEffect(() => {
    let cancelled = false;
    setLoading(true); setFailed(false);
    itb.get<Weekly & { success: boolean }>('/api/coaching/weekly')
      .then(d => { if (!cancelled) setData(d); })
      .catch(() => { if (!cancelled) setFailed(true); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [tick]);

  if (loading) return <div style={{ padding: 14, color: 'var(--mute)', fontSize: 12 }}>Loading your coach…</div>;
  if (failed || !data) return (
    <div style={{ padding: 14, fontSize: 12, color: 'var(--mute)' }}>
      Couldn’t load your coach just now.{' '}
      <button onClick={() => setTick(t => t + 1)} style={{ color: 'var(--accent-text)', background: 'none', border: 'none', fontWeight: 700, cursor: 'pointer', padding: 0 }}>Retry</button>
    </div>
  );

  const line = (i: Insight, good: boolean) => (
    <div key={i.factor} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', padding: '7px 0', borderTop: '1px solid var(--line)' }}>
      <span style={{ fontSize: 13 }}>{good ? '✅' : '🎯'}</span>
      <span style={{ fontSize: 12.5, color: 'var(--ink, #0f172a)', lineHeight: 1.4 }}>{i.text}</span>
    </div>
  );

  return (
    <div style={{ padding: '12px 12px 4px' }}>
      <div style={{
        borderRadius: 14, padding: 16,
        background: 'linear-gradient(160deg, color-mix(in srgb, var(--accent) 8%, transparent), color-mix(in srgb, var(--accent) 2%, transparent))',
        border: '1px solid color-mix(in srgb, var(--accent) 20%, transparent)',
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
          <span style={{ fontSize: 16 }}>{data.ai ? '🤖' : '🧭'}</span>
          <b style={{ fontSize: 13.5 }}>Your weekly coach</b>
          {!data.ai && <span style={{ marginLeft: 'auto', fontSize: 10, fontWeight: 700, color: 'var(--accent-text)', background: 'color-mix(in srgb, var(--accent) 12%, transparent)', borderRadius: 99, padding: '2px 8px' }}>PRACTICE</span>}
        </div>

        <p style={{ margin: '0 0 6px', fontSize: 12.5, color: 'var(--ink-2, #334155)', lineHeight: 1.5 }}>
          {data.narrative}
        </p>

        {data.week.trades > 0 && (
          <div style={{ fontSize: 11, color: 'var(--mute)', marginBottom: 6 }}>
            Last {data.week.days}d · {data.week.trades} trades · {data.week.winRatePct}% wins · net {data.week.netPnl >= 0 ? '+' : ''}{data.week.netPnl}
          </div>
        )}

        {data.strengths.map(i => line(i, true))}
        {data.focus.map(i => line(i, false))}

        {data.upsell && (
          <div style={{ marginTop: 10, padding: '9px 11px', background: 'color-mix(in srgb, var(--accent) 6%, transparent)', border: '1px dashed color-mix(in srgb, var(--accent) 35%, transparent)', borderRadius: 10, fontSize: 11.5, color: '#047857' }}>
            🔒 {data.upsell}
          </div>
        )}
      </div>
    </div>
  );
}
