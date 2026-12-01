import { useState, useMemo } from 'react';
import Sparkline from '../primitives/Sparkline';
import { fmtNum, fmtPct } from '../primitives/format';
import { genSeries, type PTStrategy } from './data';
import { pauseStrategy, resumeStrategy, deleteStrategy } from './useStrategyDetail';
import { setStrategyBudget, setStrategyTotalBudget } from '../../lib/itbApi';

// One strategy card on the dashboard grid (allocation, pause/resume/delete,
// sparkline). Extracted verbatim from PaperTradeDashboard.tsx (2026-07-21 split).

export function PTStrategyCard({ s, onClick, onChanged }: { s: PTStrategy; onClick: () => void; onChanged?: () => void }) {
  const up = s.pnl >= 0;
  const spk = useMemo(() => genSeries(s.id.charCodeAt(1), 20, 100, 0.02), [s.id]);
  const [busy, setBusy] = useState(false);
  const isLive = s.status === 'live';

  // Numeric strategy_id is encoded as "s<n>" in PTStrategy.id; strip
  // the prefix when calling /api/allocation/{strategyId}. The budget
  // pill represents a PER-TRADE budget when mode is fixed_rupee —
  // each fire buys floor(budget / per-lot-cost) lots. percent /
  // equal_weight modes are portfolio-share semantics (different
  // mental model) and just display the resolved value.
  const strategyIdNum = Number(s.id.replace(/^s/, '')) || 0;
  const fmtINR = (n: number) =>
    n >= 100000 ? `₹${(n / 100000).toFixed(2)}L`
    : n >= 1000 ? `₹${(n / 1000).toFixed(0)}k`
    : `₹${n}`;
  const budgetLabel =
    s.allocationMode === 'fixed_rupee' && s.allocationValue
      ? `Per-trade: ${fmtINR(s.allocationValue)}`
      : s.allocationMode === 'percent' && s.allocationValue != null
      ? `${s.allocationValue}% of corpus`
      : s.allocationMode === 'percent_corpus' && s.allocationValue != null
      ? `${s.allocationValue}% of corpus`
      : s.allocationMode === 'equal_weight'
      ? 'equal-weight share'
      : null;

  async function editBudget(e: React.MouseEvent) {
    e.stopPropagation();
    if (busy) return;
    const currentLabel = budgetLabel || '—';
    const raw = window.prompt(
      `Per-trade budget for "${s.name}" (₹):\n\n` +
      `When a signal fires under this strategy, the auto-trader buys ` +
      `floor(budget ÷ per-lot cost) lots in ONE trade. Each fire is ` +
      `independently capped at this amount — the strategy can fire as ` +
      `many trades as signals match.\n\n` +
      `Example: ₹20,000 budget + NIFTY lot ~₹9,000 → 2 lots per fire.\n\n` +
      `Leave empty to revert to percent allocation. Current: ${currentLabel}`,
      s.allocationMode === 'fixed_rupee' && s.allocationValue ? String(s.allocationValue) : '20000'
    );
    if (raw == null) return;
    const cleaned = String(raw).replace(/[,\s₹]/g, '');
    setBusy(true);
    try {
      if (cleaned === '') {
        // Revert to percent / 100% — the legacy default.
        await setStrategyBudget(strategyIdNum, { mode: 'percent', value: 100,
                                                  reason: 'dashboard-clear' });
      } else {
        const n = Number(cleaned);
        if (!Number.isFinite(n) || n < 1000) {
          window.alert('Enter ₹1,000 minimum, or leave empty to clear.');
          setBusy(false);
          return;
        }
        await setStrategyBudget(strategyIdNum, { mode: 'fixed_rupee', value: n,
                                                  reason: 'dashboard-edit-per-trade' });
      }
      onChanged?.();
    } catch (err) {
      console.error('setBudget failed', err);
      window.alert(`Failed: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  async function editTotalBudget(e: React.MouseEvent) {
    e.stopPropagation();
    if (busy) return;
    const currentLabel = s.totalBudgetInr != null ? fmtINR(s.totalBudgetInr) : '—';
    const raw = window.prompt(
      `Total cap for "${s.name}" (₹):\n\n` +
      `Maximum total capital this strategy can have deployed across ALL ` +
      `open positions at once. New trades are refused when the running ` +
      `(qty × entry) sum would exceed this. An exit frees capacity.\n\n` +
      `Independent of the per-trade budget — set neither, either, or both.\n` +
      `Leave empty to clear the cap. Current: ${currentLabel}`,
      s.totalBudgetInr != null ? String(s.totalBudgetInr) : '100000'
    );
    if (raw == null) return;
    const cleaned = String(raw).replace(/[,\s₹]/g, '');
    setBusy(true);
    try {
      if (cleaned === '') {
        await setStrategyTotalBudget(strategyIdNum, { total_budget: null,
                                                       reason: 'dashboard-clear-cap' });
      } else {
        const n = Number(cleaned);
        if (!Number.isFinite(n) || n < 1000) {
          window.alert('Enter ₹1,000 minimum, or leave empty to clear.');
          setBusy(false);
          return;
        }
        await setStrategyTotalBudget(strategyIdNum, { total_budget: n,
                                                       reason: 'dashboard-edit-total-cap' });
      }
      onChanged?.();
    } catch (err) {
      console.error('setTotalBudget failed', err);
      window.alert(`Failed: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  async function toggleLive(e: React.MouseEvent) {
    e.stopPropagation();
    if (busy) return;
    setBusy(true);
    try {
      if (isLive) await pauseStrategy(s.id);
      else await resumeStrategy(s.id);
      onChanged?.();
    } catch (err) {
      console.error('toggle failed', err);
    } finally {
      setBusy(false);
    }
  }

  async function deleteCard(e: React.MouseEvent) {
    e.stopPropagation();
    if (busy) return;
    if (!confirm(`Delete strategy "${s.name}"?`)) return;
    setBusy(true);
    try {
      await deleteStrategy(s.id);
      onChanged?.();
    } catch (err) {
      console.error('delete failed', err);
      alert(`Failed to delete: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="pt-strat-card" onClick={onClick}>
      <div className="head" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <div className="name" style={{ flex: 1, minWidth: 0 }}>{s.name}</div>
        {/* On/off toggle styled as an iOS-style switch so the
            affordance reads as "click to flip" rather than a passive
            badge. Stop propagation so the card's onClick doesn't fire. */}
        <span
          onClick={toggleLive}
          role="switch"
          aria-checked={isLive}
          title={isLive
            ? 'Forward test is ON — click to pause.'
            : 'Forward test is OFF — click to enable.'}
          style={{
            cursor: busy ? 'wait' : 'pointer',
            opacity: busy ? 0.5 : 1,
            display: 'inline-flex', alignItems: 'center', gap: 6,
            userSelect: 'none',
          }}
        >
          <span style={{
            fontSize: 10, fontWeight: 600, textTransform: 'uppercase',
            letterSpacing: '0.04em',
            color: isLive ? 'var(--up)' : 'var(--mute)',
          }}>{busy ? '…' : isLive ? 'On' : 'Off'}</span>
          <span style={{
            position: 'relative',
            width: 30, height: 16, borderRadius: 99,
            background: isLive ? 'var(--up)' : 'var(--line)',
            transition: 'background 120ms ease',
            flexShrink: 0,
          }}>
            <span style={{
              position: 'absolute', top: 2,
              left: isLive ? 16 : 2,
              width: 12, height: 12, borderRadius: '50%',
              background: 'var(--paper)',
              transition: 'left 140ms ease',
              boxShadow: '0 1px 2px rgba(0,0,0,0.2)',
            }} />
          </span>
        </span>
        <button
          onClick={deleteCard}
          title="Delete strategy"
          aria-label="Delete strategy"
          style={{
            background: 'none', border: 'none', cursor: busy ? 'wait' : 'pointer',
            color: 'var(--mute)', fontSize: 14, padding: '0 2px',
            opacity: busy ? 0.5 : 0.7,
          }}
          onMouseEnter={e => { (e.currentTarget as HTMLButtonElement).style.color = 'var(--down)'; }}
          onMouseLeave={e => { (e.currentTarget as HTMLButtonElement).style.color = 'var(--mute)'; }}
        >×</button>
      </div>
      <div className="spark-row">
        <div style={{ flex: 1, height: 28, color: up ? 'var(--up)' : 'var(--down)' }}>
          <Sparkline data={spk} fill height={28} />
        </div>
        {/* No capital base ⇒ no percentage. The rupee P&L below is still
            exact; only the ratio is unknown. */}
        <div
          title={s.pnlPct === null
            ? 'Return % needs a capital base — this strategy has none set'
            : undefined}
          style={{ fontFamily: 'var(--font-mono)', fontSize: 14, fontWeight: 500, fontFeatureSettings: '"tnum"', color: s.pnlPct === null ? 'var(--mute)' : (up ? 'var(--up)' : 'var(--down)') }}>
          {s.pnlPct === null ? '—' : fmtPct(s.pnlPct)}
        </div>
      </div>
      <div className="metrics">
        <div className="metric">
          <div className="k">P&amp;L</div>
          <div className="v" style={{ color: up ? 'var(--up)' : 'var(--down)' }}>{up ? '+' : ''}₹{fmtNum(Math.abs(s.pnl), 0)}</div>
        </div>
        <div className="metric">
          <div className="k">Win rate</div>
          <div className="v">{s.winRate}%</div>
        </div>
        <div className="metric">
          <div className="k">Trades</div>
          <div className="v">{s.totalTrades}</div>
        </div>
      </div>
      {/* Two budget pills side-by-side:
            ▸ Per-trade (allocation_value in fixed_rupee mode) sizes
              EACH fire to floor(budget / per_lot_cost) lots
            ▸ Total cap (total_budget_inr) refuses new entries when
              the running deployed-₹ would exceed this ceiling
          Both are independent — set neither, either, or both.
          See entry.py § 3.5/3.6. */}
      <div style={{ display: 'flex', gap: 6, marginTop: 4, flexWrap: 'wrap' }}>
        <button
          onClick={editBudget}
          disabled={busy}
          title={s.allocationMode === 'fixed_rupee'
            ? `Per-trade budget — each fire sizes to floor(budget ÷ per-lot cost) lots. Click to edit.`
            : `Current mode: ${s.allocationMode || 'default'} (portfolio share). Click to switch to per-trade ₹ budget.`}
          style={{
            fontSize: 10, fontWeight: 600,
            padding: '3px 8px',
            border: `1px solid ${s.allocationMode === 'fixed_rupee' ? 'var(--accent, #e35b2d)' : 'var(--line)'}`,
            borderRadius: 999,
            background: s.allocationMode === 'fixed_rupee' ? 'color-mix(in srgb, var(--warn) 8%, transparent)' : 'transparent',
            color: s.allocationMode === 'fixed_rupee' ? 'var(--accent, #e35b2d)' : 'var(--mute)',
            cursor: busy ? 'wait' : 'pointer',
            fontFeatureSettings: '"tnum"',
          }}
        >
          {busy
            ? '…'
            : budgetLabel
              ? `${budgetLabel} · click to edit`
              : 'Set per-trade budget (₹) →'}
        </button>
        <button
          onClick={editTotalBudget}
          disabled={busy}
          title={s.totalBudgetInr != null
            ? `Total cap — strategy refuses new entries when running deployed-₹ would exceed this. Click to edit.`
            : `Total cap not set. Click to limit total ₹ this strategy can deploy across all open trades.`}
          style={{
            fontSize: 10, fontWeight: 600,
            padding: '3px 8px',
            border: `1px solid ${s.totalBudgetInr != null ? 'var(--up)' : 'var(--line)'}`,
            borderRadius: 999,
            background: s.totalBudgetInr != null ? 'rgba(26,162,96,0.08)' : 'transparent',
            color: s.totalBudgetInr != null ? 'var(--up)' : 'var(--mute)',
            cursor: busy ? 'wait' : 'pointer',
            fontFeatureSettings: '"tnum"',
          }}
        >
          {busy
            ? '…'
            : s.totalBudgetInr != null
              ? `Cap: ${fmtINR(s.totalBudgetInr)} · click to edit`
              : 'Set total cap (₹) →'}
        </button>
      </div>
      {s.forwardTest.active && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginTop: 2, fontSize: 11, color: 'var(--up)' }}>
          <span style={{ width: 5, height: 5, borderRadius: '50%', background: 'var(--up)' }} />
          Forward test active — {s.forwardTest.executed}/{s.forwardTest.signals} signals
        </div>
      )}
    </div>
  );
}
