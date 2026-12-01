import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';

// "System health" — the tester/watchdog agent's live report on the dashboard.
// Hardcoded colors (not theme vars) — a prior debug session showed theme
// variables can resolve invisible in this panel's context (2026-07-20).

const INK = 'var(--ink)', MUTE = 'var(--mute)', LINE = 'var(--line)', CARD = 'var(--paper-2)';
const GREEN = 'var(--accent)', RED = 'var(--down)', AMBER = 'var(--warn)';

interface Check { area: string; name: string; status: string; ok: boolean; detail: string; fix?: string | null; }
interface Report {
  ok: boolean; overall: string; generatedAt: string; marketOpen: boolean;
  summary: { total: number; ok: number; warnings: number; critical: number };
  checks: Check[];
}
interface HistRow { overall: string; ok: number; warnings: number; critical: number; ranAt: string; }

const AREA_LABEL: Record<string, string> = {
  liveness: 'Liveness', streaming: 'Market data', session: 'Session',
  execution: 'Execution', subsystems: 'Risk subsystems', anomaly: 'Anomalies',
  integrity: 'Integrity (truth layer)',
};
const AREA_ORDER = ['liveness', 'streaming', 'session', 'execution', 'subsystems', 'anomaly', 'integrity'];
const dot = (s: string) => s === 'ok' ? GREEN : s === 'critical' ? RED : AMBER;

export default function HealthAgentPanel({ book = 'paper' }: { book?: 'paper' | 'live' }) {
  const [r, setR] = useState<Report | null>(null);
  const [hist, setHist] = useState<HistRow[]>([]);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () => {
      itb.get<Report>(`/api/health-agent?book=${book}`)
        .then(d => { if (alive) { setR(d); setErr(null); } })
        .catch((e) => { if (alive) setErr(String(e?.message || e).slice(0, 140)); });
      itb.get<{ history: HistRow[] }>(`/api/health-agent/history?limit=24`)
        .then(d => { if (alive) setHist((d.history || []).slice().reverse()); })
        .catch(() => { /* history is optional */ });
    };
    load();
    const t = setInterval(load, 60000);
    return () => { alive = false; clearInterval(t); };
  }, [book]);

  const banner = !r ? { c: MUTE, bg: 'var(--paper-3)', txt: err ? 'unavailable' : 'checking…' }
    : r.overall === 'ok' ? { c: GREEN, bg: 'color-mix(in srgb, var(--accent) 10%, transparent)', txt: 'All systems healthy' }
    : r.overall === 'critical' ? { c: RED, bg: 'color-mix(in srgb, var(--down) 10%, transparent)', txt: `${r.summary.critical} critical · ${r.summary.warnings} warnings` }
    : { c: AMBER, bg: 'color-mix(in srgb, var(--warn) 12%, transparent)', txt: `${r.summary.warnings} warning(s) to review` };

  return (
    <div style={{ marginTop: 16, background: CARD, border: `1px solid ${LINE}`, borderRadius: 14, overflow: 'hidden' }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        padding: '13px 17px', borderBottom: `1px solid ${LINE}`, background: 'var(--paper-3)' }}>
        <h3 style={{ fontSize: 14, fontWeight: 700, margin: 0, color: INK }}>System health <span style={{ fontWeight: 500, color: MUTE }}>· watchdog</span></h3>
        <span style={{ fontSize: 11, color: MUTE }}>{r ? `${r.summary.ok}/${r.summary.total} OK` : ''}</span>
      </div>

      <div style={{ padding: 14 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '10px 12px',
          borderRadius: 10, background: banner.bg, marginBottom: r ? 14 : 0 }}>
          <span style={{ width: 10, height: 10, borderRadius: 5, background: banner.c, flex: '0 0 auto' }} />
          <span style={{ fontSize: 13.5, fontWeight: 700, color: banner.c }}>{banner.txt}</span>
          {r && <span style={{ marginLeft: 'auto', fontSize: 11, color: MUTE }}>
            {r.marketOpen ? 'market open' : 'market closed'}
          </span>}
        </div>

        {hist.length > 1 && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 14 }}>
            <span style={{ fontSize: 10, color: MUTE, flex: '0 0 auto' }}>recent</span>
            <div style={{ display: 'flex', gap: 3, alignItems: 'flex-end', flexWrap: 'wrap' }}>
              {hist.map((h, i) => (
                <span key={i}
                  title={`${new Date(h.ranAt).toLocaleString()} · ${h.overall} (ok ${h.ok}, warn ${h.warnings}, crit ${h.critical})`}
                  style={{ width: 8, height: 14, borderRadius: 2, background: dot(h.overall), opacity: 0.85 }} />
              ))}
            </div>
          </div>
        )}

        {r && AREA_ORDER.map(area => {
          const items = r.checks.filter(c => c.area === area);
          if (!items.length) return null;
          return (
            <div key={area} style={{ marginBottom: 12 }}>
              <div style={{ fontSize: 11, fontWeight: 700, letterSpacing: '.04em',
                textTransform: 'uppercase', color: MUTE, marginBottom: 6 }}>{AREA_LABEL[area] || area}</div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                {items.map((c, i) => (
                  <div key={c.name + i} style={{ display: 'grid', gridTemplateColumns: '14px 1.4fr 2.6fr',
                    alignItems: 'start', gap: 8, fontSize: 12.5 }}>
                    <span style={{ width: 9, height: 9, borderRadius: 5, background: dot(c.status), marginTop: 4 }} />
                    <span style={{ fontWeight: 600, color: INK }}>{c.name.replace(/_/g, ' ')}</span>
                    <span style={{ color: c.ok ? MUTE : dot(c.status) }}>
                      {c.detail}
                      {!c.ok && c.fix && <span style={{ display: 'block', color: MUTE, fontSize: 11, marginTop: 1 }}>→ {c.fix}</span>}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          );
        })}
        {!r && <div style={{ fontSize: 13, color: err ? RED : MUTE }}>{err ? `Health agent error — ${err}` : 'Running checks…'}</div>}
      </div>
    </div>
  );
}
