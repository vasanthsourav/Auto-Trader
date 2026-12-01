// Edge Scorecard — which strategies have actually EARNED capital. Ranks every
// strategy by proven-status (shadow counterfactuals clearing the promote bar)
// then win rate, and shows the live-vs-shadow reality side by side so a
// strategy that looks good in shadow but bleeds live is impossible to miss.

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import { fmtNum } from '../primitives/format';

interface Row {
  id: number; name: string; status: string;
  trades: number; winRate: number; expectancy: number; totalPnl: number;
  maxDrawdownPct: number; sharpe: number | null;
  shadowSamples: number; shadowWinRate: number;
  proven: boolean; promotable: boolean; progressPct: number;
}
interface Scorecard {
  strategies: Row[]; bar: { minSamples: number; minWinRate: number };
  provenCount: number; total: number;
}

const signed = (v: number) => `${v >= 0 ? '+' : '−'}₹${fmtNum(Math.abs(v))}`;
const StatusBadge = ({ s }: { s: string }) => {
  const map: Record<string, [string, string]> = {
    active: ['var(--accent)', 'color-mix(in srgb, var(--accent) 12%, transparent)'],
    shadow: ['var(--info)', 'color-mix(in srgb, var(--info) 12%, transparent)'],
    paused: ['var(--warn)', 'color-mix(in srgb, var(--warn) 12%, transparent)'],
  };
  const [c, bg] = map[s] || ['var(--mute)', 'color-mix(in srgb, var(--mute) 12%, transparent)'];
  return <span style={{ fontSize: 10, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: c, background: bg, border: `1px solid ${`color-mix(in srgb, ${c} 28%, transparent)`}`, borderRadius: 99, padding: '2px 8px' }}>{s}</span>;
};

export default function DockScorecard() {
  const [data, setData] = useState<Scorecard | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    let cancelled = false;
    itb.get<Scorecard & { success: boolean }>('/api/strategies/scorecard')
      .then(d => { if (!cancelled) setData(d); })
      .catch(e => !cancelled && setError(e?.message || 'Failed to load scorecard'))
      .finally(() => !cancelled && setLoading(false));
    return () => { cancelled = true; };
  }, []);

  if (loading) return <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>Loading scorecard…</div>;
  if (error) return <div style={{ padding: 20, color: 'var(--down)', fontSize: 12 }}>{error}</div>;
  if (!data || !data.strategies.length) return <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12, lineHeight: 1.5 }}>No strategies yet. Once your strategies run in shadow mode, their edge scorecard (proven win rate, expectancy, live-vs-shadow) appears here.</div>;

  return (
    <div style={{ padding: '12px 12px 20px', display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ padding: '12px 14px', border: '1px solid var(--line)', borderRadius: 12, background: 'var(--card, #fff)' }}>
        <div style={{ fontSize: 22, fontWeight: 800, color: 'var(--ink)' }}>
          {data.provenCount}<span style={{ fontSize: 14, color: 'var(--mute)', fontWeight: 600 }}> / {data.total} proven</span>
        </div>
        <div style={{ fontSize: 11.5, color: 'var(--ink-3, #64748b)', marginTop: 2 }}>
          A strategy is proven only after ≥{data.bar.minWinRate}% wins over ≥{data.bar.minSamples} shadow trades — the bar to trade your main practice corpus.
        </div>
      </div>

      {data.strategies.map(r => {
        const bleeding = r.proven && r.expectancy < 0;   // proven in shadow but losing live
        return (
          <div key={r.id} style={{ padding: '12px 14px', border: `1px solid ${r.proven ? 'color-mix(in srgb, var(--accent) 35%, transparent)' : 'var(--line)'}`, borderRadius: 12, background: 'var(--card, #fff)' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
              <span style={{ fontSize: 13.5, fontWeight: 700, color: 'var(--ink)', flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{r.name}</span>
              <StatusBadge s={r.status} />
              {r.proven
                ? <span title="Cleared the promote bar" style={{ fontSize: 15 }}>✅</span>
                : <span style={{ fontSize: 10, color: 'var(--mute)' }}>{r.progressPct}%</span>}
            </div>

            {/* live vs shadow */}
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
              <div style={{ padding: '7px 9px', borderRadius: 8, background: 'var(--paper-2, #f1f5f9)' }}>
                <div style={{ fontSize: 9.5, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--mute)' }}>Live</div>
                <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--ink)' }}>{r.winRate}% <span style={{ fontSize: 10.5, color: 'var(--mute)', fontWeight: 500 }}>· {r.trades}t</span></div>
                <div style={{ fontSize: 10.5, color: r.expectancy >= 0 ? 'var(--up, #16a34a)' : 'var(--down, #dc2626)' }}>{signed(r.expectancy)}/trade · dd {r.maxDrawdownPct}%</div>
              </div>
              <div style={{ padding: '7px 9px', borderRadius: 8, background: 'var(--paper-2, #f1f5f9)' }}>
                <div style={{ fontSize: 9.5, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--mute)' }}>Shadow</div>
                <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--ink)' }}>{r.shadowWinRate}% <span style={{ fontSize: 10.5, color: 'var(--mute)', fontWeight: 500 }}>· {r.shadowSamples}/{data.bar.minSamples}</span></div>
                {/* progress toward the sample bar */}
                <div style={{ height: 4, borderRadius: 3, background: 'var(--line)', marginTop: 4, overflow: 'hidden' }}>
                  <div style={{ width: `${r.progressPct}%`, height: '100%', background: r.shadowWinRate >= data.bar.minWinRate ? 'var(--up, #16a34a)' : 'var(--mute)' }} />
                </div>
              </div>
            </div>

            {bleeding && (
              <div style={{ marginTop: 8, fontSize: 10.5, color: 'var(--warn)', background: 'color-mix(in srgb, var(--warn) 10%, transparent)', border: '1px solid color-mix(in srgb, var(--warn) 25%, transparent)', borderRadius: 8, padding: '6px 9px', lineHeight: 1.45 }}>
                ⚠︎ Proven in shadow but <b>losing live</b> — shadow counterfactuals overstate this edge. Review before scaling.
              </div>
            )}
            {r.promotable && !bleeding && (
              <div style={{ marginTop: 8, fontSize: 10.5, color: 'var(--accent-text)', background: 'color-mix(in srgb, var(--accent) 10%, transparent)', border: '1px solid color-mix(in srgb, var(--accent) 25%, transparent)', borderRadius: 8, padding: '6px 9px' }}>
                ✓ Ready to promote — cleared the proven bar.
              </div>
            )}
          </div>
        );
      })}

      <div style={{ fontSize: 10.5, color: 'var(--mute)', lineHeight: 1.5, borderTop: '1px solid var(--line)', paddingTop: 10 }}>
        Live = real closed paper trades attributed to the strategy. Shadow = counterfactual "would-have-won" outcomes used to prove edge before capital. When they disagree, trust live.
      </div>
    </div>
  );
}
