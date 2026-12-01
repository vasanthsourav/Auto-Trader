// CockpitHero — the "one glance" header of the desk (idea #1, 2026-07-24).
// Today's P&L is the hero number; Open P&L / Portfolio / Funds sit beside it,
// with the goal bar pinned underneath.
//
// 2026-07-24: stripped to a ZERO-hook, zero-subcomponent render after three
// richer versions all collapsed to a blank band in-browser (Fast-Refresh
// ghost + the earlier .pt-cockpit CSS). This plain version is the safe
// baseline; the sparkline / count-up animation get layered back once this is
// confirmed visible. See memory/ui-redesign.
import { fmtCcy } from '../primitives/format';
import PanelErrorBoundary from '../primitives/PanelErrorBoundary';
import IntradaySparkline from './IntradaySparkline';

interface Portfolio {
  pnl: number;
  todayPnl: number;
  totalValue: number;
  fundsAvailable: number;
  realisedPnl: number;
  unrealisedPnl: number;
  // Trust metadata for `pnl` (2026-08-03). Live only — the paper book has no
  // estimated days, so this is undefined there and the chip does not render.
  pnlCoverage?: {
    missingDays?: string[]; estimatedDays?: string[]; complete?: boolean;
  };
}
interface Goal {
  progressPct?: number;
  remaining?: number;
}

const pnlColor = (n: number) => (n > 0 ? 'var(--up)' : n < 0 ? 'var(--down)' : 'var(--ink)');

/** Says out loud when Total P&L is not fully broker-verified (2026-08-03).
 *
 *  Total is built as Sum(prior days in live_day_truth) + today. A traded day with
 *  no row contributes Rs 0 SILENTLY, and days recorded from our own book are
 *  gross estimates rather than broker truth. Without this the figure reads as
 *  authoritative when 16 of 19 days are estimates — the same silent-wrongness
 *  that produced the original mismatch. Renders nothing when fully verified. */
function CoverageChip({ cov }: {
  cov?: { missingDays?: string[]; estimatedDays?: string[]; complete?: boolean };
}) {
  if (!cov) return null;
  const missing = cov.missingDays?.length ?? 0;
  const est = cov.estimatedDays?.length ?? 0;
  if (missing === 0 && est === 0) return null;          // fully verified — stay quiet
  const bad = missing > 0;                              // missing is worse than estimated
  const label = bad
    ? `${missing} day${missing === 1 ? '' : 's'} missing`
    : `${est} day${est === 1 ? '' : 's'} estimated`;
  const detail = bad
    ? `Total is UNDER-reported: ${missing} traded day(s) have no recorded P&L and count as Rs 0.\n\n${(cov.missingDays ?? []).join(', ')}`
    : `${est} day(s) come from our own book (gross, excludes brokerage/STT/GST) rather than the broker's figure, so Total is approximate.\n\n${(cov.estimatedDays ?? []).join(', ')}`;
  return (
    <span title={detail}
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 5,
        padding: '2px 8px', borderRadius: 999, cursor: 'help',
        fontSize: 11, fontWeight: 600,
        color: bad ? 'var(--down)' : 'var(--ink-2, var(--mute))',
        background: bad
          ? 'color-mix(in oklab, var(--down) 12%, transparent)'
          : 'color-mix(in oklab, var(--mute) 16%, transparent)',
        border: `1px solid ${bad
          ? 'color-mix(in oklab, var(--down) 32%, transparent)'
          : 'color-mix(in oklab, var(--mute) 28%, transparent)'}`,
      }}>
      {bad ? '\u26a0' : '\u2248'} {label}
    </span>
  );
}

export default function CockpitHero({
  p, goal, book, liveMode,
}: { p: Portfolio; goal: Goal; book: string; liveMode: boolean }) {
  const progress = Math.max(0, Math.min(100, goal.progressPct ?? 0));

  return (
    <div style={{
      marginBottom: 16, padding: '18px 22px', borderRadius: 16,
      border: '1px solid var(--line)', background: 'var(--card)',
      boxShadow: '0 20px 48px -30px color-mix(in srgb, var(--ink) 35%, transparent)',
    }}>
      {/* stat row */}
      <div style={{ display: 'flex', alignItems: 'flex-end', gap: 30, flexWrap: 'wrap' }}>
        <div style={{ minWidth: 180 }}>
          <div style={{ fontSize: 11, color: 'var(--mute)', marginBottom: 3 }}>Today's P&amp;L</div>
          <div style={{ fontSize: 40, fontWeight: 800, lineHeight: 1.05, color: pnlColor(p.todayPnl), fontVariantNumeric: 'tabular-nums', letterSpacing: '-0.02em' }}>
            {p.todayPnl > 0 ? '+' : ''}{fmtCcy(p.todayPnl)}
          </div>
        </div>
        <div style={{ minWidth: 96 }}>
          <div style={{ fontSize: 11, color: 'var(--mute)', marginBottom: 3 }}>Open P&amp;L</div>
          <div style={{ fontSize: 18, fontWeight: 600, color: pnlColor(p.pnl), fontVariantNumeric: 'tabular-nums' }}>
            {p.pnl > 0 ? '+' : ''}{fmtCcy(p.pnl)}
          </div>
        </div>
        <div style={{ minWidth: 96 }}>
          <div style={{ fontSize: 11, color: 'var(--mute)', marginBottom: 3 }}>Portfolio</div>
          <div style={{ fontSize: 18, fontWeight: 600, color: 'var(--ink)', fontVariantNumeric: 'tabular-nums' }}>{fmtCcy(p.totalValue)}</div>
        </div>
        <div style={{ minWidth: 96 }}>
          <div style={{ fontSize: 11, color: 'var(--mute)', marginBottom: 3 }}>Funds</div>
          <div style={{ fontSize: 18, fontWeight: 600, color: 'var(--ink)', fontVariantNumeric: 'tabular-nums' }}>{fmtCcy(p.fundsAvailable)}</div>
        </div>
        <span style={{ marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 11, fontWeight: 800, letterSpacing: '0.05em', color: liveMode ? 'var(--down)' : 'var(--accent)' }}>
          <span className="live-dot" style={liveMode ? { background: 'var(--down)' } : undefined} />
          {liveMode ? 'LIVE · REAL MONEY' : 'PAPER'}
        </span>
      </div>

      {/* realised / unrealised split */}
      <div style={{ fontSize: 12, color: 'var(--mute)', marginTop: 8, display: 'flex', gap: 16, flexWrap: 'wrap' }}>
        <span>Realised <strong style={{ color: p.realisedPnl >= 0 ? 'var(--up)' : 'var(--down)' }}>{p.realisedPnl >= 0 ? '+' : ''}{fmtCcy(p.realisedPnl)}</strong></span>
        <span>Unrealised <strong style={{ color: p.unrealisedPnl >= 0 ? 'var(--up)' : 'var(--down)' }}>{p.unrealisedPnl >= 0 ? '+' : ''}{fmtCcy(p.unrealisedPnl)}</strong></span>
        <CoverageChip cov={p.pnlCoverage} />
      </div>

      {/* intraday "shape of the day" — isolated in a boundary so it can never
          blank the numbers above it */}
      <div style={{ marginTop: 12 }}>
        <PanelErrorBoundary name="Intraday sparkline">
          <IntradaySparkline book={book} value={p.todayPnl} />
        </PanelErrorBoundary>
      </div>

      {/* goal bar */}
      <div style={{ marginTop: 14 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, color: 'var(--mute)', marginBottom: 5 }}>
          <span>Goal progress</span>
          <span><strong style={{ color: 'var(--ink)' }}>{(goal.progressPct ?? 0).toFixed(1)}%</strong> · {fmtCcy(goal.remaining ?? 0)} to go</span>
        </div>
        <div style={{ height: 8, borderRadius: 99, background: 'var(--paper-2)', overflow: 'hidden' }}>
          <div style={{ height: '100%', width: `${progress}%`, background: 'linear-gradient(90deg, var(--accent), color-mix(in oklab, var(--accent) 70%, var(--up)))', borderRadius: 99, transition: 'width .6s ease' }} />
        </div>
      </div>
    </div>
  );
}
