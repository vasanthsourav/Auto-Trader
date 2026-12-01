import { useState, useEffect } from 'react';
import { itb } from '../../lib/itbApi';

// Paper/live trade enable toggle. Extracted verbatim from PaperTradeDashboard.tsx (2026-07-21 split).

export function TradeToggle({ on, onDone }: { on: boolean; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [val, setVal] = useState(on);
  useEffect(() => { setVal(on); }, [on]);
  const flip = async () => {
    if (busy) return;
    const next = !val;
    setBusy(true); setVal(next);
    try {
      await itb.post('/api/live-sleeve/settings', { enabled: next });
      onDone();
    } catch {
      setVal(!next); // revert on failure
    } finally { setBusy(false); }
  };
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
      <span style={{ fontSize: 11, fontWeight: 700, color: 'var(--mute)', letterSpacing: '0.03em' }}>
        TRADE
      </span>
      <button onClick={flip} disabled={busy} title={val ? 'Live trading ON — click to stop' : 'Live trading OFF — click to allow trades'}
        style={{
          position: 'relative', width: 52, height: 28, borderRadius: 999, border: 'none',
          cursor: busy ? 'wait' : 'pointer', padding: 0,
          background: val ? 'var(--up, #059669)' : 'var(--line, #cbd5e1)',
          transition: 'background 0.15s',
        }}>
        <span style={{
          position: 'absolute', top: 3, left: val ? 27 : 3, width: 22, height: 22,
          borderRadius: '50%', background: 'var(--paper-2)', transition: 'left 0.15s',
          boxShadow: '0 1px 3px rgba(0,0,0,0.3)',
        }} />
      </button>
      <span style={{ fontSize: 12, fontWeight: 800, color: val ? 'var(--up, #059669)' : 'var(--mute)' }}>
        {val ? 'ON' : 'OFF'}
      </span>
    </div>
  );
}
