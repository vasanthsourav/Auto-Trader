// Per-account goal & risk settings, editable from the admin portal (2026-08-04).
//
// Pick an account, edit, save. Only fields the backend allowlists are sent —
// `enabled` is deliberately NOT among them, so a routine settings save can never
// arm or disarm live trading as a side effect of a stale form field. The kill
// switch lives on the Accounts tab, where stopping an account holding positions
// asks for confirmation.
//
// Blank clears a nullable override (goal, profit-lock, per-segment caps, the
// risk/threshold overrides) — the backend casts empty to NULL, which means
// "inherit". That distinction matters: 0 is a real value on the per-segment caps
// (segment off for the day) and is preserved, whereas blank means no limit.

import { useCallback, useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';

interface Settings { [k: string]: unknown }
interface Resp { success: boolean; uid: string; settings: Settings; editable?: string[] }
interface SaveResp { success: boolean; changed?: string[]; ignored?: string[]; settings?: Settings }
interface AccountsResp { accounts: { uid: string }[] }

type Field = { key: string; label: string; hint: string; kind: 'num' | 'bool' };

const GROUPS: { title: string; fields: Field[] }[] = [
  {
    title: 'Goal & loss limits',
    fields: [
      { key: 'goalTargetInr', label: 'Goal target (₹)', hint: 'Live goal for this account. Blank = none.', kind: 'num' },
      { key: 'dayLossCapInr', label: 'Day-loss cap (₹)', hint: 'Halts new entries once real losses reach this.', kind: 'num' },
      { key: 'dayProfitLockInr', label: 'Day-profit lock (₹)', hint: 'Bank and stop at this profit. Blank = off.', kind: 'num' },
      { key: 'maxConsecutiveLosses', label: 'Consecutive-loss breaker', hint: 'Halt after N losses in a row. 0 = off.', kind: 'num' },
    ],
  },
  {
    title: 'Sizing & daily caps',
    fields: [
      { key: 'perTradeRiskInr', label: 'Per-trade risk (₹)', hint: 'Max ₹ risked on one real trade.', kind: 'num' },
      { key: 'fixedLots', label: 'Fixed lots / trade', hint: '0 = size by per-trade risk.', kind: 'num' },
      { key: 'maxOrdersPerDay', label: 'Pooled trades / day', hint: 'Hard ceiling across all segments.', kind: 'num' },
      { key: 'maxIndexTradesPerDay', label: 'Index / day', hint: 'Blank = no limit. 0 = off today.', kind: 'num' },
      { key: 'maxStockTradesPerDay', label: 'Stock / day', hint: 'Blank = no limit. 0 = off today.', kind: 'num' },
      { key: 'maxMcxTradesPerDay', label: 'MCX / day', hint: 'Blank = no limit. 0 = off today.', kind: 'num' },
    ],
  },
  {
    title: 'Segments',
    fields: [
      { key: 'enableIndexOptions', label: 'Index options', hint: 'Allow real index trades.', kind: 'bool' },
      { key: 'enableStockOptions', label: 'Stock options', hint: 'Allow real stock trades.', kind: 'bool' },
      { key: 'enableMcx', label: 'MCX commodities', hint: 'Allow real MCX trades.', kind: 'bool' },
      { key: 'requireApproval', label: 'Phone approval', hint: 'Every real order waits for approval.', kind: 'bool' },
    ],
  },
  {
    title: 'Exit envelope (blank = inherit paper profile)',
    fields: [
      { key: 'slPct', label: 'Stop-loss %', hint: 'Premium % below entry.', kind: 'num' },
      { key: 'targetPct', label: 'Target %', hint: 'Premium % above entry.', kind: 'num' },
      { key: 'trailActivatePct', label: 'Trail arms at %', hint: 'Gain % that activates trailing.', kind: 'num' },
      { key: 'trailFloorPct', label: 'Trail floor %', hint: 'Minimum locked once armed. Must be BELOW the arm %.', kind: 'num' },
      { key: 'trailBufferPct', label: 'Trail buffer %', hint: 'How far the stop trails behind price.', kind: 'num' },
    ],
  },
  {
    title: 'Conviction bars (blank = inherit)',
    fields: [
      { key: 'indexThreshold', label: 'Index %', hint: 'Minimum conviction to fire index.', kind: 'num' },
      { key: 'stockThreshold', label: 'Stock %', hint: 'Minimum conviction to fire stock.', kind: 'num' },
      { key: 'mcxThreshold', label: 'MCX %', hint: 'Minimum conviction to fire MCX.', kind: 'num' },
    ],
  },
];

const str = (v: unknown) => (v === null || v === undefined ? '' : String(v));

export default function AdminSettings({ token }: { token: string }) {
  const [uids, setUids] = useState<string[]>([]);
  const [target, setTarget] = useState('');
  const [form, setForm] = useState<Record<string, string | boolean>>({});
  const [orig, setOrig] = useState<Record<string, string | boolean>>({});
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    itb.get<AccountsResp>(`/api/admin/accounts?deep=false&adminToken=${encodeURIComponent(token)}`)
      .then((r) => {
        const list = (r.accounts || []).map((a) => a.uid);
        setUids(list);
        if (list.length && !target) setTarget(list[0]);
      })
      .catch((e) => setErr(String((e as { message?: string })?.message || e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  const load = useCallback(async (t: string) => {
    if (!t) return;
    setErr(null); setMsg(null);
    try {
      const r = await itb.get<Resp>(
        `/api/admin/settings?target=${encodeURIComponent(t)}&adminToken=${encodeURIComponent(token)}`);
      const f: Record<string, string | boolean> = {};
      for (const g of GROUPS) for (const fl of g.fields) {
        f[fl.key] = fl.kind === 'bool' ? !!r.settings[fl.key] : str(r.settings[fl.key]);
      }
      setForm(f); setOrig(f);
    } catch (e: unknown) {
      setErr(String((e as { message?: string })?.message || e));
    }
  }, [token]);

  useEffect(() => { load(target); }, [target, load]);

  // Only what actually changed is sent — a full-form PUT would rewrite fields
  // the operator never touched, which is how an unrelated override gets clobbered.
  const dirty = Object.keys(form).filter((k) => form[k] !== orig[k]);

  const save = async () => {
    if (!dirty.length) return;
    setBusy(true); setMsg(null); setErr(null);
    try {
      const patch: Record<string, unknown> = {};
      for (const k of dirty) {
        const v = form[k];
        if (typeof v === 'boolean') patch[k] = v;
        else patch[k] = String(v).trim() === '' ? null : Number(v);
      }
      const r = await itb.post<SaveResp>('/api/admin/settings',
        { adminToken: token, target, settings: patch });
      setMsg(`Saved ${(r.changed || []).length} field(s) on ${target}`
        + ((r.ignored || []).length ? ` · ignored ${r.ignored!.join(', ')}` : ''));
      await load(target);
    } catch (e: unknown) {
      setErr(String((e as { message?: string })?.message || e));
    } finally { setBusy(false); }
  };

  return (
    <div>
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginBottom: 16 }}>
        <label style={{ fontSize: 11, textTransform: 'uppercase', letterSpacing: '.05em', color: 'var(--mute)' }}>
          Account
        </label>
        <select value={target} onChange={(e) => setTarget(e.target.value)}
          style={{ font: 'inherit', fontSize: 13, padding: '7px 10px', borderRadius: 8,
                   border: '1px solid var(--line)', background: 'var(--card)', color: 'var(--ink)' }}>
          {uids.map((u) => <option key={u} value={u}>{u}</option>)}
        </select>
        <span style={{ fontSize: 11.5, color: dirty.length ? 'var(--down)' : 'var(--mute)' }}>
          {dirty.length ? `${dirty.length} unsaved change(s)` : 'no changes'}
        </span>
        <button onClick={save} disabled={busy || !dirty.length}
          style={{ marginLeft: 'auto', font: 'inherit', fontSize: 12.5, fontWeight: 700,
                   padding: '7px 16px', borderRadius: 8, color: '#fff',
                   cursor: dirty.length ? 'pointer' : 'not-allowed',
                   background: dirty.length ? 'var(--up)' : 'var(--mute)',
                   border: `1px solid ${dirty.length ? 'var(--up)' : 'var(--mute)'}`,
                   opacity: dirty.length ? 1 : .55 }}>
          {busy ? 'Saving…' : 'Save changes'}
        </button>
      </div>

      {msg && <Banner tone="ok">{msg}</Banner>}
      {err && <Banner tone="bad">{err}</Banner>}

      <div style={{ fontSize: 11.5, color: 'var(--mute)', marginBottom: 14, lineHeight: 1.6 }}>
        Live trading on/off is <b>not</b> here — it is on the Accounts tab, so a settings
        save can never arm or stop an account as a side effect. Blank clears an override
        (inherit); <b>0</b> is a real value on the per-segment caps and means that segment
        is off for the day.
      </div>

      <div style={{ display: 'grid', gap: 14 }}>
        {GROUPS.map((g) => (
          <div key={g.title} style={{
            borderRadius: 12, border: '1px solid var(--line)', background: 'var(--card)',
          }}>
            <div style={{ padding: '11px 15px', borderBottom: '1px solid var(--line)',
                          fontSize: 11, fontWeight: 700, letterSpacing: '.05em',
                          textTransform: 'uppercase', color: 'var(--mute)' }}>
              {g.title}
            </div>
            <div style={{ padding: 15, display: 'grid',
                          gridTemplateColumns: 'repeat(auto-fit,minmax(220px,1fr))', gap: 14 }}>
              {g.fields.map((f) => (
                <div key={f.key}>
                  <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 3 }}>{f.label}</div>
                  {f.kind === 'bool' ? (
                    <button onClick={() => setForm((s) => ({ ...s, [f.key]: !s[f.key] }))}
                      style={{
                        font: 'inherit', fontSize: 11.5, fontWeight: 700, cursor: 'pointer',
                        padding: '5px 12px', borderRadius: 999,
                        color: form[f.key] ? 'var(--up)' : 'var(--mute)',
                        background: `color-mix(in oklab, ${form[f.key] ? 'var(--up)' : 'var(--mute)'} 12%, transparent)`,
                        border: `1px solid color-mix(in oklab, ${form[f.key] ? 'var(--up)' : 'var(--mute)'} 30%, transparent)`,
                      }}>
                      {form[f.key] ? 'ON' : 'OFF'}
                    </button>
                  ) : (
                    <input type="number" value={String(form[f.key] ?? '')} placeholder="inherit"
                      onChange={(e) => setForm((s) => ({ ...s, [f.key]: e.target.value }))}
                      style={{
                        width: '100%', font: 'inherit', fontSize: 12.5, padding: '6px 9px',
                        borderRadius: 7, fontVariantNumeric: 'tabular-nums',
                        border: `1px solid ${form[f.key] !== orig[f.key] ? 'var(--down)' : 'var(--line)'}`,
                        background: 'var(--paper-2)', color: 'var(--ink)',
                      }} />
                  )}
                  <div style={{ fontSize: 10.5, color: 'var(--mute)', marginTop: 3, lineHeight: 1.45 }}>
                    {f.hint}
                  </div>
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function Banner({ children, tone }: { children: React.ReactNode; tone: 'ok' | 'bad' }) {
  const c = tone === 'bad' ? 'var(--down)' : 'var(--up)';
  return (
    <div style={{
      fontSize: 12, padding: '9px 12px', borderRadius: 8, marginBottom: 12, color: 'var(--ink)',
      background: `color-mix(in oklab, ${c} 8%, transparent)`,
      border: `1px solid color-mix(in oklab, ${c} 28%, transparent)`,
    }}>{children}</div>
  );
}
