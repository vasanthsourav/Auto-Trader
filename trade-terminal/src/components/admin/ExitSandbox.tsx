/** Parameter sandbox — replay recent trades under hypothetical exit geometry.
 *  The 11-Aug hand-analysis (which chose 15/30/4) productised. Honest bound:
 *  no MAE recorded, so tight stops score optimistically — compare directions. */
import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';

type R = { n: number; sim: { net: number; winPct: number | null };
           actual: { net: number; winPct: number | null }; caveat: string };
const inr = (v: number) => `${v < 0 ? '−' : '+'}₹${Math.abs(v).toLocaleString('en-IN')}`;

export default function ExitSandbox({ token }: { token: string }) {
  const [sl, setSl] = useState(15); const [tg, setTg] = useState(30);
  const [arm, setArm] = useState(4); const [r, setR] = useState<R | null>(null);
  const [busy, setBusy] = useState(false);
  const [applied, setApplied] = useState<string | null>(null);
  const apply = async () => {
    if (!window.confirm(`Apply SL ${sl}% / target ${tg}% / trail ${arm}% to ALL accounts, all segments? Takes effect on the next monitor tick.`)) return;
    try {
      await itb.post(`/api/admin/exit-geometry?adminToken=${encodeURIComponent(token)}`,
        { sl, target: tg, trail_arm: arm, trail_floor: 2.5 });
      setApplied(`applied ${sl}/${tg}/${arm} to the fleet`);
    } catch (e: unknown) {
      setApplied(`FAILED: ${(e as { message?: string })?.message || e}`);
    }
    setTimeout(() => setApplied(null), 6000);
  };
  useEffect(() => {
    const id = setTimeout(async () => {
      setBusy(true);
      try {
        setR(await itb.get<R>(`/api/admin/replay?sl=${sl}&target=${tg}&trail_arm=${arm}` +
          `&adminToken=${encodeURIComponent(token)}`));
      } catch { /* noop */ } finally { setBusy(false); }
    }, 350);
    return () => clearTimeout(id);
  }, [sl, tg, arm, token]);
  const Slider = ({ label, v, set, min, max }: {
    label: string; v: number; set: (n: number) => void; min: number; max: number;
  }) => (
    <label style={{ display: 'grid', gap: 3, fontSize: 11, color: 'var(--mute)', flex: 1 }}>
      <span>{label} <b style={{ color: 'var(--ink)', fontVariantNumeric: 'tabular-nums' }}>{v}%</b></span>
      <input type="range" min={min} max={max} step={0.5} value={v}
             onChange={e => set(Number(e.target.value))} style={{ accentColor: 'var(--accent)' }} />
    </label>
  );
  return (
    <div className="pt-section" style={{ textAlign: 'left' }}>
      <div className="pt-section-head">
        <h3>Exit sandbox — replay the last 8 days under a different geometry</h3>
        <span style={{ fontSize: 11, color: 'var(--mute)' }}>peak-based · optimistic for tight stops — compare directions</span>
      </div>
      <div className="pt-section-body" style={{ padding: '12px 14px', display: 'grid', gap: 12 }}>
        <div style={{ display: 'flex', gap: 22 }}>
          <Slider label="Stop" v={sl} set={setSl} min={3} max={35} />
          <Slider label="Target" v={tg} set={setTg} min={4} max={60} />
          <Slider label="Trail arms at" v={arm} set={setArm} min={2} max={15} />
        </div>
        {r && (
          <div style={{ display: 'flex', gap: 28, alignItems: 'baseline', opacity: busy ? .5 : 1 }}>
            <span style={{ fontSize: 12, color: 'var(--mute)' }}>{r.n} trades</span>
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 18, fontWeight: 700,
                           color: r.sim.net >= 0 ? 'var(--up)' : 'var(--down)' }}>
              {inr(r.sim.net)} <small style={{ fontWeight: 500 }}>({r.sim.winPct}% win)</small>
            </span>
            <span style={{ fontSize: 12, color: 'var(--mute)' }}>
              actual was <b style={{ color: r.actual.net >= 0 ? 'var(--up)' : 'var(--down)' }}>{inr(r.actual.net)}</b> ({r.actual.winPct}%)
            </span>
            <button onClick={apply} style={{
              marginLeft: 'auto', font: 'inherit', fontSize: 11.5, fontWeight: 700, cursor: 'pointer',
              padding: '5px 14px', borderRadius: 7, color: 'var(--accent-ink)',
              background: 'var(--accent)', border: '1px solid var(--accent)',
            }}>Apply to fleet</button>
          </div>
        )}
        {applied && <div style={{ fontSize: 11.5, color: applied.startsWith('FAILED') ? 'var(--down)' : 'var(--up)' }}>{applied}</div>}
      </div>
    </div>
  );
}
