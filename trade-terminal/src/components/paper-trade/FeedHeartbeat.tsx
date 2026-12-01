// Feed heartbeat — proof the system is alive (2026-07-31).
//
// The dashboard shows numbers; it never showed whether those numbers were still
// arriving. That gap is not cosmetic: on 2026-07-30 the arya feed FROZE — socket
// up, values stuck — and a live position was priced 13% wrong for hours with the
// UI looking completely normal. A static number cannot tell you it is stale.
//
// So this encodes liveness in MOTION, not text: the bar refills on every tick
// the backend reports. Movement means data is flowing; a stalled bar is visible
// from across the room in a way "lastUpdate: 14s" never is.
//
// Three states, and they are about TRUST, so they are conservative:
//   live    — ticks arriving inside the expected window
//   lagging — quiet longer than expected, but the stream is still connected
//   stalled — no ticks, or the subscription is down; prices may be stale

export interface StreamStats {
  enabled: boolean; running: boolean;
  tokens: number; cached: number;
  connects: number; updates: number; errors: number;
  lastUpdateAgeS: number | null; staleAfterS: number;
  updatesPerSec?: number | null; connectedForS?: number | null;
}

export default function FeedHeartbeat({ stream, pollMs = 1000 }: {
  stream?: StreamStats | null;
  pollMs?: number;
}) {
  if (!stream || !stream.enabled) return null;

  const age = stream.lastUpdateAgeS;
  const stale = stream.staleAfterS || 5;
  const state: 'live' | 'lagging' | 'stalled' =
    !stream.running || age == null ? 'stalled'
      : age > stale ? 'stalled'
      : age > stale / 2 ? 'lagging'
      : 'live';

  const tone =
    state === 'live' ? 'var(--chart-up)'
      : state === 'lagging' ? 'var(--warn)'
      : 'var(--down)';

  const label =
    state === 'live' ? 'live feed'
      : state === 'lagging' ? 'feed quiet'
      : 'feed stalled';

  return (
    <div
      title={
        `${stream.updates.toLocaleString('en-IN')} ticks since connect · ` +
        `${stream.tokens} contracts · ${stream.errors} errors · ` +
        `last tick ${age == null ? 'never' : age + 's'} ago` +
        (stream.connectedForS ? ` · up ${stream.connectedForS}s` : '')
      }
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 8,
        padding: '3px 10px', borderRadius: 'var(--radius-full)',
        border: `1px solid ${state === 'live' ? 'var(--line)' : tone}`,
        background: 'var(--card)', whiteSpace: 'nowrap',
      }}
    >
      <span aria-hidden style={{
        width: 6, height: 6, borderRadius: '50%', background: tone,
        animation: state === 'live' ? `hb ${pollMs}ms ease-out infinite` : undefined,
        flexShrink: 0,
      }} />
      <span style={{
        fontSize: 10, fontWeight: 700, letterSpacing: '.05em',
        textTransform: 'uppercase', color: state === 'live' ? 'var(--mute)' : tone,
        fontFamily: 'var(--font-mono)',
      }}>{label}</span>

      {/* the bar IS the signal — it refills once per poll while data flows */}
      <span style={{
        position: 'relative', width: 46, height: 3, borderRadius: 99,
        background: 'var(--paper-3)', overflow: 'hidden', flexShrink: 0,
      }}>
        <span style={{
          position: 'absolute', inset: 0, transformOrigin: 'left center',
          background: tone, borderRadius: 99,
          animation: state === 'stalled' ? undefined : `sweep ${pollMs}ms linear infinite`,
          transform: state === 'stalled' ? 'scaleX(1)' : undefined,
          opacity: state === 'stalled' ? 0.5 : 1,
        }} />
      </span>

      {/* RATE, not a cumulative counter: "2.4/s" answers "is data still
          arriving?", which is the only question this badge exists to answer. */}
      <span style={{
        fontSize: 10, color: 'var(--mute)', fontFamily: 'var(--font-mono)',
        fontVariantNumeric: 'tabular-nums',
      }}>
        {stream.updatesPerSec != null ? `${stream.updatesPerSec}/s` : '—'}
      </span>

      <style>{`
        @keyframes sweep { from { transform: scaleX(0) } to { transform: scaleX(1) } }
        @keyframes hb    { 0%,70% { opacity: 1 } 85% { opacity: .35 } 100% { opacity: 1 } }
        @media (prefers-reduced-motion: reduce) {
          @keyframes sweep { from { transform: scaleX(1) } to { transform: scaleX(1) } }
          @keyframes hb    { from { opacity: 1 } to { opacity: 1 } }
        }
      `}</style>
    </div>
  );
}
