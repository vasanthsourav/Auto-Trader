// Why it traded, why it didn't. Every candidate the engine considered today:
// the rule that refused it and that rule's reason, what the taken trades did
// (with the news behind them), and what each refused one WOULD have done.
// The rule summary judges each rule against the trades that were taken,
// scored the same way, so a strong or weak day doesn't flatter any rule.

import { useEffect, useMemo, useState } from 'react';
import { itb } from '../../lib/itbApi';

type Outcome = { kind: 'actual' | 'open' | 'would-have' | 'pending'; pnl?: number | null;
  pnlPct?: number | null; win?: boolean | null; exitReason?: string | null; generator?: string | null };
interface Item {
  time: string; underlying: string; contract: string; side: string; conviction: number | null;
  regime?: string | null; decision: 'taken' | 'refused'; rule: string | null; reason?: string | null;
  outcome: Outcome; news?: string[]; newsSources?: number | null;
}
interface Rule { rule: string; refused: number; resolved: number; wouldHaveWonPct: number | null;
  wouldHaveAvgPct: number | null; verdict: string }
interface Resp { success: boolean; day: string; items: Item[]; rules: Rule[];
  counts: { candidates: number; taken: number; refused: number };
  takenBaseline: { resolved: number; wouldHaveAvgPct: number | null }; note: string }

const RULE_NAMES: Record<string, string> = {
  ce_on_flat_index: 'CE on a flat index', stale_move_played_out: 'Move already played out',
  stale: 'Stale signal', below_threshold: 'Conviction below floor', conviction_window: 'Conviction outside band',
  max_per_underlying: 'One trade per underlying', llm_judge: 'AI judge said skip',
  entry_window: 'Outside entry hours', index_entry_window: 'Outside index hours',
  premium_floor: 'Premium too cheap', midday_window: 'Midday pause', regime_trending: 'Trending market',
  news_not_specific: 'News not about this stock', underlying_already_open: 'Already holding this underlying',
  'not chosen': 'Not the top pick',
};
const ruleName = (r: string | null) => (r ? RULE_NAMES[r] || r.replace(/_/g, ' ') : '');
const pct = (v?: number | null) => (v == null ? '—' : `${v >= 0 ? '+' : ''}${v.toFixed(1)}%`);
const tone = (v?: number | null) => (v == null ? 'var(--mute)' : v >= 0 ? 'var(--up)' : 'var(--down)');
const todayIST = () => new Date(Date.now() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);

function VerdictChip({ v }: { v: string }) {
  const good = v.startsWith('blocked weaker');
  const bad = v.startsWith('blocked better');
  const c = good ? 'var(--up)' : bad ? 'var(--down)' : 'var(--mute)';
  return <span style={{ fontSize: 10.5, fontWeight: 600, color: c, border: `1px solid color-mix(in srgb, ${c} 35%, transparent)`,
    background: `color-mix(in srgb, ${c} 10%, transparent)`, borderRadius: 99, padding: '2px 8px', whiteSpace: 'nowrap' }}>{v}</span>;
}

function OutcomeText({ o }: { o: Outcome }) {
  if (o.kind === 'pending') return <span style={{ color: 'var(--mute)' }}>still resolving</span>;
  const label = o.kind === 'actual' ? 'Result' : o.kind === 'open' ? 'Open' : 'Would have';
  return (
    <span>
      <span style={{ color: 'var(--mute)' }}>{label} </span>
      <b style={{ color: tone(o.pnlPct) }}>{pct(o.pnlPct)}</b>
      {o.exitReason && <span style={{ color: 'var(--mute)' }}> · {o.exitReason.replace(/_/g, ' ').toLowerCase()}</span>}
    </span>
  );
}

export default function DockDecisions() {
  const [day, setDay] = useState(todayIST());
  const [data, setData] = useState<Resp | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [show, setShow] = useState<'all' | 'taken' | 'refused'>('all');

  useEffect(() => {
    let cancelled = false;
    setLoading(true); setError('');
    itb.get<Resp>(`/api/decisions?day=${day}`)
      .then(d => { if (!cancelled) setData(d); })
      .catch(e => !cancelled && setError(e?.message || 'Could not load decisions'))
      .finally(() => !cancelled && setLoading(false));
    return () => { cancelled = true; };
  }, [day]);

  const items = useMemo(() => (data?.items || []).filter(i => show === 'all' || i.decision === show).slice().reverse(), [data, show]);

  return (
    <div style={{ padding: '12px 12px 20px', display: 'flex', flexDirection: 'column', gap: 12, fontSize: 12.5 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <label htmlFor="why-day" style={{ color: 'var(--mute)' }}>Day</label>
        <input id="why-day" type="date" value={day} max={todayIST()} onChange={e => setDay(e.target.value)}
               style={{ font: 'inherit', padding: '3px 6px', border: '1px solid var(--line)', borderRadius: 6, background: 'transparent', color: 'var(--ink)' }} />
        {data && <span style={{ color: 'var(--mute)' }}>{data.counts.candidates} considered · {data.counts.taken} taken · {data.counts.refused} refused</span>}
      </div>

      {loading && <div style={{ color: 'var(--mute)' }}>Loading decisions…</div>}
      {error && <div style={{ color: 'var(--down)' }}>{error}</div>}
      {!loading && !error && data && !data.items.length && (
        <div style={{ color: 'var(--mute)', lineHeight: 1.5 }}>No candidates on {day}. Decisions appear here as the engine considers trades during market hours.</div>
      )}

      {!loading && data && data.rules.length > 0 && (
        <div style={{ border: '1px solid var(--line)', borderRadius: 10, overflow: 'hidden' }}>
          <div style={{ padding: '8px 12px', fontWeight: 700, borderBottom: '1px solid var(--line)' }}>
            Did each rule earn its place?
            <div style={{ fontWeight: 400, fontSize: 11.5, color: 'var(--mute)', marginTop: 2 }}>
              Taken trades would have made {pct(data.takenBaseline.wouldHaveAvgPct)} on average under the same scoring.
            </div>
          </div>
          {data.rules.map(r => (
            <div key={r.rule} style={{ display: 'grid', gridTemplateColumns: 'minmax(0,1fr) auto', gap: 8, padding: '7px 12px', borderBottom: '1px solid var(--line)', alignItems: 'center' }}>
              <div style={{ minWidth: 0 }}>
                <div style={{ fontWeight: 600 }}>{ruleName(r.rule)}</div>
                <div style={{ color: 'var(--mute)', fontSize: 11.5 }}>{r.refused} refused · would have {pct(r.wouldHaveAvgPct)} avg{r.wouldHaveWonPct != null ? ` · ${r.wouldHaveWonPct}% won` : ''}</div>
              </div>
              <VerdictChip v={r.verdict} />
            </div>
          ))}
        </div>
      )}

      {!loading && data && data.items.length > 0 && (
        <>
          <div style={{ display: 'flex', gap: 4 }}>
            {(['all', 'taken', 'refused'] as const).map(k => (
              <button key={k} onClick={() => setShow(k)} style={{ padding: '4px 10px', borderRadius: 99, fontSize: 11.5, fontWeight: 600,
                border: '1px solid var(--line)', background: show === k ? 'var(--ink)' : 'transparent', color: show === k ? 'var(--paper)' : 'var(--ink)' }}>
                {k === 'all' ? 'All' : k === 'taken' ? 'Taken' : 'Refused'}
              </button>
            ))}
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {items.map((i, n) => (
              <div key={i.contract + n} style={{ border: '1px solid var(--line)', borderRadius: 10, padding: '8px 10px', display: 'flex', flexDirection: 'column', gap: 4 }}>
                <div style={{ display: 'flex', gap: 8, alignItems: 'baseline', flexWrap: 'wrap' }}>
                  <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--mute)' }}>{i.time}</span>
                  <b>{i.underlying}</b>
                  <span style={{ color: 'var(--mute)' }}>{i.side}{i.conviction != null ? ` · conviction ${Math.round(i.conviction)}` : ''}</span>
                  <span style={{ marginLeft: 'auto', fontSize: 11, fontWeight: 700, color: i.decision === 'taken' ? 'var(--accent)' : 'var(--mute)' }}>
                    {i.decision === 'taken' ? 'TAKEN' : `REFUSED · ${ruleName(i.rule)}`}
                  </span>
                </div>
                {i.reason && i.decision === 'refused' && <div style={{ color: 'var(--ink-3, var(--mute))', fontSize: 11.5, overflowWrap: 'anywhere' }}>{i.reason}</div>}
                {i.news && i.news.length > 0 && (
                  <div style={{ fontSize: 11.5, color: 'var(--ink-3, var(--mute))' }}>News: {i.news.join(' · ')}</div>
                )}
                <div><OutcomeText o={i.outcome} /></div>
              </div>
            ))}
          </div>
          <div style={{ fontSize: 11, color: 'var(--mute)', lineHeight: 1.45 }}>{data.note}</div>
        </>
      )}
    </div>
  );
}
