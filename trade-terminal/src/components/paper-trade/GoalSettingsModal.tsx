// GoalSettingsModal — single place to edit every user-tunable knob the
// auto-trader / monitor / risk gates read from `user_profiles`. Saves
// through POST /api/profile, which is the same write path the original
// onboarding flow uses.
//
// Why one modal vs scattering edit affordances across tiles:
// every field here is part of one risk profile — corpus + target define
// the goal; sl/target define the trade envelope; trailActivate/buffer
// define when the monitor's trailing logic kicks in. Editing them in
// isolation produces inconsistent risk math (e.g. shrink SL without
// updating trail floor and the trail "below SL" never engages).

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import { fmtCcy } from '../primitives/format';

interface ProfileResp {
  success: boolean;
  profile: {
    uid: string;
    startCorpus: number;
    targetCorpus: number;
    months: number;
    maxTradesPerDay: number;
    successThreshold: number;
    indexThreshold: number | null;
    mcxThreshold: number | null;
    slPct: number;
    targetPct: number;
    trailActivatePct: number | null;
    trailBufferPct: number | null;
    trailFloorPct: number | null;
    trailTargetBufferPct: number | null;
    tradingDays: number;
    dailyTargetPct: number;
    dailyTargetInr: number;
    deadlineDate: string;
    dayProfitTargetInr?: number | null;
    dayMaxLossInr?: number | null;
    enableMcx?: boolean;
    enableIndexOptions?: boolean;
    enableStockOptions?: boolean;
    convictionWindow?: {
      index?: { min?: number; max?: number };
      stock?: { min?: number; max?: number };
      mcx?: { min?: number; max?: number };
    } | null;
    indexEntryStart?: string | null;
    indexEntryEnd?: string | null;
  } | null;
}

interface FormState {
  startCorpus: string;
  targetCorpus: string;
  months: string;
  maxTradesPerDay: string;
  successThreshold: string;
  indexThreshold: string;  // blank means "use successThreshold for indices"
  mcxThreshold: string;    // blank means "use the engine MCX default (~50)"
  slPct: string;
  targetPct: string;
  trailActivatePct: string;
  trailBufferPct: string;
  trailFloorPct: string;
  dayProfitTargetInr: string;  // blank = system default (₹25,000)
  dayMaxLossInr: string;       // blank = system default (₹15,000)
  enableMcx: boolean;
  enableIndexOptions: boolean;
  enableStockOptions: boolean;
  // Conviction WINDOW per segment (2026-08-07). A floor alone was the wrong
  // control: raising it measurably made results worse, because the losses sit
  // at the TOP of the range, not the bottom.
  convIndexMin: string; convIndexMax: string;
  convStockMin: string; convStockMax: string;
  convMcxMin: string;   convMcxMax: string;
  // Index options trade ONLY inside this window (HH:MM, IST).
  indexEntryStart: string;
  indexEntryEnd: string;
}

const empty: FormState = {
  startCorpus: '', targetCorpus: '', months: '',
  maxTradesPerDay: '', successThreshold: '', indexThreshold: '', mcxThreshold: '',
  slPct: '', targetPct: '',
  trailActivatePct: '', trailBufferPct: '', trailFloorPct: '',
  dayProfitTargetInr: '', dayMaxLossInr: '',
  enableMcx: true, enableIndexOptions: true, enableStockOptions: true,
  convIndexMin: '55', convIndexMax: '65',
  convStockMin: '55', convStockMax: '65',
  convMcxMin: '55',   convMcxMax: '65',
  indexEntryStart: '12:00', indexEntryEnd: '12:30',
};

function toForm(p: NonNullable<ProfileResp['profile']>): FormState {
  return {
    startCorpus: String(p.startCorpus ?? ''),
    targetCorpus: String(p.targetCorpus ?? ''),
    months: String(p.months ?? ''),
    maxTradesPerDay: String(p.maxTradesPerDay ?? ''),
    successThreshold: String(p.successThreshold ?? ''),
    indexThreshold: p.indexThreshold != null ? String(p.indexThreshold) : '',
    mcxThreshold: p.mcxThreshold != null ? String(p.mcxThreshold) : '',
    slPct: String(p.slPct ?? ''),
    targetPct: String(p.targetPct ?? ''),
    trailActivatePct: p.trailActivatePct != null ? String(p.trailActivatePct) : '',
    trailBufferPct: p.trailBufferPct != null ? String(p.trailBufferPct) : '',
    trailFloorPct: p.trailFloorPct != null ? String(p.trailFloorPct) : '',
    dayProfitTargetInr: p.dayProfitTargetInr != null ? String(p.dayProfitTargetInr) : '',
    dayMaxLossInr: p.dayMaxLossInr != null ? String(p.dayMaxLossInr) : '',
    enableMcx: p.enableMcx !== false,
    enableIndexOptions: p.enableIndexOptions !== false,
    enableStockOptions: p.enableStockOptions !== false,
    convIndexMin: String(p.convictionWindow?.index?.min ?? 55),
    convIndexMax: String(p.convictionWindow?.index?.max ?? 65),
    convStockMin: String(p.convictionWindow?.stock?.min ?? 55),
    convStockMax: String(p.convictionWindow?.stock?.max ?? 65),
    convMcxMin: String(p.convictionWindow?.mcx?.min ?? 55),
    convMcxMax: String(p.convictionWindow?.mcx?.max ?? 65),
    indexEntryStart: String(p.indexEntryStart ?? '12:00'),
    indexEntryEnd: String(p.indexEntryEnd ?? '12:30'),
  };
}

function toPayload(f: FormState): Record<string, unknown> {
  const num = (s: string, fallback: number) => {
    const n = Number(s);
    return Number.isFinite(n) && n > 0 ? n : fallback;
  };
  // indexThreshold: blank or 0 → null (means "use successThreshold for
  // indices too"). Otherwise clamp to 1..100 like the stock threshold.
  const idxRaw = f.indexThreshold.trim();
  const idxNum = Number(idxRaw);
  const indexThreshold = idxRaw === '' || !Number.isFinite(idxNum) || idxNum <= 0
    ? null
    : Math.max(1, Math.min(100, Math.round(idxNum)));
  // mcxThreshold: blank or 0 → null (means "use the engine MCX default").
  // Commodity momentum scores on a lower scale, so this is normally set
  // below the stock/index bars. Clamp 1..100 like the others.
  const mcxRaw = f.mcxThreshold.trim();
  const mcxNum = Number(mcxRaw);
  const mcxThreshold = mcxRaw === '' || !Number.isFinite(mcxNum) || mcxNum <= 0
    ? null
    : Math.max(1, Math.min(100, Math.round(mcxNum)));
  // Daily locks: blank/0 → null (system defaults: ₹25k bank / ₹15k max loss).
  const lockInr = (s: string) => {
    const n = Number(s.trim());
    return s.trim() === '' || !Number.isFinite(n) || n <= 0 ? null : Math.round(n);
  };
  return {
    dayProfitTargetInr: lockInr(f.dayProfitTargetInr),
    dayMaxLossInr: lockInr(f.dayMaxLossInr),
    enableMcx: f.enableMcx,
    enableIndexOptions: f.enableIndexOptions,
    enableStockOptions: f.enableStockOptions,
    startCorpus: num(f.startCorpus, 100000),
    targetCorpus: num(f.targetCorpus, 1000000),
    months: num(f.months, 3),
    maxTradesPerDay: Math.max(1, Math.round(num(f.maxTradesPerDay, 20))),
    successThreshold: Math.max(1, Math.min(100, Math.round(num(f.successThreshold, 60)))),
    indexThreshold,
    mcxThreshold,
    slPct: num(f.slPct, 30),
    targetPct: num(f.targetPct, 50),
    trailActivatePct: num(f.trailActivatePct, 20),
    trailBufferPct: num(f.trailBufferPct, 10),
    trailFloorPct: num(f.trailFloorPct, 15),
    // Conviction window per segment. A max at or below the min is treated by
    // the backend as "no ceiling" rather than blocking everything, so a
    // mis-typed value cannot take the book offline.
    convictionWindow: {
      index: { min: num(f.convIndexMin, 55), max: num(f.convIndexMax, 65) },
      stock: { min: num(f.convStockMin, 55), max: num(f.convStockMax, 65) },
      mcx:   { min: num(f.convMcxMin, 55),   max: num(f.convMcxMax, 65) },
    },
    indexEntryStart: /^\d{1,2}:\d{2}$/.test(f.indexEntryStart.trim())
      ? f.indexEntryStart.trim() : '12:00',
    indexEntryEnd: /^\d{1,2}:\d{2}$/.test(f.indexEntryEnd.trim())
      ? f.indexEntryEnd.trim() : '12:30',
  };
}

interface Props {
  open: boolean;
  onClose: () => void;
  onSaved?: () => void;  // dashboard refreshes its own data on this
}

// ── Per-segment envelope (MCX / index option / stock option) ────────────────
type SegKey = 'MCX' | 'INDEX' | 'STOCK';
// Every stored field must be editable here: `save` upserts ALL of them, so a
// column the UI hides would be silently wiped to NULL (→ back to "inherit") the
// first time the user saves the row.
interface SegRow {
  slPct: string; targetPct: string; lots: string;
  trailActivatePct: string; trailBufferPct: string; trailFloorPct: string;
}
type SegForm = Record<SegKey, SegRow>;
interface SegResp {
  success: boolean;
  segments: Record<SegKey, {
    slPct: number; targetPct: number; lots: number; customised: boolean;
    trailActivatePct?: number; trailBufferPct?: number; trailFloorPct?: number;
  }>;
}

// PREVIEW ONLY — mirrors segment_prefs._derive_trail on the backend, which is
// always the source of truth. Blank trail fields follow SL/target automatically,
// so show the user the number that will actually apply rather than a bare "—".
const TRAIL_ARM_OF_TARGET = 0.6;
const TRAIL_BUF_OF_SL = 0.4;
const TRAIL_FLOOR_OF_TARGET = 0.3;

function derivedTrail(slRaw: string, tgtRaw: string, slFallback: string, tgtFallback: string) {
  const sl = Number(slRaw || slFallback) || 0;
  const tgt = Number(tgtRaw || tgtFallback) || 0;
  if (sl <= 0 || tgt <= 0) return { arm: '—', buf: '—', flr: '—' };
  const arm = Math.min(tgt * TRAIL_ARM_OF_TARGET, tgt * 0.9);   // must fire before target
  const flr = Math.min(tgt * TRAIL_FLOOR_OF_TARGET, arm * 0.8); // must sit below the arm
  const buf = Math.min(sl * TRAIL_BUF_OF_SL, sl);               // never looser than the stop
  const r = (n: number) => String(Math.round(n * 100) / 100);
  return { arm: r(arm), buf: r(buf), flr: r(flr) };
}

const SEG_KEYS: SegKey[] = ['MCX', 'INDEX', 'STOCK'];
const SEG_LABEL: Record<SegKey, string> = {
  MCX: 'MCX commodity', INDEX: 'Index options', STOCK: 'Stock options',
};
const emptyRow: SegRow = {
  slPct: '', targetPct: '', lots: '',
  trailActivatePct: '', trailBufferPct: '', trailFloorPct: '',
};
const emptySegs: SegForm = { MCX: { ...emptyRow }, INDEX: { ...emptyRow }, STOCK: { ...emptyRow } };

/** Only show a value when the user actually customised that segment — otherwise
 *  leave it blank so the field reads as "inherits the global envelope". */
function toSegForm(s: SegResp['segments']): SegForm {
  const out = { ...emptySegs };
  for (const k of SEG_KEYS) {
    const v = s?.[k];
    out[k] = v?.customised
      ? {
        slPct: String(v.slPct ?? ''), targetPct: String(v.targetPct ?? ''),
        lots: String(v.lots ?? ''),
        trailActivatePct: String(v.trailActivatePct ?? ''),
        trailBufferPct: String(v.trailBufferPct ?? ''),
        trailFloorPct: String(v.trailFloorPct ?? ''),
      }
      : { ...emptyRow };
  }
  return out;
}

export default function GoalSettingsModal({ open, onClose, onSaved }: Props) {
  const [form, setForm] = useState<FormState>(empty);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  // Per-segment envelope (2026-07-16): MCX / index option / stock option each get
  // their OWN SL% / target% / lots, so the user tunes each trade type to their
  // mindset. Blank = inherit the global per-trade envelope above. Read by BOTH
  // the paper monitor and the live sleeve (/api/segment-prefs).
  const [segs, setSegs] = useState<SegForm>(emptySegs);

  useEffect(() => {
    if (!open) return;
    setError(null); setSavedAt(null); setLoading(true);
    Promise.all([
      itb.get<ProfileResp>('/api/profile').then(r => { if (r.profile) setForm(toForm(r.profile)); }),
      itb.get<SegResp>('/api/segment-prefs')
        .then(r => { if (r.segments) setSegs(toSegForm(r.segments)); })
        .catch(() => { /* prefs are optional — never block the profile editor */ }),
    ])
      .catch(e => setError(e?.message ?? 'Failed to load profile'))
      .finally(() => setLoading(false));
  }, [open]);

  const onSegChange = (seg: SegKey, k: keyof SegRow) =>
    (e: React.ChangeEvent<HTMLInputElement>) =>
      setSegs(prev => ({ ...prev, [seg]: { ...prev[seg], [k]: e.target.value } }));

  const onChange = (k: keyof FormState) => (e: React.ChangeEvent<HTMLInputElement>) => {
    setForm(prev => ({ ...prev, [k]: e.target.value }));
  };

  const onSave = async () => {
    if (saving) return;
    // Starting corpus must be below the target (2026-07-21) — otherwise the goal
    // has no room to grow. Block early with a clear message.
    const sc = Number(form.startCorpus), tc = Number(form.targetCorpus);
    if (sc > 0 && tc > 0 && tc <= sc) {
      setError(`Target corpus must be greater than the starting corpus (₹${sc.toLocaleString('en-IN')} ≥ ₹${tc.toLocaleString('en-IN')}).`);
      return;
    }
    setSaving(true); setError(null);
    try {
      const payload = toPayload(form);
      const r = await itb.post<ProfileResp>('/api/profile', payload);
      if (r.profile) setForm(toForm(r.profile));
      // Per-segment envelope — one POST per segment the user filled in. A blank
      // field sends null, which makes that segment fall back to the global
      // envelope above (never silently pins it to a stale number).
      const num = (v: string) => (v.trim() === '' ? null : Number(v));
      for (const k of SEG_KEYS) {
        const row = segs[k];
        // Skip only when EVERY field is blank — a row with just a trail value set
        // must still save (checking the SL/target/lots trio alone silently
        // dropped it).
        if (Object.values(row).every(v => v.trim() === '')) continue;
        await itb.post('/api/segment-prefs', {
          segment: k, slPct: num(row.slPct), targetPct: num(row.targetPct), lots: num(row.lots),
          trailActivatePct: num(row.trailActivatePct),
          trailBufferPct: num(row.trailBufferPct),
          trailFloorPct: num(row.trailFloorPct),
        });
      }
      setSavedAt(new Date().toLocaleTimeString());
      onSaved?.();
      // Brief "Saved ✓" flash, then auto-close. 600ms is enough to read
      // the confirmation in the footer without making the modal feel
      // sticky after the user's already done.
      setTimeout(() => onClose(), 600);
    } catch (e: any) {
      // Stay open on error so the user can see the message + retry.
      setError(e?.message ?? 'Save failed');
    } finally {
      setSaving(false);
    }
  };

  if (!open) return null;

  // Derived previews so the user sees what the % values translate to.
  const startCorpusN = Number(form.startCorpus) || 0;
  const slInr = (startCorpusN * (Number(form.slPct) || 0)) / 100;
  const tgtInr = (startCorpusN * (Number(form.targetPct) || 0)) / 100;

  return (
    <div onClick={onClose} style={{
      position: 'fixed', inset: 0, zIndex: 1000,
      background: 'rgba(0,0,0,0.45)',
      display: 'flex', alignItems: 'center', justifyContent: 'center',
      padding: 24,
    }}>
      <div onClick={e => e.stopPropagation()} style={{
        background: 'var(--paper, #fff)', borderRadius: 16,
        width: 'min(720px, 100%)', maxHeight: '90vh',
        display: 'flex', flexDirection: 'column', overflow: 'hidden',
        boxShadow: '0 20px 60px rgba(0,0,0,0.25)',
      }}>
        {/* Header */}
        <div style={{
          padding: '16px 20px', borderBottom: '1px solid var(--line)',
          display: 'flex', alignItems: 'center', gap: 12,
        }}>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 16, fontWeight: 600, color: 'var(--ink)' }}>Goal &amp; risk settings</div>
            <div style={{ fontSize: 12, color: 'var(--mute)', marginTop: 2 }}>
              Auto-trader, monitor and risk gates read these every tick. Trailing
              SL / target update automatically based on the % you set here.
            </div>
          </div>
          <button onClick={onClose} aria-label="Close" style={{
            background: 'transparent', border: 'none', cursor: 'pointer',
            fontSize: 20, color: 'var(--mute)', padding: 4,
          }}>×</button>
        </div>

        {/* Body */}
        <div style={{ padding: 20, overflowY: 'auto', display: 'grid', gap: 18 }}>
          {loading && <div style={{ fontSize: 12, color: 'var(--mute)' }}>Loading current profile…</div>}
          {error && (
            <div style={{ fontSize: 12, color: 'var(--down)', padding: 10,
              background: 'color-mix(in oklab, var(--down) 6%, var(--paper))',
              borderRadius: 8 }}>
              {error}
            </div>
          )}

          <Section title="Goal">
            <Field label="Starting capital (₹)" hint="Funds available at goal start. Drives risk-budget %."
              type="number" min={1000} step={1000}
              value={form.startCorpus} onChange={onChange('startCorpus')} />
            <Field label="Target corpus (₹)" hint="The number you're aiming to reach by deadline."
              type="number" min={1000} step={1000}
              value={form.targetCorpus} onChange={onChange('targetCorpus')} />
            <Field label="Months to target" hint="Used to compute daily required %."
              type="number" min={1} step={1}
              value={form.months} onChange={onChange('months')} />
          </Section>

          <Section title="Auto-trader (Agentic Bounce + News)">
            <Field label="Conviction threshold (%) — stocks"
              hint="Stock signals below this aren't auto-fired. Lower = more aggressive."
              type="number" min={1} max={100} step={1}
              value={form.successThreshold} onChange={onChange('successThreshold')} />
            <Field label="Conviction threshold (%) — indices"
              hint="NIFTY / BANKNIFTY / FINNIFTY / SENSEX bar. Blank = use stock threshold. Index intel runs more conservative (50–55%), so set this lower (e.g. 50) to actually fire index trades."
              type="number" min={0} max={100} step={1} placeholder="blank = match stocks"
              value={form.indexThreshold} onChange={onChange('indexThreshold')} />
            <Field label="Conviction threshold (%) — MCX"
              hint="CRUDEOIL / NATURALGAS / … bar. Commodity momentum scores on a lower scale than options, so keep this below the stock/index bars (e.g. 45–50). Blank = engine default (~50)."
              type="number" min={0} max={100} step={1} placeholder="blank = engine default (~50)"
              value={form.mcxThreshold} onChange={onChange('mcxThreshold')} />
            <Field label="Max trades / day"
              hint="Hard cap on auto-fires across all strategies for a session."
              type="number" min={1} step={1}
              value={form.maxTradesPerDay} onChange={onChange('maxTradesPerDay')} />
          </Section>

          <Section title="Trading segments">
            <Toggle label="Index options (spreads)" checked={form.enableIndexOptions}
              hint="NIFTY / BANKNIFTY / FINNIFTY / SENSEX — expressed as defined-risk credit spreads."
              onChange={v => setForm(prev => ({ ...prev, enableIndexOptions: v }))} />
            <Toggle label="Stock options" checked={form.enableStockOptions}
              hint="Single-stock F&O. Currently shadow-only until a setup proves its edge."
              onChange={v => setForm(prev => ({ ...prev, enableStockOptions: v }))} />
            <Toggle label="MCX commodities" checked={form.enableMcx}
              hint="Gold / Silver / Copper / Crude futures, 09:00–23:30 session."
              onChange={v => setForm(prev => ({ ...prev, enableMcx: v }))} />
          </Section>

          <Section title="Conviction window">
            <p style={{ margin: '0 0 10px', fontSize: 12.5, color: '#667085', lineHeight: 1.5 }}>
              A signal fires only when its conviction sits <em>inside</em> the window.
              Across 181 scored trades, raising the floor alone made results worse at
              every step — the losses concentrate at the <em>top</em> of the range
              (85%+ lost ₹1.46L over 60 trades while carrying triple the position size).
              Bounding both ends turned the same trades positive.
            </p>
            <Field label="Index — min %" type="number" min={0} max={100} step={1}
              hint="Below this, an index signal is refused."
              value={form.convIndexMin} onChange={onChange('convIndexMin')} />
            <Field label="Index — max %" type="number" min={0} max={100} step={1}
              hint="Above this it is refused too. Set to 100 for no ceiling."
              value={form.convIndexMax} onChange={onChange('convIndexMax')} />
            <Field label="Stock — min %" type="number" min={0} max={100} step={1}
              hint="Applies to single-stock F&O."
              value={form.convStockMin} onChange={onChange('convStockMin')} />
            <Field label="Stock — max %" type="number" min={0} max={100} step={1}
              hint="Set to 100 for no ceiling."
              value={form.convStockMax} onChange={onChange('convStockMax')} />
            <Field label="MCX — min %" type="number" min={0} max={100} step={1}
              hint="Applies to commodity signals."
              value={form.convMcxMin} onChange={onChange('convMcxMin')} />
            <Field label="MCX — max %" type="number" min={0} max={100} step={1}
              hint="Set to 100 for no ceiling."
              value={form.convMcxMax} onChange={onChange('convMcxMax')} />
          </Section>

          <Section title="Index entry window">
            <p style={{ margin: '0 0 10px', fontSize: 12.5, color: '#667085', lineHeight: 1.5 }}>
              Index options trade <strong>only</strong> between these times — nothing
              before, nothing after. The 09:30 slot was the book's single largest loss
              pool (202 trades, −₹2.02L) and the first hour cost −₹3.42L, while
              12:00–12:30 was the one clearly positive window. Stock options are not
              affected and keep their own 09:30 start.
            </p>
            <Field label="Start (HH:MM IST)" type="text" placeholder="12:00"
              hint="24-hour clock."
              value={form.indexEntryStart} onChange={onChange('indexEntryStart')} />
            <Field label="End (HH:MM IST)" type="text" placeholder="12:30"
              hint="Inclusive."
              value={form.indexEntryEnd} onChange={onChange('indexEntryEnd')} />
          </Section>

          <Section title="Daily book locks">
            <Field label="Bank the day at (₹)"
              hint="When the day's combined P&L (all books) reaches this, winners are squared off and entries stop — the green day is locked. Blank = system default ₹25,000."
              type="number" min={0} step={1000} placeholder="25000"
              value={form.dayProfitTargetInr} onChange={onChange('dayProfitTargetInr')} />
            <Field label="Max loss per day (₹)"
              hint="If the day's combined P&L falls to minus this, EVERYTHING is flattened and entries stop. Small red days are the price of 90% green ones. Blank = system default ₹15,000."
              type="number" min={0} step={1000} placeholder="15000"
              value={form.dayMaxLossInr} onChange={onChange('dayMaxLossInr')} />
          </Section>

          <Section title="Per-trade envelope (SL / Target / Trail)">
            <Field label="Stop loss (%)"
              hint="Premium drops by this much from entry → SL_HIT. Also drives the per-trade risk budget at 1.5% of corpus."
              type="number" min={1} step={0.5}
              value={form.slPct} onChange={onChange('slPct')} />
            <Field label="Target (%)"
              hint="Premium rises by this much from entry → TARGET_HIT."
              type="number" min={1} step={0.5}
              value={form.targetPct} onChange={onChange('targetPct')} />
            <Field label="Trail activate (%)"
              hint="Once profit crosses this from entry, the trailing stop replaces base SL."
              type="number" min={1} step={0.5}
              value={form.trailActivatePct} onChange={onChange('trailActivatePct')} />
            <Field label="Trail buffer (%)"
              hint="Trailing stop sits this much BELOW the running peak LTP."
              type="number" min={1} step={0.5}
              value={form.trailBufferPct} onChange={onChange('trailBufferPct')} />
            <Field label="Trail floor (%)"
              hint="Trail won't drop below this much above entry — locks in min profit once activated."
              type="number" min={1} step={0.5}
              value={form.trailFloorPct} onChange={onChange('trailFloorPct')} />
          </Section>

          {/* Per-segment envelope — a commodity behaves nothing like an index
              option, so each trade type gets its own SL / target / lot size.
              Blank = inherit the envelope above. Applies to paper AND real money. */}
          <div>
            <div style={{
              fontSize: 10, fontWeight: 600, letterSpacing: '0.06em',
              color: 'var(--mute)', textTransform: 'uppercase', marginBottom: 4,
            }}>Per-segment SL / Target / Lots / Trailing</div>
            <div style={{ fontSize: 11, color: 'var(--mute)', marginBottom: 10, lineHeight: 1.5 }}>
              Tune each trade type to your mindset — MCX moves nothing like an index option.
              Leave a field blank to inherit the envelope above. Applies to <strong>paper and real money</strong>.
              <br />
              <strong>Trailing follows your SL / Target automatically</strong> — leave the three trail
              fields blank and they track whatever envelope you set (the greyed number is what will
              apply). Type a value only to override it.
              <br />
              <em>Arm</em> = profit % where the trailing stop switches on (always below Target, or the
              target would fire first and the trail would never run); <em>Buffer</em> = how far under the
              peak it sits (smaller = less profit given back, but stopped out by smaller wiggles);{' '}
              <em>Floor</em> = minimum profit % locked once armed.
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1.25fr .8fr .8fr .7fr .8fr .8fr .8fr', gap: 8, alignItems: 'end' }}>
              <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>Segment</div>
              <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>SL %</div>
              <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>Target %</div>
              <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>Lots</div>
              <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>Trail arm %</div>
              <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>Buffer %</div>
              <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>Floor %</div>
              {SEG_KEYS.map(k => {
                // Blank trail = follows this segment's SL/target. Show that number
                // live as the placeholder so "blank" is never a mystery.
                const d = derivedTrail(segs[k].slPct, segs[k].targetPct, form.slPct, form.targetPct);
                return (
                  <SegRowFields key={k} label={SEG_LABEL[k]} row={segs[k]}
                    onSl={onSegChange(k, 'slPct')} onTg={onSegChange(k, 'targetPct')}
                    onLots={onSegChange(k, 'lots')}
                    onArm={onSegChange(k, 'trailActivatePct')}
                    onBuf={onSegChange(k, 'trailBufferPct')}
                    onFlr={onSegChange(k, 'trailFloorPct')}
                    placeholder={{
                      sl: form.slPct || '—', tg: form.targetPct || '—',
                      arm: d.arm, buf: d.buf, flr: d.flr,
                    }} />
                );
              })}
            </div>
          </div>

          {/* Live preview of what the % values translate to in ₹ */}
          {startCorpusN > 0 && (
            <div style={{
              fontSize: 11, color: 'var(--mute)', padding: 10,
              background: 'color-mix(in oklab, var(--accent) 4%, var(--paper))',
              borderRadius: 8, border: '1px solid var(--line)',
            }}>
              <div style={{ fontWeight: 600, color: 'var(--ink-1)', marginBottom: 4 }}>
                Preview · what these % mean in ₹
              </div>
              On {fmtCcy(startCorpusN)} starting capital, your typical trade can lose up to{' '}
              <strong style={{ color: 'var(--down)' }}>{fmtCcy(slInr / 100 * 1.5)}</strong>{' '}
              (1.5% per-trade risk budget × SL {form.slPct}%) and aim to make{' '}
              <strong style={{ color: 'var(--up)' }}>{fmtCcy(tgtInr / 100 * 1.5)}</strong>{' '}
              per fire. Hitting target ratio {' '}
              <strong>{(Number(form.targetPct) / Number(form.slPct || '1')).toFixed(2)}:1</strong>.
            </div>
          )}
        </div>

        {/* Footer */}
        <div style={{
          padding: '12px 20px', borderTop: '1px solid var(--line)',
          display: 'flex', alignItems: 'center', gap: 12,
          background: 'color-mix(in oklab, var(--paper) 95%, var(--bg))',
        }}>
          <div style={{ flex: 1, fontSize: 11, color: 'var(--mute)' }}>
            {savedAt ? `✓ Saved at ${savedAt}` : 'Changes apply immediately to the next auto-trader tick.'}
          </div>
          <button onClick={onClose} style={{
            padding: '8px 14px', fontSize: 12, fontWeight: 500,
            border: '1px solid var(--line)', background: 'transparent',
            color: 'var(--ink)', borderRadius: 8, cursor: 'pointer',
          }}>Cancel</button>
          <button onClick={onSave} disabled={saving || loading} style={{
            padding: '8px 18px', fontSize: 12, fontWeight: 600,
            border: '2px solid var(--ink)', background: 'var(--accent, #e35b2d)',
            color: 'var(--accent-ink)', borderRadius: 0,
            cursor: saving ? 'wait' : 'pointer',
            opacity: saving || loading ? 0.6 : 1,
          }}>{saving ? 'Saving…' : 'Save'}</button>
        </div>
      </div>
    </div>
  );
}

/** One segment's row: name + SL% / Target% / Lots. Blank inputs show the global
 *  value as a placeholder so "inherits" is obvious at a glance. */
function SegRowFields({ label, row, onSl, onTg, onLots, onArm, onBuf, onFlr, placeholder }: {
  label: string;
  row: SegRow;
  onSl: (e: React.ChangeEvent<HTMLInputElement>) => void;
  onTg: (e: React.ChangeEvent<HTMLInputElement>) => void;
  onLots: (e: React.ChangeEvent<HTMLInputElement>) => void;
  onArm: (e: React.ChangeEvent<HTMLInputElement>) => void;
  onBuf: (e: React.ChangeEvent<HTMLInputElement>) => void;
  onFlr: (e: React.ChangeEvent<HTMLInputElement>) => void;
  placeholder: { sl: string; tg: string; arm: string; buf: string; flr: string };
}) {
  const box: React.CSSProperties = {
    width: '100%', padding: '7px 9px', borderRadius: 8,
    border: '1px solid var(--line)', background: 'var(--card)',
    color: 'var(--ink)', fontSize: 13, fontFamily: 'var(--font-mono)',
  };
  return (
    <>
      <div style={{ fontSize: 12, color: 'var(--ink)', fontWeight: 600 }}>{label}</div>
      <input type="number" min={1} step={0.5} style={box}
        placeholder={placeholder.sl} value={row.slPct} onChange={onSl} />
      <input type="number" min={1} step={0.5} style={box}
        placeholder={placeholder.tg} value={row.targetPct} onChange={onTg} />
      <input type="number" min={1} step={1} style={box}
        placeholder="1" value={row.lots} onChange={onLots} />
      <input type="number" min={1} step={0.5} style={box}
        placeholder={placeholder.arm} value={row.trailActivatePct} onChange={onArm} />
      <input type="number" min={1} step={0.5} style={box}
        placeholder={placeholder.buf} value={row.trailBufferPct} onChange={onBuf} />
      <input type="number" min={1} step={0.5} style={box}
        placeholder={placeholder.flr} value={row.trailFloorPct} onChange={onFlr} />
    </>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div>
      <div style={{
        fontSize: 10, fontWeight: 600, letterSpacing: '0.06em',
        color: 'var(--mute)', textTransform: 'uppercase', marginBottom: 10,
      }}>{title}</div>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
        {children}
      </div>
    </div>
  );
}

interface FieldProps {
  label: string;
  hint: string;
  type?: string;
  min?: number;
  max?: number;
  step?: number;
  placeholder?: string;
  value: string;
  onChange: (e: React.ChangeEvent<HTMLInputElement>) => void;
}

function Toggle({ label, hint, checked, onChange }: {
  label: string; hint: string; checked: boolean; onChange: (v: boolean) => void;
}) {
  return (
    <label style={{ display: 'flex', gap: 10, alignItems: 'flex-start', cursor: 'pointer' }}>
      <input type="checkbox" checked={checked}
        onChange={e => onChange(e.target.checked)}
        style={{ marginTop: 2, accentColor: 'var(--accent)', width: 15, height: 15 }} />
      <span>
        <span style={{ display: 'block', fontSize: 11, color: 'var(--ink-1)', fontWeight: 500 }}>{label}</span>
        <span style={{ display: 'block', fontSize: 10, color: 'var(--mute)', marginTop: 2, lineHeight: 1.4 }}>{hint}</span>
      </span>
    </label>
  );
}

function Field({ label, hint, type = 'text', min, max, step, placeholder, value, onChange }: FieldProps) {
  return (
    <label style={{ display: 'block' }}>
      <div style={{ fontSize: 11, color: 'var(--ink-1)', fontWeight: 500, marginBottom: 4 }}>{label}</div>
      <input
        type={type} min={min} max={max} step={step} placeholder={placeholder}
        value={value} onChange={onChange}
        style={{
          width: '100%', padding: '8px 10px', fontSize: 13,
          border: '1px solid var(--line)', borderRadius: 8,
          background: 'transparent', color: 'var(--ink)',
          fontFamily: 'var(--font-mono, monospace)',
          fontFeatureSettings: '"tnum"',
        }}
      />
      <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 4, lineHeight: 1.4 }}>{hint}</div>
    </label>
  );
}
