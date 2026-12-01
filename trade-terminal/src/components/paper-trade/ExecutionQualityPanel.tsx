// Execution quality (2026-07-30) — what the stops actually COST to execute.
//
// A trader can't tell "my levels are wrong" from "my fills are bad" without
// this. On 2026-07-30 four live stops filled below their level; over 30 days it
// totals -Rs 5,540 across 40 stop exits, with one ASIANPAINT exit alone costing
// -Rs 1,825 (stop 43.00, filled 35.70).
//
// Rupees, not basis points: bps on a 40-lot option hides the money.

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';

const rupee = (n: number): string =>
  (n < 0 ? '-' : '') + '₹' + Math.abs(Math.round(n)).toLocaleString('en-IN');

interface SlipTrade {
  sym: string; display: string | null; exitReason: string;
  stop: number; fill: number; slipPct: number; costInr: number;
  qty: number; closedAt: string | null;
}
interface StopSlippage {
  stopExits: number; totalCostInr: number;
  avgSlipPct: number | null; worstSlipPct: number | null;
  worstTrade: SlipTrade | null; trades: SlipTrade[]; note: string | null;
}
interface ExecQuality {
  success: boolean; windowDays: number;
  orders: number; filled: number; rejected: number; fillRatePct: number | null;
  pricedForSlippage: number; slippageNote: string | null;
  avgSlippageBps: number | null;
  rejectReasons: Array<{ reason: string; count: number }>;
  stopSlippage?: StopSlippage;
}

const INK = 'var(--ink)';
const MUTE = 'var(--mute)';
const LINE = 'var(--line)';
const GREEN = 'var(--accent)';
const AMBER = 'var(--warn)';
const RED = 'var(--down)';

export default function ExecutionQualityPanel({ days = 30 }: { days?: number }) {
  const [q, setQ] = useState<ExecQuality | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    itb.get<ExecQuality>(`/api/execution-quality?days=${days}`)
      .then(r => { if (alive) { setQ(r); setErr(null); } })
      .catch(e => { if (alive) setErr(String(e?.message || e).slice(0, 140)); });
    return () => { alive = false; };
  }, [days]);

  const ss = q?.stopSlippage;

  return (
    <div style={{
      marginTop: 16, background: 'var(--paper-2)', border: `1px solid ${LINE}`,
      borderRadius: 14, overflow: 'hidden',
      boxShadow: 'var(--elev-2)',
    }}>
      <div style={{
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        padding: '13px 17px', borderBottom: `1px solid ${LINE}`, background: 'var(--paper-3)',
      }}>
        <h3 style={{ fontSize: 14, fontWeight: 700, margin: 0, color: INK }}>
          Execution quality
        </h3>
        <span style={{ fontSize: 12, color: MUTE }}>
          {q ? `last ${q.windowDays} days · real orders` : err ? 'unavailable' : 'loading…'}
        </span>
      </div>

      <div style={{ padding: 14 }}>
        {!q ? (
          <div style={{ fontSize: 13, color: err ? RED : MUTE }}>
            {err ? `Execution quality error — ${err}` : 'Loading…'}
          </div>
        ) : (
          <>
            {/* headline: what the stops cost */}
            <div style={{ display: 'flex', gap: 22, flexWrap: 'wrap', alignItems: 'baseline' }}>
              <Stat label="lost to stop fills"
                    value={ss ? rupee(ss.totalCostInr) : '—'}
                    tone={ss && ss.totalCostInr < 0 ? RED : MUTE} big />
              <Stat label="stop exits" value={ss ? String(ss.stopExits) : '—'} />
              <Stat label="avg slip"
                    value={ss?.avgSlipPct != null ? `${ss.avgSlipPct}%` : '—'}
                    tone={ss?.avgSlipPct != null && ss.avgSlipPct < -2 ? AMBER : MUTE} />
              <Stat label="worst slip"
                    value={ss?.worstSlipPct != null ? `${ss.worstSlipPct}%` : '—'}
                    tone={RED} />
              <Stat label="fill rate"
                    value={q.fillRatePct != null ? `${q.fillRatePct}%` : '—'}
                    tone={q.fillRatePct != null && q.fillRatePct < 80 ? AMBER : GREEN} />
              <Stat label="rejected" value={`${q.rejected}/${q.orders}`}
                    tone={q.rejected > 0 ? AMBER : MUTE} />
            </div>

            {/* per-trade detail — the evidence behind the headline */}
            {ss?.trades?.length ? (
              <div style={{ marginTop: 14, overflowX: 'auto' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11.5 }}>
                  <thead>
                    <tr style={{ color: MUTE, textAlign: 'left' }}>
                      <Th>contract</Th><Th>exit</Th>
                      <Th right>stop</Th><Th right>fill</Th>
                      <Th right>slip</Th><Th right>cost</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {ss.trades.slice(0, 8).map((t, i) => (
                      <tr key={(t.sym || '') + i} style={{ borderTop: `1px solid ${LINE}` }}>
                        <Td><span style={{ color: INK, fontWeight: 600 }}>
                          {t.display || t.sym}</span></Td>
                        <Td><span style={{ color: MUTE }}>{t.exitReason}</span></Td>
                        <Td right>{t.stop}</Td>
                        <Td right>{t.fill}</Td>
                        <Td right><span style={{
                          color: t.slipPct <= -5 ? RED : t.slipPct < 0 ? AMBER : GREEN,
                          fontWeight: 600,
                        }}>{t.slipPct}%</span></Td>
                        <Td right><span style={{
                          color: t.costInr < 0 ? RED : MUTE, fontWeight: 600,
                        }}>{rupee(t.costInr)}</span></Td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div style={{ fontSize: 12.5, color: MUTE, marginTop: 12 }}>
                {ss?.note || 'No stop-triggered exits in this window.'}
              </div>
            )}

            {/* why orders were refused — the other half of execution */}
            {q.rejectReasons?.length ? (
              <div style={{ marginTop: 14, borderTop: `1px solid ${LINE}`, paddingTop: 10 }}>
                <div style={{ fontSize: 11, color: MUTE, marginBottom: 6 }}>
                  Why orders were rejected
                </div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                  {q.rejectReasons.slice(0, 5).map(r => (
                    <span key={r.reason} style={{
                      fontSize: 10.5, padding: '3px 8px', borderRadius: 6,
                      color: AMBER, background: 'color-mix(in srgb, var(--warn) 10%, transparent)',
                      border: '1px solid color-mix(in srgb, var(--warn) 28%, transparent)',
                    }}>{r.reason} · {r.count}</span>
                  ))}
                </div>
              </div>
            ) : null}

            {/* be explicit when the order-level measure has no data to work with */}
            {q.slippageNote && (
              <div style={{ fontSize: 10.5, color: MUTE, marginTop: 10, lineHeight: 1.4 }}>
                Order-level slippage: {q.slippageNote}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

function Stat({ label, value, tone = INK, big = false }: {
  label: string; value: string; tone?: string; big?: boolean;
}) {
  return (
    <div>
      <div style={{
        fontSize: big ? 22 : 15, fontWeight: 800, color: tone,
        fontVariantNumeric: 'tabular-nums', lineHeight: 1.15,
      }}>{value}</div>
      <div style={{ fontSize: 10.5, color: MUTE, marginTop: 2 }}>{label}</div>
    </div>
  );
}

function Th({ children, right }: { children: React.ReactNode; right?: boolean }) {
  return <th style={{ fontWeight: 600, padding: '4px 8px', textAlign: right ? 'right' : 'left' }}>{children}</th>;
}
function Td({ children, right }: { children: React.ReactNode; right?: boolean }) {
  return <td style={{
    padding: '5px 8px', textAlign: right ? 'right' : 'left',
    fontVariantNumeric: 'tabular-nums', color: INK,
  }}>{children}</td>;
}
