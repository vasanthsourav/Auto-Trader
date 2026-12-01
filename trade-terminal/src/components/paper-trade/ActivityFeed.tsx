/**
 * Activity — time-ordered order flow across ALL accounts, both books.
 *
 * The admin-console core (requested 2026-08-11): every ops incident on 10–11
 * Aug was diagnosed by grepping ANSI logs. This renders /api/admin/activity —
 * entries and exits as a stream, newest first, with the exit reason and P&L on
 * the row. Gate refusals still live only in the server log; they join this
 * feed once persisted (next backend step).
 *
 * Visual grammar from the approved mock (artifact a48fa1ed): a small square
 * keys the event kind — green entry, red exit-at-a-loss, green exit-at-a-profit,
 * violet manual — and every number is tabular mono.
 */
import { useEffect, useRef, useState } from 'react';
import { itb } from '../../lib/itbApi';

type Ev = {
  book: 'live' | 'paper'; account: string; symbol: string; qty: number;
  generator?: string | null; kind: 'entry' | 'exit' | 'refusal'; t: string;
  gate?: string | null;
  price?: number | null; pnl?: number | null; reason?: string | null;
  ordNum?: string | null; why?: string | null;
};

const mono: React.CSSProperties = {
  fontFamily: 'var(--font-mono)', fontVariantNumeric: 'tabular-nums',
};

function dotColor(e: Ev): string {
  if (e.kind === 'refusal') return 'var(--warn)';
  if (e.kind === 'entry') return 'var(--up)';
  if ((e.reason || '').startsWith('MANUAL')) return '#7C6FD9';
  return (e.pnl ?? 0) >= 0 ? 'var(--up)' : 'var(--down)';
}

export default function ActivityFeed() {
  const [events, setEvents] = useState<Ev[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const r = await itb.get<{ events: Ev[] }>('/api/admin/activity?limit=120');
        if (!alive.current) return;
        setEvents(r.events || []); setErr(null);
      } catch (e: unknown) {
        if (!alive.current) return;
        setErr((e as { message?: string })?.message || String(e));
      } finally {
        if (alive.current) timer = setTimeout(load, 5000);
      }
    };
    load();
    return () => { alive.current = false; clearTimeout(timer); };
  }, []);

  return (
    <div className="pt-section">
      <div className="pt-section-head">
        <h3>Activity · all accounts</h3>
        <span style={{ fontSize: 12, color: 'var(--mute)' }}>
          today · both books · refreshes 5s
        </span>
      </div>
      <div className="pt-section-body" style={{ padding: 0, maxHeight: 560, overflowY: 'auto' }}>
        {err && <div style={{ padding: 14, color: 'var(--down)', fontSize: 12 }}>{err}</div>}
        {!err && events === null && (
          <div style={{ padding: 14, color: 'var(--mute)', fontSize: 12 }}>Loading…</div>
        )}
        {!err && events !== null && events.length === 0 && (
          <div style={{ padding: 14, color: 'var(--mute)', fontSize: 12 }}>No order flow yet today.</div>
        )}
        {(events || []).map((e, i) => (
          <div key={i} style={{
            display: 'grid', gridTemplateColumns: '58px 14px 1fr auto',
            gap: 8, padding: '8px 14px', alignItems: 'baseline',
            borderBottom: '1px solid var(--line-2)', textAlign: 'left',
          }}>
            <span style={{ ...mono, fontSize: 10.5, color: 'var(--ink-3)' }}>
              {e.t.slice(11, 19)}
            </span>
            <span aria-hidden style={{
              width: 8, height: 8, borderRadius: 2, background: dotColor(e),
              display: 'inline-block', alignSelf: 'center',
            }} />
            <span style={{ fontSize: 12 }}>
              <b>{e.kind === 'refusal' ? 'REFUSED' : e.kind === 'entry' ? 'ENTRY' : (e.reason || 'EXIT')}</b>{' '}
              {e.symbol}{e.kind === 'refusal' ? '' : ` ×${e.qty}`}
              {e.kind === 'refusal' && e.gate && (
                <span style={{ marginLeft: 6, fontFamily: 'var(--font-mono)', fontSize: 9.5,
                               color: 'var(--warn)', background: 'color-mix(in oklab, var(--warn) 12%, transparent)',
                               borderRadius: 3, padding: '1px 5px' }}>gate={e.gate}</span>
              )}
              <span style={{ color: 'var(--mute)' }}>
                {' '}· {e.account} · {e.book}
                {e.generator ? ` · ${e.generator}` : ''}
                {e.kind === 'entry' && !e.ordNum && e.book === 'live' ? ' · manual/adopted' : ''}
              </span>
            </span>
            {e.why && (
              <span style={{ gridColumn: '3 / 4', fontSize: 10.5, color: 'var(--ink-3)', marginTop: 1 }}
                    title={e.why}>
                {e.why.length > 110 ? e.why.slice(0, 110) + '…' : e.why}
              </span>
            )}
            <span style={{ ...mono, fontSize: 12, gridRow: '1' , gridColumn: '4'}}>
              {e.kind === 'exit' && e.pnl != null ? (
                <span style={{ color: e.pnl >= 0 ? 'var(--up)' : 'var(--down)' }}>
                  {e.pnl >= 0 ? '+' : '−'}₹{Math.abs(e.pnl).toLocaleString('en-IN', { maximumFractionDigits: 0 })}
                </span>
              ) : e.price != null ? `@ ${e.price}` : ''}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
