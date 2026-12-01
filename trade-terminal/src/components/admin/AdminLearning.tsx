/**
 * Learning — what the desk learned and what changed because of it.
 *
 * Two halves (requested 2026-08-11 "so we can learn and try to increase our
 * win ratio"): the LEDGER (rules the learner extracted from losses, with hit
 * counts — each one is a strategy change that now vetoes or downsizes trades)
 * and the EDGE TRACK (win rate vs the break-even rate its own R:R demands,
 * per day — win rate alone is meaningless, the gap is the edge).
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { itb } from '../../lib/itbApi';
import ExitSandbox from './ExitSandbox';

type Lesson = {
  pattern: string; segment?: string | null; underlying?: string | null;
  side?: string | null; action: string; severity?: string | null; hits: number;
  active: number; lesson?: string | null; lastSeen?: string | null;
};
type EdgeRow = {
  day: string; scope: string; trades: number; win_pct: number; rr: number;
  breakeven_pct: number; edge_pts: number; net_pnl: number;
};

const MUT = 'var(--mute)';
const mono: React.CSSProperties = {
  fontFamily: 'var(--font-mono)', fontVariantNumeric: 'tabular-nums',
};

export default function AdminLearning({ token }: { token: string }) {
  const [lessons, setLessons] = useState<Lesson[]>([]);
  const [edge, setEdge] = useState<EdgeRow[]>([]);
  const [scope, setScope] = useState<'LIVE' | 'ALL' | 'MCX' | 'NFO'>('LIVE');
  const [err, setErr] = useState<string | null>(null);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    (async () => {
      try {
        const r = await itb.get<{ lessons: Lesson[]; edge: EdgeRow[] }>(
          `/api/admin/learning?adminToken=${encodeURIComponent(token)}`);
        if (alive.current) { setLessons(r.lessons || []); setEdge(r.edge || []); }
      } catch (e: unknown) {
        if (alive.current) setErr((e as { message?: string })?.message || String(e));
      }
    })();
    return () => { alive.current = false; };
  }, [token]);

  const track = useMemo(() => edge.filter(e => e.scope === scope), [edge, scope]);

  if (err) return <div style={{ padding: 16, color: 'var(--down)', fontSize: 13 }}>{err}</div>;

  return (
    <div style={{ display: 'grid', gap: 14, maxWidth: 980, margin: '0 auto', width: '100%', textAlign: 'left' }}>

      {/* ── edge track: win rate vs required rate, per day ── */}
      <div className="pt-section">
        <div className="pt-section-head">
          <h3>Edge track — win rate vs the rate the R:R demands</h3>
          <span style={{ display: 'inline-flex', gap: 4 }}>
            {(['LIVE', 'ALL', 'MCX', 'NFO'] as const).map(sc => (
              <button key={sc} onClick={() => setScope(sc)} style={{
                font: 'inherit', fontSize: 10.5, fontWeight: 650, cursor: 'pointer',
                padding: '3px 10px', borderRadius: 6,
                color: scope === sc ? 'var(--accent-ink)' : MUT,
                background: scope === sc ? 'var(--accent)' : 'var(--chip)',
                border: `1px solid ${scope === sc ? 'var(--accent)' : 'var(--line-2)'}`,
              }}>{sc === 'LIVE' ? 'LIVE · real' : sc}</button>
            ))}
          </span>
        </div>
        <div className="pt-section-body" style={{ padding: '10px 14px 14px' }}>
          {track.length === 0
            ? <div style={{ fontSize: 12, color: MUT }}>
                no rows for this scope yet — the 16:00 sweep writes one per day
                (LIVE scope collects from 11-Aug onward)
              </div>
            : (
            <div style={{ display: 'grid', gap: 4 }}>
              {track.map(r => {
                const pos = r.edge_pts >= 0;
                return (
                  <div key={r.day + r.scope} style={{
                    display: 'grid', gridTemplateColumns: '76px 1fr 210px 90px',
                    gap: 10, alignItems: 'center', fontSize: 11.5,
                  }} title={`${r.trades} trades · R:R ${r.rr} needs ${r.breakeven_pct}% · got ${r.win_pct}%`}>
                    <span style={{ ...mono, color: MUT }}>{r.day.slice(5)}</span>
                    <span style={{ position: 'relative', height: 10, background: 'var(--paper-3)', borderRadius: 5 }}>
                      {/* needed rate = notch; achieved = fill. The GAP is the edge. */}
                      <span style={{
                        position: 'absolute', left: 0, top: 0, bottom: 0, borderRadius: 5,
                        width: `${Math.min(100, r.win_pct)}%`,
                        background: pos ? 'var(--chart-up)' : 'var(--chart-down)', opacity: .8,
                      }} />
                      <span style={{
                        position: 'absolute', top: -2, bottom: -2, width: 2,
                        left: `${Math.min(100, r.breakeven_pct)}%`, background: 'var(--ink)',
                      }} />
                    </span>
                    <span style={{ ...mono, color: MUT }}>
                      {r.win_pct}% vs {r.breakeven_pct}% needed · n={r.trades}
                    </span>
                    <span style={{ ...mono, fontWeight: 650, color: pos ? 'var(--up)' : 'var(--down)', textAlign: 'right' }}>
                      {pos ? '+' : ''}{r.edge_pts} pts
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>

      <ExitSandbox token={token} />

      {/* ── the ledger: every learned rule, and what it does ── */}
      <div className="pt-section">
        <div className="pt-section-head">
          <h3>Lessons — rules the learner extracted from losses</h3>
          <span style={{ fontSize: 12, color: MUT }}>each active rule vetoes or downsizes matching trades</span>
        </div>
        <div className="pt-section-body" style={{ padding: 0 }}>
          {lessons.length === 0 && <div style={{ padding: 14, fontSize: 12, color: MUT }}>no lessons recorded yet</div>}
          {lessons.map((l, i) => (
            <div key={i} style={{
              display: 'grid', gridTemplateColumns: '1fr auto', gap: 10,
              padding: '10px 14px', borderBottom: '1px solid var(--line-2)',
              opacity: l.active ? 1 : .45,
            }}>
              <span>
                <b style={{ fontSize: 12.5, ...mono }}>{l.pattern}</b>
                <span style={{ fontSize: 11, color: MUT }}>
                  {' '}· {[l.segment, l.underlying, l.side].filter(Boolean).join(' · ') || 'all'}
                  {' '}· action: <b>{l.action}</b>{l.active ? '' : ' · retired'}
                </span>
                {l.lesson && (
                  <span style={{ display: 'block', fontSize: 11, color: 'var(--ink-3)', marginTop: 2 }}>
                    {l.lesson.length > 180 ? l.lesson.slice(0, 180) + '…' : l.lesson}
                  </span>
                )}
              </span>
              <span style={{ ...mono, fontSize: 11, color: MUT, whiteSpace: 'nowrap' }}>
                ×{l.hits}{l.lastSeen ? ` · ${l.lastSeen.slice(5)}` : ''}
              </span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
