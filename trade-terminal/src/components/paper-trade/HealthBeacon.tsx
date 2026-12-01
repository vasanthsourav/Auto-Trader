// HealthBeacon — idea #4 (2026-07-24). Collapses the whole 17-check health
// report into ONE traffic light in the top bar: green "Armed & protected" when
// everything holds, amber/red with a count when it doesn't. You never think
// about it while green; when it goes red it's the loudest thing up top and
// clicking expands only the failing checks + their fix. The full panel still
// lives under the More tab for the deep dive.
import { useEffect, useRef, useState } from 'react';
import { itb } from '../../lib/itbApi';

interface Check { area: string; name: string; status: string; ok: boolean; detail: string; fix?: string | null }
interface Report {
  ok: boolean; overall: string;
  summary: { total: number; ok: number; warnings: number; critical: number };
  checks: Check[];
}

export default function HealthBeacon({ book = 'paper' }: { book?: 'paper' | 'live' }) {
  const [r, setR] = useState<Report | null>(null);
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let alive = true;
    const load = () => itb.get<Report>(`/api/health-agent?book=${book}`)
      .then(x => { if (alive && x?.summary) setR(x); })
      .catch(() => { /* keep last-known; the More-tab panel surfaces errors */ });
    load();
    const t = setInterval(load, 60000);
    return () => { alive = false; clearInterval(t); };
  }, [book]);

  // close on outside click
  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => { if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener('mousedown', onDoc);
    return () => document.removeEventListener('mousedown', onDoc);
  }, [open]);

  const overall = r?.overall ?? 'loading';
  const tone = overall === 'ok' ? { c: 'var(--up)', label: 'Armed & protected' }
    : overall === 'critical' ? { c: 'var(--down)', label: `${r!.summary.critical} critical` }
    : overall === 'loading' ? { c: 'var(--mute)', label: 'Checking…' }
    : { c: 'var(--warn)', label: `${r!.summary.warnings} to review` };
  const failing = (r?.checks ?? []).filter(c => !c.ok);

  return (
    <div ref={wrap} style={{ position: 'relative' }}>
      <button
        onClick={() => setOpen(o => !o)}
        title="System readiness — every guardrail that must hold for the sleeve to trade safely"
        style={{
          display: 'inline-flex', alignItems: 'center', gap: 7, padding: '7px 12px',
          border: `1px solid color-mix(in oklab, ${tone.c} 40%, var(--line))`,
          background: overall === 'ok' ? 'var(--paper)' : `color-mix(in oklab, ${tone.c} 10%, var(--paper))`,
          borderRadius: 10, cursor: 'pointer', fontSize: 12, fontWeight: 600, color: 'var(--ink)',
        }}>
        <span style={{
          width: 9, height: 9, borderRadius: '50%', background: tone.c,
          boxShadow: `0 0 0 3px color-mix(in oklab, ${tone.c} 25%, transparent)`,
          animation: overall === 'ok' ? undefined : 'live-pulse 1.4s ease-out infinite',
        }} />
        <span style={{ color: tone.c, fontWeight: 700 }}>{tone.label}</span>
        {r && <span style={{ color: 'var(--mute)', fontWeight: 500 }}>{r.summary.ok}/{r.summary.total}</span>}
        <span style={{ color: 'var(--mute)', fontSize: 10 }}>{open ? '▲' : '▼'}</span>
      </button>

      {open && (
        <div style={{
          position: 'absolute', top: 'calc(100% + 6px)', left: 0, zIndex: 50, width: 320,
          background: 'var(--card)', border: '1px solid var(--line)', borderRadius: 12,
          boxShadow: '0 20px 44px -20px color-mix(in srgb, var(--ink) 40%, transparent)', padding: 12,
        }}>
          <div style={{ fontSize: 11, fontWeight: 700, letterSpacing: '0.04em', textTransform: 'uppercase', color: 'var(--mute)', marginBottom: 8 }}>
            {book === 'live' ? 'Live sleeve' : 'Paper desk'} · readiness
          </div>
          {failing.length === 0 ? (
            <div style={{ fontSize: 12.5, color: 'var(--ink-2)', display: 'flex', alignItems: 'center', gap: 7 }}>
              <span style={{ color: 'var(--up)', fontSize: 15 }}>✓</span>
              All {r?.summary.total ?? ''} checks pass — the engine is clear to trade.
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, maxHeight: 300, overflowY: 'auto' }}>
              {failing.map((c, i) => {
                const cc = c.status === 'critical' ? 'var(--down)' : 'var(--warn)';
                return (
                  <div key={c.name + i} style={{ display: 'flex', gap: 8 }}>
                    <span style={{ width: 8, height: 8, borderRadius: '50%', background: cc, marginTop: 5, flexShrink: 0 }} />
                    <div style={{ minWidth: 0 }}>
                      <div style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink)' }}>{c.name}</div>
                      <div style={{ fontSize: 11, color: 'var(--ink-2)', lineHeight: 1.35 }}>{c.detail}</div>
                      {c.fix && <div style={{ fontSize: 11, color: cc, marginTop: 1 }}>→ {c.fix}</div>}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
