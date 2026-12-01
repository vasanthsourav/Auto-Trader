// Risk + Alerts sidebar panel. Risk pulls /api/risk (gross exposure, by
// type/sector, aggregate greeks, warnings, daily floor, cost cap). Alerts
// pulls /api/alerts. Both are read-only; the auto-trader manages risk
// state server-side.

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import { fmtCcy, fmtPct } from '../primitives/format';

// Backend emits warnings as { severity, text } per
// app/controllers/compat.py::risk(). Keep the shape so the panel can
// colour-code high/med/low — same convention the alerts list already
// uses. String inputs are tolerated too (legacy fallback) so a future
// downgrade of the backend payload doesn't crash this render.
type RiskWarning = string | { severity?: string; text?: string };

interface RiskResp {
  positionCount: number;
  gross: number;
  grossPctOfCorpus: number;
  bySector: Record<string, number>;
  byType: Record<string, number>;
  aggregateGreeks: { delta: number; theta: number };
  warnings: RiskWarning[];
  dailyFloor: number;
  costCap: number;
}

function warningText(w: RiskWarning): string {
  return typeof w === 'string' ? w : (w.text ?? '');
}
function warningColor(w: RiskWarning): string {
  if (typeof w === 'string') return 'var(--down)';
  const sev = (w.severity || '').toLowerCase();
  if (sev === 'high') return 'var(--down)';
  if (sev === 'med')  return 'var(--accent, #f59e0b)';
  return 'var(--ink-2)';
}

interface AlertItem {
  id: number | string;
  kind?: string;
  severity?: string;
  message?: string;
  created_at?: string;
}

export default function RiskAlertsPanel() {
  const [risk, setRisk] = useState<RiskResp | null>(null);
  const [alerts, setAlerts] = useState<AlertItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      itb.get<RiskResp>('/api/risk'),
      itb.get<{ alerts: AlertItem[] }>('/api/alerts?limit=5'),
    ])
      .then(([r, a]) => {
        if (cancelled) return;
        setRisk(r); setAlerts(a.alerts ?? []);
      })
      .catch((e: Error) => !cancelled && setError(e.message));
    return () => { cancelled = true; };
  }, []);

  if (error) {
    return <div style={{ padding: 16, fontSize: 12, color: 'var(--down)' }}>{error}</div>;
  }
  if (!risk || !alerts) {
    return <div style={{ padding: 16, fontSize: 12, color: 'var(--mute)' }}>Loading risk…</div>;
  }

  return (
    <div style={{ padding: 12, display: 'flex', flexDirection: 'column', gap: 12 }}>
      {/* Exposure summary */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
        <Tile label="Open positions" value={String(risk.positionCount)} mono />
        <Tile label="Gross" value={fmtCcy(risk.gross)} sub={fmtPct(risk.grossPctOfCorpus) + ' of corpus'} mono />
      </div>

      {/* By option type */}
      <div>
        <SectionLabel>By type</SectionLabel>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 6 }}>
          {Object.entries(risk.byType || {}).map(([k, v]) => (
            <Tile key={k} label={k} value={fmtCcy(v)} mono small />
          ))}
        </div>
      </div>

      {/* Greeks — guard against a missing aggregateGreeks payload (was crashing
          the whole panel with "Cannot read properties of undefined (toFixed)"
          when the book has no option positions, 2026-07-20). */}
      {risk.aggregateGreeks && (
        <div>
          <SectionLabel>Aggregate greeks</SectionLabel>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 }}>
            <Tile label="Delta" value={(risk.aggregateGreeks.delta ?? 0).toFixed(2)} mono small />
            <Tile label="Theta" value={(risk.aggregateGreeks.theta ?? 0).toFixed(2)} mono small />
          </div>
        </div>
      )}

      {/* By sector (only if any) */}
      {Object.keys(risk.bySector || {}).length > 0 && (
        <div>
          <SectionLabel>By sector</SectionLabel>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11, fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"' }}>
            {Object.entries(risk.bySector || {})
              .sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))
              .slice(0, 5)
              .map(([k, v]) => (
                <div key={k} style={{ display: 'flex', justifyContent: 'space-between', padding: '3px 6px', background: 'var(--paper-2)', borderRadius: 4 }}>
                  <span>{k}</span><span>{fmtCcy(v)}</span>
                </div>
              ))}
          </div>
        </div>
      )}

      {/* Floors */}
      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"', color: 'var(--mute)', borderTop: '1px solid var(--line)', paddingTop: 8 }}>
        <span>Daily floor: <span style={{ color: 'var(--down)' }}>{fmtCcy(risk.dailyFloor)}</span></span>
        <span>Cost cap: <span style={{ color: 'var(--ink-2)' }}>{fmtCcy(risk.costCap)}</span></span>
      </div>

      {/* Warnings */}
      {(risk.warnings || []).length > 0 && (
        <ul style={{ margin: 0, padding: '0 0 0 16px', fontSize: 11 }}>
          {(risk.warnings || []).map((w, i) => (
            <li key={i} style={{ color: warningColor(w) }}>{warningText(w)}</li>
          ))}
        </ul>
      )}

      {/* Alerts */}
      <div>
        <SectionLabel>Alerts</SectionLabel>
        {alerts.length === 0 ? (
          <div style={{ fontSize: 11, color: 'var(--mute)' }}>None.</div>
        ) : (
          <ul style={{ margin: 0, padding: '0 0 0 16px', fontSize: 11 }}>
            {alerts.map((a, i) => (
              <li key={a.id ?? i} style={{ color: a.severity === 'high' ? 'var(--down)' : 'var(--ink-2)' }}>
                {a.message || a.kind}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

function SectionLabel({ children }: { children: React.ReactNode }) {
  return (
    <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', marginBottom: 6, fontWeight: 500 }}>
      {children}
    </div>
  );
}

function Tile({ label, value, sub, small }: { label: string; value: string; sub?: string; mono?: boolean; small?: boolean }) {
  return (
    <div style={{ padding: small ? 6 : 8, borderRadius: 4, background: 'var(--paper-2)' }}>
      <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em', fontWeight: 500 }}>{label}</div>
      <div style={{ fontFamily: 'var(--font-mono)', fontFeatureSettings: '"tnum"', fontSize: small ? 13 : 15, fontWeight: 500, marginTop: 2 }}>{value}</div>
      {sub && <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 2 }}>{sub}</div>}
    </div>
  );
}
