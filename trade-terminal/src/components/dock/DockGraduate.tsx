// "Graduate to live" — your path to real-money trading. Reinforces the
// earn-live-by-your-record story: prove a steady green record and the live
// door opens. Motivational, honest, SEBI-aligned (live stays gated until the
// record is proven + the platform is enabled).

import { useEffect, useState } from 'react';
import { getLiveReadiness, type LiveReadiness } from '../../lib/itbApi';

function Bar({ pct, color }: { pct: number; color: string }) {
  return (
    <div style={{ height: 7, borderRadius: 99, background: 'var(--paper-2, #f1f5f9)', overflow: 'hidden' }}>
      <div style={{ width: `${Math.min(100, Math.max(0, pct))}%`, height: '100%', background: color, borderRadius: 99, transition: 'width 0.3s' }} />
    </div>
  );
}

function Key({ done, label }: { done: boolean; label: string }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, padding: '4px 0' }}>
      <span style={{ fontSize: 13 }}>{done ? '✅' : '⭕️'}</span>
      <span style={{ color: done ? 'var(--ink)' : 'var(--mute)' }}>{label}</span>
    </div>
  );
}

export default function DockGraduate() {
  const [d, setD] = useState<LiveReadiness | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    getLiveReadiness().then(r => { if (!cancelled) setD(r); }).catch(() => {}).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, []);

  if (loading) return <div style={{ padding: 14, color: 'var(--mute)', fontSize: 12 }}>Loading your path to live…</div>;
  if (!d) return null;

  const sessPct = d.needSessions ? (d.sessions / d.needSessions) * 100 : 0;
  const rate = d.greenRate ?? 0;
  const ratePct = d.needGreenRate ? (rate / d.needGreenRate) * 100 : 0;

  const msg = d.live
    ? "🎉 You've earned it — live trading is unlocked for your account."
    : d.recordProven
      ? 'Your record is proven! Live unlocks once the platform enables it (regulatory step).'
      : `Keep a steady green record — you're ${d.sessions}/${d.needSessions} sessions in at ${rate}% green.`;

  return (
    <div style={{ padding: '12px 12px 18px' }}>
      <div style={{ borderRadius: 14, padding: 16, background: 'linear-gradient(160deg, color-mix(in srgb, var(--info) 7%, transparent), color-mix(in srgb, var(--info) 2%, transparent))', border: '1px solid color-mix(in srgb, var(--info) 20%, transparent)' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
          <span style={{ fontSize: 16 }}>🎓</span>
          <b style={{ fontSize: 13.5 }}>Path to live money</b>
        </div>
        <p style={{ margin: '2px 0 12px', fontSize: 12, color: 'var(--ink-2, #475569)', lineHeight: 1.45 }}>{msg}</p>

        <div style={{ fontSize: 10.5, color: 'var(--mute)', display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
          <span>Sessions</span><span>{d.sessions}/{d.needSessions}</span>
        </div>
        <Bar pct={sessPct} color="#2563eb" />

        <div style={{ fontSize: 10.5, color: 'var(--mute)', display: 'flex', justifyContent: 'space-between', margin: '10px 0 4px' }}>
          <span>Green-day rate</span><span>{rate}% / {d.needGreenRate}%</span>
        </div>
        <Bar pct={ratePct} color={rate >= d.needGreenRate ? '#16a34a' : 'var(--warn)'} />

        <div style={{ marginTop: 12, borderTop: '1px solid var(--line, #e2e8f0)', paddingTop: 8 }}>
          <Key done={d.recordProven} label={`Proven record (≥${d.needGreenRate}% green over ≥${d.needSessions} sessions)`} />
          <Key done={d.productEnabled} label="Platform live-trading enabled (regulatory)" />
          <Key done={d.userOptedIn} label="You've opted in to live" />
        </div>

        <div style={{ fontSize: 10.5, color: 'var(--mute)', marginTop: 10, lineHeight: 1.4 }}>
          Real money is earned by your record — not by enthusiasm. Practice safely until every key turns.
        </div>
      </div>
    </div>
  );
}
