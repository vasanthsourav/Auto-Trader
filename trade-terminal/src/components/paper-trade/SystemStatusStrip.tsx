// SystemStatusStrip — a visible, at-a-glance health row for the LIVE view.
// Surfaces the things that used to fail SILENTLY (2026-07-27): whether the
// session can actually place orders (order scope), whether Samco's API is
// throttled (circuit breaker), available funds, and the exact blocker reason.
// Backed by /api/live-sleeve/status (already computes "why an order can/can't
// fire"); no new backend needed.
import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';

interface Check { key: string; label: string; ok: boolean; detail?: string; fix?: string }
interface LiveStatus {
  ready?: boolean;
  reason?: string;
  circuit?: { open?: boolean; cooldownRemaining?: number };
  sessionHealth?: { valid?: boolean | null; reason?: string };
  realFundsInr?: number | null;
  settings?: { enabled?: boolean };
  checks?: Check[];
}

function Chip({ dot, label, title }: { dot: string; label: string; title?: string }) {
  return (
    <span title={title} style={{
      display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, fontWeight: 600,
      padding: '3px 10px', borderRadius: 'var(--radius-full)', background: 'var(--chip)',
      border: '1px solid var(--line)', whiteSpace: 'nowrap', cursor: title ? 'help' : 'default',
    }}>
      <span style={{ width: 7, height: 7, borderRadius: '50%', background: dot, flexShrink: 0 }} />
      {label}
    </span>
  );
}

export default function SystemStatusStrip() {
  const [s, setS] = useState<LiveStatus | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () => itb.get<LiveStatus>('/api/live-sleeve/status')
      .then(d => { if (alive) setS(d); }).catch(() => {});
    load();
    const id = setInterval(load, 15_000);
    return () => { alive = false; clearInterval(id); };
  }, []);

  if (!s) return null;

  const sessionCheck = (s.checks || []).find(c => c.key === 'session');
  // Session capability — the silent failure this whole strip exists to expose.
  let sess: { dot: string; label: string; detail?: string };
  if (sessionCheck && !sessionCheck.ok) {
    sess = { dot: 'var(--down)', label: 'Session down', detail: sessionCheck.detail || sessionCheck.fix };
  } else if (s.ready) {
    sess = { dot: 'var(--up)', label: 'Live-ready' };
  } else if (!s.settings?.enabled) {
    sess = { dot: 'var(--warn)', label: 'Sleeve off', detail: s.reason };
  } else {
    sess = { dot: 'var(--warn)', label: 'Not order-ready', detail: s.reason };
  }

  const co = s.circuit?.open;
  const broker = co
    ? { dot: 'var(--warn)', label: `Broker throttled ${Math.round(s.circuit?.cooldownRemaining || 0)}s`,
        title: 'Samco API is rate-limiting — orders paused until it clears' }
    : { dot: 'var(--up)', label: 'Broker OK', title: undefined as string | undefined };

  const funds = s.realFundsInr;

  return (
    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 14 }}>
      <Chip dot={sess.dot} label={sess.label} title={sess.detail} />
      <Chip dot={broker.dot} label={broker.label} title={broker.title} />
      {funds != null && (
        <Chip dot="var(--ink-3)" label={`Funds ₹${Math.round(funds).toLocaleString('en-IN')}`} />
      )}
      {!s.ready && (sess.detail || s.reason) && (
        <span style={{ fontSize: 11, color: 'var(--ink-2)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', maxWidth: 420 }}>
          · {sess.detail || s.reason}
        </span>
      )}
    </div>
  );
}
