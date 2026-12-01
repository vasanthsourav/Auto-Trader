import { useState, useEffect } from 'react';
import type { SamcoRecoCategory } from '../../lib/itbApi';
import { readAllocations, setStrategyAllocation } from './SamcoStrategiesModal';

// One opted-in Samco strategy card on the dashboard (+ its private Metric).
// Extracted verbatim from PaperTradeDashboard.tsx (2026-07-21 file split).

export function SamcoOptedCard({ c, onOpenSamco }: {
  c: SamcoRecoCategory;
  onOpenSamco: () => void;
}) {
  const win = c.win_rate_pct;
  const cagr = c.annualized_average_gains_pct;
  const winColor = win == null
    ? 'var(--mute)'
    : win >= 60 ? 'var(--up)' : win >= 45 ? 'var(--ink)' : 'var(--down)';

  // Live read of the per-category capital budget set at opt-in time
  // (stored in localStorage `samco:strategy-allocations`). Re-reads
  // whenever the global event fires so an edit propagates to every
  // card without prop drilling.
  const [allocation, setAllocation] = useState<number | undefined>(
    () => readAllocations()[c.id]
  );
  useEffect(() => {
    const h = () => setAllocation(readAllocations()[c.id]);
    window.addEventListener('samco:allocations-changed', h);
    return () => window.removeEventListener('samco:allocations-changed', h);
  }, [c.id]);

  const editAllocation = (e: React.MouseEvent) => {
    e.stopPropagation();  // don't trigger card click → open modal
    const raw = window.prompt(
      `Capital allocated to "${c.category_name}" (₹):\n\n` +
      `When a reco fires, lots = floor(this ÷ per-lot cost).`,
      allocation ? String(allocation) : '30000'
    );
    if (raw == null) return;
    const cleaned = String(raw).replace(/[,\s₹]/g, '');
    if (cleaned === '') {
      setStrategyAllocation(c.id, null);
      return;
    }
    const n = Number(cleaned);
    if (!Number.isFinite(n) || n < 1000) {
      window.alert('Enter ₹1,000 minimum, or leave empty to clear.');
      return;
    }
    setStrategyAllocation(c.id, n);
  };

  const fmtINR = (n: number) =>
    n >= 100000 ? `₹${(n / 100000).toFixed(2)}L`
    : n >= 1000 ? `₹${(n / 1000).toFixed(0)}k`
    : `₹${n}`;

  return (
    <div
      onClick={onOpenSamco}
      title="Open Samco strategies"
      style={{
        cursor: 'pointer',
        padding: '10px 12px',
        border: '1px solid var(--line)',
        borderLeft: '3px solid var(--accent, #e35b2d)',
        borderRadius: 10,
        background: 'var(--paper)',
        display: 'flex', flexDirection: 'column', gap: 8,
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
        <span style={{
          fontSize: 9, fontWeight: 700, letterSpacing: '0.06em',
          padding: '2px 6px', borderRadius: 4,
          background: 'var(--accent, #e35b2d)', color: 'var(--paper-2)',
          flexShrink: 0,
        }}>SAMCO</span>
        <span style={{
          fontSize: 12, fontWeight: 600, color: 'var(--ink)',
          overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
          flex: 1, minWidth: 0,
        }}>{c.category_name}</span>
      </div>
      <div style={{
        display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 6,
        fontFeatureSettings: '"tnum"',
      }}>
        <Metric label="Win rate" value={win != null ? `${win.toFixed(0)}%` : '—'} color={winColor} />
        <Metric label="CAGR" value={cagr != null ? `${cagr > 0 ? '+' : ''}${cagr.toFixed(1)}%` : '—'}
          color={cagr != null && cagr > 0 ? 'var(--up)' : cagr != null && cagr < 0 ? 'var(--down)' : 'var(--mute)'} />
        <Metric label="Recos" value={String(c.total_recos)} color="var(--ink)" />
      </div>
      {/* Budget row — single clickable pill showing the per-strategy
          capital allocation. Click to edit; passed as `amountInr` on
          every /entry call (see itbApi.ts enterSamcoReco). When no
          budget is set we still render the pill in a muted style so
          the affordance is discoverable even on legacy opt-ins from
          before this feature existed. */}
      <button
        onClick={editAllocation}
        title="Click to edit capital budget for this strategy"
        style={{
          alignSelf: 'flex-start',
          fontSize: 10, fontWeight: 600,
          padding: '3px 8px',
          border: `1px solid ${allocation ? 'var(--accent, #e35b2d)' : 'var(--line)'}`,
          borderRadius: 999,
          background: allocation ? 'color-mix(in srgb, var(--warn) 8%, transparent)' : 'transparent',
          color: allocation ? 'var(--accent, #e35b2d)' : 'var(--mute)',
          cursor: 'pointer',
          fontFeatureSettings: '"tnum"',
        }}
      >
        {allocation
          ? `Budget: ${fmtINR(allocation)} · click to edit`
          : 'Set budget (₹) →'}
      </button>
    </div>
  );
}

function Metric({ label, value, color }: { label: string; value: string; color: string }) {
  return (
    <div>
      <div style={{ fontSize: 9, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>{label}</div>
      <div style={{ fontSize: 13, fontWeight: 600, color, marginTop: 2 }}>{value}</div>
    </div>
  );
}
