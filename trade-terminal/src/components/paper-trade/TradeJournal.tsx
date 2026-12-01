// Trade journal — read-only narrative log of every closed paper trade. Hits
// /api/journal once per mount, sorted newest first by entry/exit time. The
// `thesis` and `narrative` fields are produced by the auto-trader's LLM
// post-mortem so they read like a trader's notes.

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import { fmtNum } from '../primitives/format';

interface JournalEntry {
  id: string; symbol: string; side: 'BUY' | 'SELL';
  qty: number; entry: number; exitPrice: number; pnl: number;
  exitReason: string; thesis: string; narrative: string;
  entryTime: string; exitTime: string; holdMin: number; pctMove: number;
}

export default function TradeJournal() {
  const [entries, setEntries] = useState<JournalEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    itb.get<{ entries: JournalEntry[] }>('/api/journal?limit=25')
      .then(r => { if (!cancelled) setEntries(r.entries ?? []); })
      .catch((e: Error) => { if (!cancelled) setError(e.message); });
    return () => { cancelled = true; };
  }, []);

  if (error) return <Row><span style={{ color: 'var(--down)' }}>{error}</span></Row>;
  if (!entries) return <Row><span style={{ color: 'var(--mute)' }}>Loading journal…</span></Row>;
  if (entries.length === 0) return <Row><span style={{ color: 'var(--mute)' }}>No journal entries yet.</span></Row>;

  return (
    <div>
      {entries.map(e => {
        const win = e.pnl > 0;
        const open = expanded === e.id;
        return (
          <div
            key={e.id}
            style={{
              padding: '10px 16px',
              borderBottom: '1px solid var(--line)',
              cursor: 'pointer',
            }}
            onClick={() => setExpanded(open ? null : e.id)}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
              <div style={{ flex: '0 0 80px', fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--mute)', fontFeatureSettings: '"tnum"' }}>
                {e.exitTime?.slice(5, 10)} {e.exitTime?.slice(11, 16)}
              </div>
              <div style={{ flex: '1 1 auto', minWidth: 0 }}>
                <div style={{ fontSize: 13, fontWeight: 500, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                  {e.symbol}
                </div>
                <div style={{ fontSize: 11, color: 'var(--mute)' }}>
                  <span style={{ color: e.side === 'BUY' ? 'var(--up)' : 'var(--down)', fontWeight: 500 }}>{e.side}</span>
                  {' '}× {e.qty} @ ₹{fmtNum(e.entry)} → ₹{fmtNum(e.exitPrice)}
                  {' · '}{e.exitReason}{' · '}{e.holdMin}m hold
                </div>
              </div>
              <div style={{
                fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"', fontSize: 13, fontWeight: 500,
                color: win ? 'var(--up)' : e.pnl < 0 ? 'var(--down)' : 'var(--mute)',
                textAlign: 'right', minWidth: 80,
              }}>
                {win ? '+' : e.pnl < 0 ? '' : '±'}₹{fmtNum(Math.abs(e.pnl), 0)}
              </div>
            </div>
            {open && (
              <div style={{ marginTop: 8, paddingLeft: 92, fontSize: 12, color: 'var(--ink-2)', lineHeight: 1.5 }}>
                {e.thesis && <div><strong style={{ color: 'var(--mute)', fontSize: 10, textTransform: 'uppercase', letterSpacing: '0.04em' }}>Thesis</strong><div>{e.thesis}</div></div>}
                {e.narrative && <div style={{ marginTop: 6 }}><strong style={{ color: 'var(--mute)', fontSize: 10, textTransform: 'uppercase', letterSpacing: '0.04em' }}>Outcome</strong><div>{e.narrative}</div></div>}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function Row({ children }: { children: React.ReactNode }) {
  return <div style={{ padding: 16, fontSize: 12 }}>{children}</div>;
}
