// StrategyStudioModal — create your own strategy, edit it, and watch it
// EARN its way to live. Plain-language throughout: the shadow-first rule
// is the product's core safety promise and is explained wherever it acts.

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';

interface Template {
  id: string; name: string; description: string;
  defaults: Record<string, unknown>;
}
interface StrategyRow {
  id: number; name: string; description?: string; type: string;
  segment?: string; status: string;
}
interface PromoteResp {
  ok: boolean; proven?: boolean; samples?: number; winRate?: number;
  needSamples?: number; needWinRate?: number; reason?: string;
}

export default function StrategyStudioModal({ open, onClose, onChanged }: {
  open: boolean; onClose: () => void; onChanged?: () => void;
}) {
  const [templates, setTemplates] = useState<Template[]>([]);
  const [mine, setMine] = useState<StrategyRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // Create form
  const [tplId, setTplId] = useState('');
  const [name, setName] = useState('');
  const [params, setParams] = useState('');
  const [busy, setBusy] = useState(false);
  // Natural-language create
  const [nl, setNl] = useState('');
  const [nlBusy, setNlBusy] = useState(false);

  const load = () => {
    Promise.all([
      itb.get<{ templates: Template[] }>('/api/strategies/templates'),
      itb.get<{ strategies: StrategyRow[] }>('/api/strategies'),
    ]).then(([t, s]) => {
      setTemplates(t.templates ?? []);
      setMine((s.strategies ?? []).filter(x => x.type !== 'agentic'));
    }).catch(e => setError(e?.message ?? 'Failed to load'));
  };
  useEffect(() => { if (open) { setError(null); setNotice(null); load(); } }, [open]);

  const pickTpl = (t: Template) => {
    setTplId(t.id);
    setName(t.name);
    setParams(JSON.stringify(t.defaults, null, 2));
  };

  const createNL = async () => {
    if (nlBusy || !nl.trim()) return;
    setNlBusy(true); setError(null); setNotice(null);
    try {
      const r = await itb.post<{ success: boolean; strategy?: { name?: string }; interpreted?: { template?: string } }>(
        '/api/strategies/from-language', { prompt: nl.trim() });
      if (r.success) {
        setNotice(`Created "${r.strategy?.name}" from your description (${r.interpreted?.template}) — it starts in PRACTICE/shadow mode and earns real capital only after it proves itself.`);
        setNl('');
        load(); onChanged?.();
      }
    } catch (e: any) {
      setError(e?.message ?? 'Could not turn that into a strategy — try naming an indicator, target and stop.');
    } finally {
      setNlBusy(false);
    }
  };

  const create = async () => {
    if (busy || !tplId || !name.trim()) return;
    setBusy(true); setError(null); setNotice(null);
    try {
      let parsed: Record<string, unknown> = {};
      try { parsed = params.trim() ? JSON.parse(params) : {}; }
      catch { throw new Error('Settings must be valid JSON — fix the highlighted text.'); }
      await itb.post('/api/strategies/from-template', {
        template_id: tplId, name: name.trim(), params: parsed,
      });
      setNotice(`"${name.trim()}" created — it starts in PRACTICE mode: it will trade on paper-shadow and earn real capital only after proving itself.`);
      setTplId(''); setName(''); setParams('');
      load(); onChanged?.();
    } catch (e: any) {
      setError(e?.message ?? 'Create failed');
    } finally { setBusy(false); }
  };

  const promote = async (s: StrategyRow) => {
    setError(null); setNotice(null);
    try {
      const r = await itb.post<PromoteResp>(`/api/strategies/${s.id}/promote`);
      if (r.ok) {
        setNotice(`"${s.name}" is now trading your main practice corpus — it proved ${r.winRate}% wins over ${r.samples} shadow trades.`);
        load(); onChanged?.();
      } else {
        setNotice(`"${s.name}" isn't ready yet: ${r.reason}`);
      }
    } catch (e: any) { setError(e?.message ?? 'Promote failed'); }
  };

  const pause = async (s: StrategyRow, resume: boolean) => {
    try {
      await itb.post(`/api/strategies/${s.id}/${resume ? 'resume' : 'pause'}`);
      load(); onChanged?.();
    } catch (e: any) { setError(e?.message ?? 'Failed'); }
  };

  if (!open) return null;

  const chip = (status: string) => {
    const map: Record<string, { c: string; label: string; title: string }> = {
      shadow: { c: 'var(--warn)', label: 'PRACTICE', title: 'Trading on paper-shadow — earning its record, no capital yet.' },
      active: { c: 'var(--up)', label: 'RUNNING', title: 'Live in the engine (paper account).' },
      paused: { c: 'var(--mute)', label: 'PAUSED', title: 'Not taking new trades; open positions still managed.' },
      stopped: { c: 'var(--down)', label: 'STOPPED', title: 'Retired.' },
    };
    const m = map[status] ?? map.paused;
    return <span title={m.title} style={{ fontSize: 9, fontWeight: 700, letterSpacing: '0.06em', color: m.c, border: `1px solid ${m.c}`, borderRadius: 99, padding: '2px 8px' }}>{m.label}</span>;
  };

  return (
    <div onClick={onClose} style={{ position: 'fixed', inset: 0, zIndex: 1000, background: 'rgba(0,0,0,0.45)', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24 }}>
      <div onClick={e => e.stopPropagation()} style={{ background: 'var(--paper)', borderRadius: 16, width: 'min(760px, 100%)', maxHeight: '90vh', display: 'flex', flexDirection: 'column', overflow: 'hidden', boxShadow: 'var(--shadow-modal)' }}>
        <div style={{ padding: '16px 20px', borderBottom: '1px solid var(--line)', display: 'flex', alignItems: 'center' }}>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 16, fontWeight: 600, color: 'var(--ink)' }}>Strategy Studio</div>
            <div style={{ fontSize: 12, color: 'var(--mute)', marginTop: 2 }}>
              Build your own strategy. Every new or edited strategy practices on
              paper-shadow first and earns real capital only after it proves itself —
              that rule protects you from untested ideas (including ours).
            </div>
          </div>
          <button onClick={onClose} aria-label="Close" style={{ background: 'none', border: 'none', cursor: 'pointer', fontSize: 20, color: 'var(--mute)' }}>×</button>
        </div>

        <div style={{ padding: 20, overflowY: 'auto', display: 'grid', gap: 16 }}>
          {error && <div style={{ fontSize: 12, color: 'var(--down)', padding: 10, borderRadius: 8, background: 'color-mix(in oklab, var(--down) 8%, var(--paper))' }}>{error}</div>}
          {notice && <div style={{ fontSize: 12, color: 'var(--info)', padding: 10, borderRadius: 8, background: 'color-mix(in oklab, var(--info) 8%, var(--paper))' }}>{notice}</div>}

          {/* Your strategies */}
          <div>
            <SectionTitle>Your strategies</SectionTitle>
            {mine.length === 0 && (
              <div style={{ fontSize: 12, color: 'var(--mute)' }}>
                None yet — pick a starting point below. You don't need to code anything.
              </div>
            )}
            {mine.map(s => (
              <div key={s.id} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '10px 0', borderBottom: '1px solid var(--line)' }}>
                <div style={{ flex: 1 }}>
                  <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink)' }}>{s.name}</div>
                  <div style={{ fontSize: 11, color: 'var(--mute)' }}>{s.description || s.type}</div>
                </div>
                {chip(s.status)}
                {s.status === 'shadow' && (
                  <button onClick={() => promote(s)} style={btn('var(--accent)')}
                    title="Checks the practice record; goes live only if it proved itself.">
                    Check &amp; go live
                  </button>
                )}
                {s.status === 'active' && (
                  <button onClick={() => pause(s, false)} style={btn('var(--mute)')}>Pause</button>
                )}
                {s.status === 'paused' && (
                  <button onClick={() => pause(s, true)} style={btn('var(--up)')}>Resume</button>
                )}
              </div>
            ))}
          </div>

          {/* Create new */}
          <div>
            <SectionTitle>Create a new strategy</SectionTitle>

            {/* Natural-language builder */}
            <div style={{ padding: 12, borderRadius: 11, marginBottom: 14,
              background: 'linear-gradient(160deg, color-mix(in srgb, var(--accent) 7%, transparent), color-mix(in srgb, var(--accent) 2%, transparent))',
              border: '1px solid color-mix(in srgb, var(--accent) 22%, transparent)' }}>
              <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 2 }}>🪄 Describe it in plain English</div>
              <div style={{ fontSize: 10.5, color: 'var(--mute)', marginBottom: 8 }}>
                e.g. <i>“Buy NIFTY CE when RSI drops below 30, 20% target, 10% stop”</i> — AI turns it into a real strategy.
              </div>
              <textarea value={nl} onChange={e => setNl(e.target.value)} rows={2}
                placeholder="Buy NIFTY CE when RSI below 30, 20% target, 10% stop"
                style={{ ...inp(), resize: 'vertical', fontSize: 12.5 }} />
              <button onClick={createNL} disabled={nlBusy || !nl.trim()} style={{
                marginTop: 8, padding: '8px 18px', fontSize: 12, fontWeight: 700, border: 'none',
                borderRadius: 8, cursor: nlBusy || !nl.trim() ? 'not-allowed' : 'pointer',
                background: 'var(--accent)', color: 'var(--paper-2)', opacity: nlBusy || !nl.trim() ? 0.6 : 1 }}>
                {nlBusy ? 'Creating…' : 'Create with AI →'}
              </button>
            </div>

            <div style={{ fontSize: 11, color: 'var(--mute)', marginBottom: 8 }}>
              …or start from a proven pattern, give it a name, and tweak the numbers.
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: 8 }}>
              {templates.map(t => (
                <button key={t.id} onClick={() => pickTpl(t)} style={{
                  textAlign: 'left', padding: 12, borderRadius: 10, cursor: 'pointer',
                  border: `1px solid ${tplId === t.id ? 'var(--accent)' : 'var(--line)'}`,
                  background: tplId === t.id ? 'var(--accent-tint)' : 'var(--card)',
                }}>
                  <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--ink)' }}>{t.name}</div>
                  <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 4, lineHeight: 1.4 }}>{t.description}</div>
                </button>
              ))}
            </div>
            {tplId && (
              <div style={{ display: 'grid', gap: 8, marginTop: 12 }}>
                <label>
                  <div style={{ fontSize: 11, fontWeight: 500, color: 'var(--ink)' }}>Strategy name</div>
                  <input value={name} onChange={e => setName(e.target.value)}
                    style={inp()} placeholder="My NIFTY morning cross" />
                </label>
                <label>
                  <div style={{ fontSize: 11, fontWeight: 500, color: 'var(--ink)' }}>Settings</div>
                  <textarea value={params} onChange={e => setParams(e.target.value)} rows={7}
                    style={{ ...inp(), fontFamily: 'var(--font-mono)', fontSize: 12, resize: 'vertical' }} />
                  <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 3 }}>
                    The numbers behind the pattern — e.g. which index, how fast the
                    averages, where the stop sits. The defaults are sensible; change
                    only what you understand.
                  </div>
                </label>
                <div>
                  <button onClick={create} disabled={busy || !name.trim()} style={{
                    padding: '8px 18px', fontSize: 12, fontWeight: 600, border: 'none',
                    background: 'var(--accent)', color: 'var(--accent-ink)', borderRadius: 8,
                    cursor: busy ? 'wait' : 'pointer', opacity: busy || !name.trim() ? 0.6 : 1,
                  }}>{busy ? 'Creating…' : 'Create (starts in practice mode)'}</button>
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

function SectionTitle({ children }: { children: React.ReactNode }) {
  return <div style={{ fontSize: 10, fontWeight: 600, letterSpacing: '0.06em', textTransform: 'uppercase', color: 'var(--mute)', marginBottom: 8 }}>{children}</div>;
}
function btn(color: string): React.CSSProperties {
  return { fontSize: 11, fontWeight: 600, color, border: `1px solid ${color}`,
           background: 'transparent', borderRadius: 8, padding: '5px 10px', cursor: 'pointer' };
}
function inp(): React.CSSProperties {
  return { width: '100%', marginTop: 3, padding: '8px 10px', fontSize: 13,
           border: '1px solid var(--line)', borderRadius: 8,
           background: 'transparent', color: 'var(--ink)' };
}
