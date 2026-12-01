import PanelErrorBoundary from '../primitives/PanelErrorBoundary';
import PTCalendar, { type DailyCell } from './PTCalendar';

// P&L performance modal — calendar-only since 2026-07-03 (user removed the
// equity-curve Chart tab). Extracted verbatim from PaperTradeDashboard.tsx
// (2026-07-21 file split); behaviour unchanged.

interface PnlModalProps {
  dailyPnL: DailyCell[];
  onClose: () => void;
}

export default function PnlPerformanceModal({ dailyPnL, onClose }: PnlModalProps) {
  return (
    <div
      onClick={onClose}
      style={{
        position: 'fixed', inset: 0, zIndex: 1000,
        background: 'rgba(0,0,0,0.45)',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        padding: 20,
      }}
    >
      <div
        onClick={e => e.stopPropagation()}
        style={{
          background: 'var(--card)',
          border: '1px solid var(--line)',
          borderRadius: 14,
          width: 'min(960px, 100%)',
          maxHeight: '90vh',
          overflow: 'auto',
          boxShadow: '0 20px 60px rgba(0,0,0,0.35)',
        }}
      >
        <div style={{
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          padding: '14px 20px', borderBottom: '1px solid var(--line)', gap: 12,
        }}>
          <div>
            <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink)' }}>
              P&amp;L performance
            </div>
            <div style={{ fontSize: 11, color: 'var(--mute)', marginTop: 2 }}>
              Daily win-rate &amp; P&amp;L
            </div>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <button
              onClick={onClose}
              title="Close"
              aria-label="Close"
              style={{
                width: 28, height: 28, borderRadius: 8,
                border: '1px solid var(--line)', background: 'transparent',
                color: 'var(--ink-2)', cursor: 'pointer', fontSize: 16,
                lineHeight: 1,
              }}
            >×</button>
          </div>
        </div>
        <PanelErrorBoundary name="P&L performance">
          <PTCalendar dailyPnL={dailyPnL} />
        </PanelErrorBoundary>
      </div>
    </div>
  );
}
