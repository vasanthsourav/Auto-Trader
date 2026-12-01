// Right-side dock panel: the user's live auto-trader strategies (from the
// paper-trade backend, /api/strategies). Shows each strategy's status, win
// rate, trades and P&L, with pause/resume and delete. Was a legacy openclaw
// backtest viewer; repointed to the live backend 2026-07-07.

import { useCallback, useEffect, useState } from 'react';
import {
  isLoggedIn, listMyStrategies, deleteMyStrategy, setStrategyPaused,
  type StrategyListItem,
} from '../../lib/strategies-api';
import { fmtNum } from '../primitives/format';

interface Props { onSendMessage?: (msg: string) => void }

function statusChip(status: string) {
  const s = (status || '').toLowerCase();
  const map: Record<string, [string, string]> = {
    active: ['var(--accent)', 'color-mix(in srgb, var(--accent) 12%, transparent)'],
    shadow: ['var(--info)', 'color-mix(in srgb, var(--info) 12%, transparent)'],
    paused: ['var(--warn)', 'color-mix(in srgb, var(--warn) 12%, transparent)'],
    stopped: ['var(--down)', 'color-mix(in srgb, var(--down) 10%, transparent)'],
  };
  const [c, bg] = map[s] || ['var(--mute)', 'color-mix(in srgb, var(--mute) 12%, transparent)'];
  return (
    <span style={{ fontSize: 10, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.04em', color: c, background: bg, border: `1px solid ${`color-mix(in srgb, ${c} 28%, transparent)`}`, borderRadius: 99, padding: '2px 8px' }}>
      {s || 'unknown'}
    </span>
  );
}

export default function DockStrategies(_: Props) {
  const [items, setItems] = useState<StrategyListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | null>(null);

  const load = useCallback(async () => {
    if (!isLoggedIn()) { setItems([]); setError('Sign in to see your strategies.'); return; }
    setError(null);
    setItems(await listMyStrategies());
  }, []);

  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    const onFocus = () => load();
    const onSaved = () => load();
    window.addEventListener('focus', onFocus);
    window.addEventListener('samco:strategy-saved', onSaved as EventListener);
    return () => {
      window.removeEventListener('focus', onFocus);
      window.removeEventListener('samco:strategy-saved', onSaved as EventListener);
    };
  }, [load]);

  const onToggle = async (s: StrategyListItem) => {
    setBusy(s.id);
    const paused = (s.status || '').toLowerCase() === 'paused';
    await setStrategyPaused(s.id, !paused);
    await load();
    setBusy(null);
  };

  const onDelete = async (s: StrategyListItem) => {
    if (!confirm(`Delete strategy "${s.name}"?`)) return;
    setBusy(s.id);
    await deleteMyStrategy(s.id);
    await load();
    setBusy(null);
  };

  if (items === null) return <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>Loading strategies…</div>;
  if (error) return <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>{error}</div>;
  if (!items.length) return (
    <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12, lineHeight: 1.5 }}>
      No strategies yet. Create one in <b>Strategy Studio</b> — it starts in shadow mode and is promoted to your corpus once it proves ≥55% over ≥30 trades.
    </div>
  );

  return (
    <div style={{ padding: '10px 10px 18px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '2px 4px 10px', fontSize: 11.5, color: 'var(--mute)' }}>
        <span>{items.length} {items.length === 1 ? 'strategy' : 'strategies'}</span>
        <button onClick={load} title="Refresh" style={{ marginLeft: 'auto', background: 'none', border: 'none', color: 'var(--mute)', cursor: 'pointer', fontSize: 14 }}>↻</button>
      </div>

      {items.map(s => {
        const isBusy = busy === s.id;
        const pnl = Number(s.realised_pnl ?? 0);
        const paused = (s.status || '').toLowerCase() === 'paused';
        return (
          <div key={s.id} style={{ border: '1px solid var(--line)', borderRadius: 11, background: 'var(--card, #fff)', padding: '11px 12px', marginBottom: 8, opacity: isBusy ? 0.6 : 1 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
              <span style={{ fontWeight: 600, fontSize: 13 }}>{s.name}</span>
              <span style={{ marginLeft: 'auto' }}>{statusChip(s.status)}</span>
            </div>
            <div style={{ display: 'flex', gap: 14, fontSize: 11, color: 'var(--mute)', flexWrap: 'wrap' }}>
              <span>Win <b style={{ color: 'var(--ink)' }}>{fmtNum(s.win_rate_pct ?? 0)}%</b></span>
              <span>Trades <b style={{ color: 'var(--ink)' }}>{s.trade_count ?? 0}</b></span>
              <span>P&amp;L <b style={{ color: pnl >= 0 ? 'var(--up, #16a34a)' : 'var(--down, #dc2626)' }}>{pnl >= 0 ? '+' : ''}{fmtNum(pnl)}</b></span>
              {(s.open_positions ?? 0) > 0 && <span>Open <b style={{ color: 'var(--ink)' }}>{s.open_positions}</b></span>}
              {s.segment && <span>{s.segment}</span>}
            </div>
            <div style={{ display: 'flex', gap: 8, marginTop: 9 }}>
              <button disabled={isBusy} onClick={() => onToggle(s)} style={{ fontSize: 11, fontWeight: 600, color: paused ? 'var(--accent)' : 'var(--warn)', background: 'none', border: `1px solid ${paused ? 'color-mix(in srgb, var(--accent) 30%, transparent)' : 'color-mix(in srgb, var(--warn) 30%, transparent)'}`, borderRadius: 7, padding: '4px 10px', cursor: 'pointer' }}>
                {paused ? 'Resume' : 'Pause'}
              </button>
              <button disabled={isBusy} onClick={() => onDelete(s)} style={{ fontSize: 11, fontWeight: 600, color: 'var(--down)', background: 'none', border: '1px solid color-mix(in srgb, var(--down) 30%, transparent)', borderRadius: 7, padding: '4px 10px', cursor: 'pointer', marginLeft: 'auto' }}>
                Delete
              </button>
            </div>
          </div>
        );
      })}
    </div>
  );
}
