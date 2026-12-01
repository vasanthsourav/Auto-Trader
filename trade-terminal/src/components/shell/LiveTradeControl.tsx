// Paper ⇄ Live VIEW toggle in the TopBar — the single, prominent control that
// switches the whole dashboard between the practice book and the REAL Samco
// account (via the isolated live sleeve). Backed by /api/live-sleeve/status so
// the LIVE side shows whether the sleeve is armed (●) and, on hover, exactly
// why a real order can or can't fire.

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';

interface SleeveStatus {
  ready?: boolean;
  reason?: string;
  settings?: { enabled?: boolean };
  realFundsInr?: number | null;
}

interface Props {
  liveView: boolean;
  onToggleView: (on: boolean) => void;
}

export default function LiveTradeControl({ liveView, onToggleView }: Props) {
  const [st, setSt] = useState<SleeveStatus | null>(null);

  useEffect(() => {
    const load = () => itb.get<SleeveStatus>('/api/live-sleeve/status').then(setSt).catch(() => {});
    load();
    const id = setInterval(load, 15_000);
    return () => clearInterval(id);
  }, []);

  const armed = !!st?.settings?.enabled;
  const ready = !!st?.ready;
  const hint = liveView
    ? (st?.reason || 'Live view — your real Samco account')
    : 'Viewing the paper (practice) book. Click LIVE to see your real account.';

  return (
    <div title={hint}
      style={{ display: 'inline-flex', alignItems: 'stretch', border: '1px solid var(--line)',
               borderRadius: 999, overflow: 'hidden' }}>
      {(['paper', 'live'] as const).map(m => {
        const on = (m === 'live') === liveView;
        const bg = on ? (m === 'live' ? 'var(--down)' : 'var(--accent)') : 'transparent';
        return (
          <button key={m} onClick={() => onToggleView(m === 'live')}
            style={{
              display: 'inline-flex', alignItems: 'center', gap: 5,
              padding: '4px 12px', fontSize: 11, fontWeight: 800, letterSpacing: '0.03em',
              border: 'none', cursor: 'pointer', background: bg,
              color: on ? 'var(--paper-2)' : 'var(--mute)',
            }}>
            {m === 'live'
              ? <>{armed ? (ready ? '● LIVE' : '◐ LIVE') : '○ LIVE'}</>
              : 'PAPER'}
          </button>
        );
      })}
    </div>
  );
}
