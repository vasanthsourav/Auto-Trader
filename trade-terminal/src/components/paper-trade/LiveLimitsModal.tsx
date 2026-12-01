import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';

// Real-money risk limits — the LIVE sleeve's OWN settings, at full parity with
// the paper Goal modal but isolated from it (2026-07-21). Everything here writes
// live_settings via /api/live-sleeve/settings; the paper Goal modal writes the
// paper profile. Risk-envelope + conviction fields are OVERRIDES: blank = inherit
// the paper Goal value, a number pins it for real money. All colors hardcoded
// (not theme vars) — the invisibility trap that blanked the signal queue.

const INK = 'var(--ink)';
const MUTE = 'var(--mute)';
const LINE = 'var(--line)';
const CARD = 'var(--paper-2)';
const GREEN = 'var(--accent)';
const RED = 'var(--down)';
const FIELD_BG = 'var(--paper-3)';

interface LiveSettings {
  enabled: boolean;
  maxOrdersPerDay: number; dayLossCapInr: number; perTradeRiskInr: number;
  maxConsecutiveLosses: number; fixedLots: number;
  dayProfitLockInr: number | null; goalTargetInr: number | null; fundSegment: string;
  requireApproval: boolean;
  enableIndexOptions: boolean; enableStockOptions: boolean; enableMcx: boolean;
  slPct: number | null; targetPct: number | null;
  trailActivatePct: number | null; trailBufferPct: number | null; trailFloorPct: number | null;
  indexThreshold: number | null; stockThreshold: number | null; mcxThreshold: number | null;
  // Per-segment daily trade caps (2026-08-03). null = unlimited for that segment;
  // 0 = that segment is off for the day. The pooled maxOrdersPerDay still applies.
  maxIndexTradesPerDay: number | null;
  maxStockTradesPerDay: number | null;
  maxMcxTradesPerDay: number | null;
}
interface StatusResp { success: boolean; settings?: LiveSettings }
interface SaveResp { success: boolean; settings?: LiveSettings }

type FormState = Record<string, string | boolean>;
const s = (v: unknown) => (v === null || v === undefined ? '' : String(v));

function toForm(x: LiveSettings): FormState {
  return {
    enabled: !!x.enabled,
    requireApproval: !!x.requireApproval,
    enableIndexOptions: !!x.enableIndexOptions,
    enableStockOptions: !!x.enableStockOptions,
    enableMcx: !!x.enableMcx,
    maxOrdersPerDay: s(x.maxOrdersPerDay), perTradeRiskInr: s(x.perTradeRiskInr),
    dayLossCapInr: s(x.dayLossCapInr), dayProfitLockInr: s(x.dayProfitLockInr),
    maxConsecutiveLosses: s(x.maxConsecutiveLosses), fixedLots: s(x.fixedLots),
    goalTargetInr: s(x.goalTargetInr), fundSegment: s(x.fundSegment) || 'EQUITY',
    slPct: s(x.slPct), targetPct: s(x.targetPct),
    trailActivatePct: s(x.trailActivatePct), trailBufferPct: s(x.trailBufferPct),
    trailFloorPct: s(x.trailFloorPct),
    indexThreshold: s(x.indexThreshold), stockThreshold: s(x.stockThreshold),
    mcxThreshold: s(x.mcxThreshold),
    maxIndexTradesPerDay: s(x.maxIndexTradesPerDay),
    maxStockTradesPerDay: s(x.maxStockTradesPerDay),
    maxMcxTradesPerDay: s(x.maxMcxTradesPerDay),
  };
}

export default function LiveLimitsModal({ open, onClose, onSaved }: {
  open: boolean; onClose: () => void; onSaved?: () => void;
}) {
  const [form, setForm] = useState<FormState>({});
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savedAt, setSavedAt] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null); setSavedAt(null); setLoading(true);
    itb.get<StatusResp>('/api/live-sleeve/status')
      .then(r => { if (r.settings) setForm(toForm(r.settings)); })
      .catch(e => setError(e?.message ?? 'Failed to load live settings'))
      .finally(() => setLoading(false));
  }, [open]);

  const txt = (k: string) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm(p => ({ ...p, [k]: e.target.value }));
  const chk = (k: string) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm(p => ({ ...p, [k]: e.target.checked }));
  const sel = (k: string) => (e: React.ChangeEvent<HTMLSelectElement>) =>
    setForm(p => ({ ...p, [k]: e.target.value }));

  const onSave = async () => {
    if (saving) return;
    const orders = Number(form.maxOrdersPerDay);
    if (String(form.maxOrdersPerDay).trim() !== '' && (!Number.isFinite(orders) || orders < 1)) {
      setError('Max real orders / day must be at least 1.'); return;
    }
    setSaving(true); setError(null);
    try {
      const numOrUndef = (k: string) => {
        const v = String(form[k] ?? '').trim();
        return v === '' ? undefined : Number(v);
      };
      // For nullable OVERRIDE fields, an empty box explicitly clears the override
      // (sends null → backend casts to NULL → inherit paper). For hard limits, a
      // blank leaves the stored value untouched (undefined ⇒ not sent).
      const nullable = (k: string) => {
        const v = String(form[k] ?? '').trim();
        return v === '' ? null : Number(v);
      };
      const payload: Record<string, unknown> = {
        enabled: !!form.enabled,
        requireApproval: !!form.requireApproval,
        enableIndexOptions: !!form.enableIndexOptions,
        enableStockOptions: !!form.enableStockOptions,
        enableMcx: !!form.enableMcx,
        fundSegment: form.fundSegment || 'EQUITY',
        // nullable overrides + optional caps
        dayProfitLockInr: nullable('dayProfitLockInr'),
        goalTargetInr: nullable('goalTargetInr'),
        slPct: nullable('slPct'), targetPct: nullable('targetPct'),
        trailActivatePct: nullable('trailActivatePct'),
        trailBufferPct: nullable('trailBufferPct'),
        trailFloorPct: nullable('trailFloorPct'),
        indexThreshold: nullable('indexThreshold'),
        stockThreshold: nullable('stockThreshold'),
        mcxThreshold: nullable('mcxThreshold'),
        // Blank clears the cap (null ⇒ unlimited). 0 is meaningful and kept —
        // it turns that segment off for the day, which is NOT the same thing.
        maxIndexTradesPerDay: nullable('maxIndexTradesPerDay'),
        maxStockTradesPerDay: nullable('maxStockTradesPerDay'),
        maxMcxTradesPerDay: nullable('maxMcxTradesPerDay'),
      };
      for (const k of ['maxOrdersPerDay', 'perTradeRiskInr', 'dayLossCapInr',
        'maxConsecutiveLosses', 'fixedLots']) {
        const v = numOrUndef(k);
        if (v !== undefined) payload[k] = v;
      }
      const r = await itb.post<SaveResp>('/api/live-sleeve/settings', payload);
      if (r.settings) setForm(toForm(r.settings));
      setSavedAt(new Date().toLocaleTimeString());
      onSaved?.();
      setTimeout(() => onClose(), 700);
    } catch (e: any) {
      setError(e?.message ?? 'Save failed');
    } finally {
      setSaving(false);
    }
  };

  if (!open) return null;

  const box: React.CSSProperties = {
    width: '100%', padding: '8px 10px', borderRadius: 9, boxSizing: 'border-box',
    border: `1px solid ${LINE}`, background: FIELD_BG, color: INK,
    fontSize: 14, fontVariantNumeric: 'tabular-nums',
  };

  return (
    <div onClick={onClose} style={{
      position: 'fixed', inset: 0, zIndex: 1000, background: 'rgba(0,0,0,0.45)',
      display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24,
    }}>
      <div onClick={e => e.stopPropagation()} style={{
        background: CARD, borderRadius: 16, width: 'min(620px, 100%)', maxHeight: '90vh',
        display: 'flex', flexDirection: 'column', overflow: 'hidden',
        boxShadow: '0 20px 60px rgba(0,0,0,0.25)',
      }}>
        {/* Header */}
        <div style={{ padding: '16px 20px', borderBottom: `1px solid ${LINE}`,
          display: 'flex', alignItems: 'center', gap: 12 }}>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 16, fontWeight: 700, color: INK, display: 'flex', alignItems: 'center', gap: 8 }}>
              Real-money limits
              <span style={{ fontSize: 10, fontWeight: 700, color: RED, background: 'color-mix(in srgb, var(--down) 12%, transparent)',
                padding: '2px 7px', borderRadius: 6 }}>LIVE · REAL ₹</span>
            </div>
            <div style={{ fontSize: 12, color: MUTE, marginTop: 3 }}>
              Governs the <strong>real-money</strong> sleeve only — fully separate from your
              paper Goal settings. The live engine reads these every tick.
            </div>
          </div>
          <button onClick={onClose} aria-label="Close" style={{ background: 'transparent',
            border: 'none', cursor: 'pointer', fontSize: 20, color: MUTE, padding: 4 }}>×</button>
        </div>

        {/* Body */}
        <div style={{ padding: 20, overflowY: 'auto', display: 'grid', gap: 18 }}>
          {loading && <div style={{ fontSize: 12, color: MUTE }}>Loading live settings…</div>}
          {error && (
            <div style={{ fontSize: 12.5, color: RED, padding: 10,
              background: 'color-mix(in srgb, var(--down) 8%, transparent)', borderRadius: 8 }}>{error}</div>
          )}

          {/* Kill switch */}
          <Toggle label={`Live trading ${form.enabled ? 'ENABLED' : 'disabled'}`}
            hint="Master kill switch. Real orders fire only while this is on."
            checked={!!form.enabled} onChange={chk('enabled')} big />

          {/* Segments */}
          <Section title="Segments traded with real money">
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10 }}>
              <Toggle label="Index options" checked={!!form.enableIndexOptions} onChange={chk('enableIndexOptions')} />
              <Toggle label="Stock options" checked={!!form.enableStockOptions} onChange={chk('enableStockOptions')} />
              <Toggle label="MCX commodities" checked={!!form.enableMcx} onChange={chk('enableMcx')} />
            </div>
          </Section>

          {/* Per-segment daily caps (2026-08-03). The pooled cap above is a
              single budget, so whichever segment fires first can consume the
              whole day — on a trending morning index took every slot. These
              carve it up. Blank = no limit for that segment; 0 = off today. */}
          <Section title="Daily trades per segment">
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 14 }}>
              <Field label="Index / day" hint="Blank = no limit. 0 = index off today."
                value={s(form.maxIndexTradesPerDay)} onChange={txt('maxIndexTradesPerDay')}
                min={0} step={1} box={box} placeholder="no limit" />
              <Field label="Stock / day" hint="Blank = no limit. 0 = stock off today."
                value={s(form.maxStockTradesPerDay)} onChange={txt('maxStockTradesPerDay')}
                min={0} step={1} box={box} placeholder="no limit" />
              <Field label="MCX / day" hint="Blank = no limit. 0 = MCX off today."
                value={s(form.maxMcxTradesPerDay)} onChange={txt('maxMcxTradesPerDay')}
                min={0} step={1} box={box} placeholder="no limit" />
            </div>
            <div style={{ fontSize: 11, color: MUTE, marginTop: 8, lineHeight: 1.5 }}>
              Checked <b>in addition</b> to the pooled cap above — the pooled number stays the
              hard ceiling. Live segment P&amp;L to date: index <b>+₹9,050</b> (55.6% win),
              stock <b>−₹24,619</b> (35.4%), MCX <b>−₹27,213</b> (35.8%).
            </div>
          </Section>

          {/* Hard limits */}
          <Section title="Order & loss limits">
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14 }}>
              <Field label="Max real orders / day" hint="Hard cap on real fires per session (live cap, not the paper one)."
                value={s(form.maxOrdersPerDay)} onChange={txt('maxOrdersPerDay')} min={1} step={1} box={box} />
              <Field label="Per-trade risk (₹)" hint="Max ₹ risked on one real trade (drives size)."
                value={s(form.perTradeRiskInr)} onChange={txt('perTradeRiskInr')} min={0} step={100} box={box} />
              <Field label="Day-loss cap (₹)" hint="Real P&L floor — halts new entries when hit."
                value={s(form.dayLossCapInr)} onChange={txt('dayLossCapInr')} min={0} step={100} box={box} />
              <Field label="Day-profit lock (₹)" hint="Bank-and-stop once real profit hits this. Blank = off."
                value={s(form.dayProfitLockInr)} onChange={txt('dayProfitLockInr')} min={0} step={100} box={box} placeholder="off" />
              <Field label="Consecutive-loss breaker" hint="Halt after N real losses in a row. 0 = off."
                value={s(form.maxConsecutiveLosses)} onChange={txt('maxConsecutiveLosses')} min={0} step={1} box={box} />
              <Field label="Fixed lots / trade" hint="Buy exactly N lots. 0 = size by per-trade risk."
                value={s(form.fixedLots)} onChange={txt('fixedLots')} min={0} step={1} box={box} />
            </div>
          </Section>

          {/* Risk envelope — OVERRIDES */}
          <Section title="Stop / target / trailing — blank = inherit paper Goal">
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12 }}>
              <Field label="Stop-loss %" hint="Below entry" value={s(form.slPct)} onChange={txt('slPct')} min={0} step={1} box={box} placeholder="inherit" />
              <Field label="Target %" hint="Above entry" value={s(form.targetPct)} onChange={txt('targetPct')} min={0} step={1} box={box} placeholder="inherit" />
              <Field label="Trail arm %" hint="Trail switches on" value={s(form.trailActivatePct)} onChange={txt('trailActivatePct')} min={0} step={1} box={box} placeholder="inherit" />
              <Field label="Trail buffer %" hint="Below peak" value={s(form.trailBufferPct)} onChange={txt('trailBufferPct')} min={0} step={1} box={box} placeholder="inherit" />
              <Field label="Trail floor %" hint="Min locked profit" value={s(form.trailFloorPct)} onChange={txt('trailFloorPct')} min={0} step={1} box={box} placeholder="inherit" />
            </div>
          </Section>

          {/* Conviction bars — OVERRIDES */}
          <Section title="Conviction thresholds — blank = inherit paper Goal">
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12 }}>
              <Field label="Index %" hint="Min conviction" value={s(form.indexThreshold)} onChange={txt('indexThreshold')} min={0} max={100} step={1} box={box} placeholder="inherit" />
              <Field label="Stock %" hint="Min conviction" value={s(form.stockThreshold)} onChange={txt('stockThreshold')} min={0} max={100} step={1} box={box} placeholder="inherit" />
              <Field label="MCX %" hint="Min conviction" value={s(form.mcxThreshold)} onChange={txt('mcxThreshold')} min={0} max={100} step={1} box={box} placeholder="inherit" />
            </div>
          </Section>

          {/* Goal + account */}
          <Section title="Live goal & account">
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14 }}>
              <Field label="Live goal target (₹)" hint="Separate real-money goal. Blank = none."
                value={s(form.goalTargetInr)} onChange={txt('goalTargetInr')} min={0} step={1000} box={box} placeholder="none" />
              <div>
                <div style={{ fontSize: 12.5, fontWeight: 600, color: INK, marginBottom: 5 }}>Fund segment</div>
                <select value={s(form.fundSegment) || 'EQUITY'} onChange={sel('fundSegment')} style={box}>
                  <option value="EQUITY">EQUITY</option>
                  <option value="DERIVATIVES">DERIVATIVES</option>
                  <option value="COMMODITY">COMMODITY</option>
                </select>
                <div style={{ fontSize: 10.5, color: MUTE, marginTop: 4 }}>Which balance the margin check reads.</div>
              </div>
            </div>
            <div style={{ marginTop: 12 }}>
              <Toggle label="Require phone approval for each real order"
                hint="Every real order waits for you to approve it via magic-link before firing."
                checked={!!form.requireApproval} onChange={chk('requireApproval')} />
            </div>
          </Section>
        </div>

        {/* Footer */}
        <div style={{ padding: '12px 20px', borderTop: `1px solid ${LINE}`,
          display: 'flex', alignItems: 'center', gap: 12, background: FIELD_BG }}>
          <div style={{ flex: 1, fontSize: 11.5, color: savedAt ? GREEN : MUTE }}>
            {savedAt ? `✓ Saved at ${savedAt}` : 'Applies to the next live auto-trader tick.'}
          </div>
          <button onClick={onClose} style={{ padding: '8px 14px', fontSize: 12, fontWeight: 500,
            border: `1px solid ${LINE}`, background: 'transparent', color: INK, borderRadius: 8, cursor: 'pointer' }}>
            Cancel
          </button>
          <button onClick={onSave} disabled={saving || loading} style={{ padding: '8px 18px', fontSize: 12,
            fontWeight: 700, border: 'none', background: GREEN, color: 'var(--paper-2)', borderRadius: 8,
            cursor: saving ? 'wait' : 'pointer', opacity: saving || loading ? 0.6 : 1 }}>
            {saving ? 'Saving…' : 'Save live limits'}
          </button>
        </div>
      </div>
    </div>
  );
}

function Field({ label, hint, value, onChange, min, max, step, box, placeholder }: {
  label: string; hint: string; value: string;
  onChange: (e: React.ChangeEvent<HTMLInputElement>) => void;
  min?: number; max?: number; step?: number; box: React.CSSProperties; placeholder?: string;
}) {
  return (
    <div>
      <div style={{ fontSize: 12, fontWeight: 600, color: INK, marginBottom: 5 }}>{label}</div>
      <input type="number" min={min} max={max} step={step} value={value} onChange={onChange}
        placeholder={placeholder} style={box} />
      <div style={{ fontSize: 10, color: MUTE, marginTop: 3, lineHeight: 1.3 }}>{hint}</div>
    </div>
  );
}

function Toggle({ label, hint, checked, onChange, big }: {
  label: string; hint?: string; checked: boolean;
  onChange: (e: React.ChangeEvent<HTMLInputElement>) => void; big?: boolean;
}) {
  return (
    <label style={{ display: 'flex', alignItems: 'center', gap: 9, cursor: 'pointer',
      padding: big ? '11px 13px' : '9px 11px', border: `1px solid ${LINE}`, borderRadius: 10,
      background: checked ? 'color-mix(in srgb, var(--accent) 7%, transparent)' : FIELD_BG }}>
      <input type="checkbox" checked={checked} onChange={onChange}
        style={{ width: big ? 18 : 16, height: big ? 18 : 16, accentColor: GREEN }} />
      <div style={{ flex: 1 }}>
        <div style={{ fontSize: big ? 13.5 : 12.5, fontWeight: big ? 700 : 600, color: INK }}>{label}</div>
        {hint && <div style={{ fontSize: 11, color: MUTE, marginTop: 1 }}>{hint}</div>}
      </div>
      <span style={{ fontSize: 10.5, fontWeight: 700, color: checked ? GREEN : MUTE }}>{checked ? 'ON' : 'OFF'}</span>
    </label>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div>
      <div style={{ fontSize: 10, fontWeight: 700, letterSpacing: '0.06em', color: MUTE,
        textTransform: 'uppercase', marginBottom: 10 }}>{title}</div>
      {children}
    </div>
  );
}
