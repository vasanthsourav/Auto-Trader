// Emergency flat — close every open REAL position in one action (2026-07-31).
//
// The case this exists for: you're done with the day and don't want to close six
// positions one at a time while the tape moves against you. Each leg goes
// through the same server path as a single manual exit, so there is no second,
// less-tested order path for the moment that matters most.
//
// Two deliberate choices:
//  • it does not look like the other controls. This fires real market orders on
//    every open leg; it should read as the thing you press only when you mean it.
//  • the confirm states the count AND the net P&L being realised, because
//    "close 6 positions" and "realise −₹4,200" are different decisions.

import { useState } from 'react';
import { itb } from '../../lib/itbApi';
import type { LivePosition } from './usePaperTradeData';

const rupee = (n: number): string =>
  (n < 0 ? '-' : '+') + '₹' + Math.abs(Math.round(n)).toLocaleString('en-IN');

interface ExitAllResp {
  success: boolean; closed?: number; requested?: number;
  results?: Array<{ sym: string; display: string | null; ok: boolean; reason?: string | null }>;
  reason?: string | null;
}

export default function ExitAllButton({ positions, onDone }: {
  positions: LivePosition[];
  onDone: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const n = positions.length;
  const net = positions.reduce((a, p) => a + (Number(p.pnl) || 0), 0);

  const submit = () => {
    const ok = window.confirm(
      `Close ALL ${n} open live position${n > 1 ? 's' : ''}?\n\n` +
      positions.map(p => `  • ${p.display || p.sym}  ${rupee(Number(p.pnl) || 0)}`).join('\n') +
      `\n\nThis realises ${rupee(net)} and places real market orders on your ` +
      `Samco account. It cannot be undone.`);
    if (!ok) return;
    setBusy(true); setMsg(null);
    itb.post<ExitAllResp>('/api/live-sleeve/position/exit-all', {})
      .then(r => {
        const closed = r?.closed ?? 0;
        const req = r?.requested ?? n;
        if (r?.success) {
          setMsg({ ok: true, text: `Flat — ${closed} position${closed === 1 ? '' : 's'} closed` });
        } else {
          // Partial is the dangerous state: say exactly what is STILL open.
          const failed = (r?.results ?? []).filter(x => !x.ok);
          setMsg({
            ok: false,
            text: failed.length
              ? `${closed}/${req} closed — still open: ` +
                failed.map(f => `${f.display || f.sym} (${f.reason || 'refused'})`).join('; ')
              : (r?.reason || 'exit failed'),
          });
        }
        onDone();
      })
      .catch(e => setMsg({ ok: false, text: String(e?.message || e).slice(0, 180) }))
      .finally(() => setBusy(false));
  };

  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
      <button
        type="button"
        onClick={submit}
        disabled={busy}
        title={`Close all ${n} open live positions`}
        style={{
          fontSize: 10.5, fontWeight: 800, letterSpacing: '.06em',
          padding: '4px 11px', borderRadius: 'var(--radius-xs)',
          color: busy ? 'var(--mute)' : 'var(--down)',
          background: 'transparent',
          border: `1px solid ${busy ? 'var(--line)' : 'var(--down)'}`,
          cursor: busy ? 'default' : 'pointer',
          fontFamily: 'var(--font-mono)', whiteSpace: 'nowrap',
        }}
      >
        {busy ? 'closing…' : `EXIT ALL · ${n}`}
      </button>
      {msg && (
        <span style={{
          fontSize: 10.5, fontWeight: 600, lineHeight: 1.35,
          color: msg.ok ? 'var(--up)' : 'var(--down)',
        }}>
          {msg.ok ? '✓ ' : '✕ '}{msg.text}
        </span>
      )}
    </span>
  );
}
