// AccountSettingsModal — membership, broker connection, AI model.
// Written for BOTH audiences: every section leads with a plain-language
// sentence about what it does for the user's money, with the technical
// detail one line below in muted text. A non-technical subscriber should
// never meet a term like "base URL" without an example next to it.

import { useEffect, useState } from 'react';
import { itb, getReferral, type ReferralStats } from '../../lib/itbApi';

interface SubResp {
  active: boolean; enforced: boolean; plan: string | null;
  expiresAt: string | null; liveTradingEnabled: boolean;
}
interface LlmResp {
  connected: boolean;
  managedActive?: boolean;
  managedAvailable?: boolean;
  managedPriceInr?: number;
  config: { baseUrl: string; model: string; dailyBudgetInr: number; spentTodayInr: number; managed?: boolean } | null;
}
interface BrokerField { key: string; label: string; secret: boolean; placeholder?: string; }
interface BrokerCatalogEntry {
  id: string; label: string; connectVia: 'login' | 'keys'; help: string; fields: BrokerField[]; beta?: boolean;
}
interface BrokerResp {
  broker: string | null; connected: boolean; viaLogin: boolean;
  accountName?: string | null; liveOptIn: boolean; supported: string[];
  catalog?: BrokerCatalogEntry[];
}

export default function AccountSettingsModal({ open, onClose }: {
  open: boolean; onClose: () => void;
}) {
  const [sub, setSub] = useState<SubResp | null>(null);
  const [llm, setLlm] = useState<LlmResp | null>(null);
  const [broker, setBroker] = useState<BrokerResp | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  // LLM form
  const [baseUrl, setBaseUrl] = useState('https://api.openai.com/v1');
  const [model, setModel] = useState('gpt-4o-mini');
  const [apiKey, setApiKey] = useState('');
  const [budget, setBudget] = useState('50');
  const [saving, setSaving] = useState(false);
  const [ref, setRef] = useState<ReferralStats | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!open) return;
    setError(null); setSaved(null);
    Promise.all([
      itb.get<SubResp>('/api/account/subscription'),
      itb.get<LlmResp>('/api/account/llm'),
      itb.get<BrokerResp>('/api/account/broker'),
    ]).then(([s, l, b]) => {
      setSub(s); setLlm(l); setBroker(b);
      if (l.config) { setBaseUrl(l.config.baseUrl); setModel(l.config.model); setBudget(String(l.config.dailyBudgetInr)); }
    }).catch(e => setError(e?.message ?? 'Failed to load account'));
    // Referral loads independently — a failure here must never blank the modal.
    getReferral().then(setRef).catch(() => setRef(null));
  }, [open]);

  const inviteUrl = ref ? `${window.location.origin}/${ref.path}` : '';
  const shareInvite = async () => {
    if (!inviteUrl) return;
    const text = 'Learn to trade without a trading account — Green Book gives you '
      + 'live-price paper trading with an AI coach. Join with my link and we BOTH '
      + 'get a free month of Managed AI:';
    try {
      if (navigator.share) {
        await navigator.share({ title: 'Green Book', text, url: inviteUrl });
        return;
      }
    } catch { /* user cancelled the native sheet — fall through to copy */ }
    try {
      await navigator.clipboard.writeText(`${text} ${inviteUrl}`);
      setCopied(true); setTimeout(() => setCopied(false), 1800);
    } catch { /* clipboard blocked — the link is visible for manual copy */ }
  };

  const saveLlm = async () => {
    if (saving) return;
    setSaving(true); setError(null); setSaved(null);
    try {
      await itb.post('/api/account/llm', { baseUrl, model, apiKey, dailyBudgetInr: Number(budget) || 50 });
      setSaved('AI model connected ✓');
      setApiKey('');
      const l = await itb.get<LlmResp>('/api/account/llm');
      setLlm(l);
    } catch (e: any) {
      setError(e?.message ?? 'Save failed');
    } finally {
      setSaving(false);
    }
  };

  // Broker connect form state — fields render dynamically from the
  // backend catalog, so a new broker adapter needs zero UI changes.
  const [pickBroker, setPickBroker] = useState<string>('');
  const [brokerCreds, setBrokerCreds] = useState<Record<string, string>>({});
  const [connecting, setConnecting] = useState(false);
  // Connected users can still switch/add (2026-07-03 — the form used to
  // vanish entirely once anything was connected).
  const [showBrokerForm, setShowBrokerForm] = useState(false);

  const disconnectBroker = async () => {
    setError(null); setSaved(null);
    try {
      await itb.del('/api/account/broker');
      setSaved('Broker disconnected. Open positions stay managed; connect a broker again any time.');
      setShowBrokerForm(false);
      setBroker(await itb.get<BrokerResp>('/api/account/broker'));
    } catch (e: any) { setError(e?.message ?? 'Failed'); }
  };

  const connectBroker = async () => {
    if (connecting || !pickBroker) return;
    setConnecting(true); setError(null); setSaved(null);
    try {
      const r = await itb.post<{ ok?: boolean; accountName?: string; reason?: string }>(
        '/api/account/broker', { broker: pickBroker, creds: brokerCreds });
      if (r.ok) {
        setSaved(`Verified with ${pickBroker[0].toUpperCase()}${pickBroker.slice(1)} ✓ — your keys checked out and are stored encrypted.`);
        setPickBroker(''); setBrokerCreds({}); setShowBrokerForm(false);
        setBroker(await itb.get<BrokerResp>('/api/account/broker'));
      } else {
        setError(r.reason ?? 'The broker rejected these credentials.');
      }
    } catch (e: any) {
      setError(e?.message ?? 'Connect failed');
    } finally { setConnecting(false); }
  };

  const enableManaged = async () => {
    setError(null); setSaved(null);
    try {
      const r = await itb.post<{ active?: boolean; shortUrl?: string; message?: string }>('/api/account/llm/managed', {});
      if (r.shortUrl) {
        window.open(r.shortUrl, '_blank');
        setSaved('Complete the payment in the new tab — Managed AI activates automatically.');
      } else if (r.active) {
        setSaved('Managed AI is active — the AI now runs with zero setup.');
        setLlm(await itb.get<LlmResp>('/api/account/llm'));
      } else {
        setSaved(r.message ?? 'Managed AI is not available yet.');
      }
    } catch (e: any) { setError(e?.message ?? 'Failed'); }
  };

  const disconnectLlm = async () => {
    try {
      await itb.del('/api/account/llm');
      setLlm({ connected: false, config: null });
      setSaved('Disconnected — the built-in model will be used.');
    } catch (e: any) { setError(e?.message ?? 'Failed'); }
  };

  if (!open) return null;

  return (
    <div onClick={onClose} style={{
      position: 'fixed', inset: 0, zIndex: 1000, background: 'rgba(0,0,0,0.45)',
      display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24,
    }}>
      <div onClick={e => e.stopPropagation()} style={{
        background: 'var(--paper)', borderRadius: 16, width: 'min(680px, 100%)',
        maxHeight: '90vh', display: 'flex', flexDirection: 'column', overflow: 'hidden',
        boxShadow: 'var(--shadow-modal)',
      }}>
        <div style={{ padding: '16px 20px', borderBottom: '1px solid var(--line)', display: 'flex', alignItems: 'center' }}>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 16, fontWeight: 600, color: 'var(--ink)' }}>Account &amp; connections</div>
            <div style={{ fontSize: 12, color: 'var(--mute)', marginTop: 2 }}>
              Your membership, your broker, and the AI that reviews every trade.
            </div>
          </div>
          <button onClick={onClose} aria-label="Close" style={{ background: 'none', border: 'none', cursor: 'pointer', fontSize: 20, color: 'var(--mute)' }}>×</button>
        </div>

        <div style={{ padding: 20, overflowY: 'auto', display: 'grid', gap: 16 }}>
          {error && <Note tone="down">{error}</Note>}
          {saved && <Note tone="up">{saved}</Note>}

          {/* ── Membership ── */}
          <Card title="Membership"
            lead={sub?.active
              ? `You're active${sub.plan ? ` on the ${sub.plan} plan` : ''}. The trading engine, risk locks and AI analyst are all working for you.`
              : 'Your membership is inactive. Your dashboard and history stay visible, but no new trades will be placed until you renew.'}
            detail={sub?.expiresAt
              ? `Renews/expires: ${new Date(sub.expiresAt).toLocaleDateString()}`
              : sub?.active ? 'No expiry on this plan.' : undefined}>
            <div style={{ fontSize: 11, color: 'var(--mute)' }}>
              Trading mode: <strong style={{ color: 'var(--info)' }}>
                {sub?.liveTradingEnabled ? 'LIVE (real money)' : 'Paper (practice money, live prices)'}
              </strong>
              {!sub?.liveTradingEnabled && ' — every trade is simulated with real market prices. Nothing is bought or sold with real money.'}
            </div>
          </Card>

          {/* ── Broker ── */}
          <Card title="Your broker"
            lead={broker?.connected
              ? `Connected to ${cap(broker.broker || 'samco')}${broker?.accountName ? ` (account ${broker.accountName})` : ''} — verified and ready.`
              : "You don't need a broker to paper trade — it's already running on live prices. Connect one only to use your own account's data, or to get ready for live trading later."}
            detail="When you connect, your API key is verified with the broker first, then stored encrypted. It's never shown again, never shared, and you can disconnect any time.">
            {broker?.connected && !showBrokerForm && (
              <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>
                <button onClick={() => { setShowBrokerForm(true); setPickBroker(''); }}
                  style={btnGhost()}>Switch / add broker</button>
                {!broker?.viaLogin && (
                  <button onClick={disconnectBroker}
                    style={{ ...btnGhost(), color: 'var(--down)', borderColor: 'var(--down)' }}>
                    Disconnect
                  </button>
                )}
              </div>
            )}
            {(!broker?.connected || showBrokerForm) && (
              <div style={{ display: 'grid', gap: 8, marginTop: 10 }}>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {(broker?.catalog ?? []).map(b => (
                    <button key={b.id}
                      onClick={() => { setPickBroker(b.id); setBrokerCreds({}); }}
                      style={{
                        padding: '7px 14px', fontSize: 12, fontWeight: 600, borderRadius: 99,
                        border: `1px solid ${pickBroker === b.id ? 'var(--accent)' : 'var(--line)'}`,
                        background: pickBroker === b.id ? 'var(--accent-tint)' : 'transparent',
                        color: pickBroker === b.id ? 'var(--accent)' : 'var(--ink)',
                        cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: 5,
                      }}>
                      {b.label}
                      {b.beta && (
                        <span style={{ fontSize: 8, fontWeight: 700, letterSpacing: '0.05em',
                          padding: '1px 5px', borderRadius: 99, background: 'var(--warn)', color: 'var(--paper-2)' }}>
                          BETA
                        </span>
                      )}
                    </button>
                  ))}
                </div>
                {pickBroker && (() => {
                  const spec = (broker?.catalog ?? []).find(b => b.id === pickBroker);
                  if (!spec) return null;
                  return (
                    <div style={{ display: 'grid', gap: 8 }}>
                      <div style={{ fontSize: 11, color: 'var(--mute)', lineHeight: 1.5 }}>{spec.help}</div>
                      {spec.fields.map(f => (
                        <Inp key={f.key} label={f.label} hint=""
                          value={brokerCreds[f.key] ?? ''} password={f.secret}
                          placeholder={f.placeholder}
                          onChange={v => setBrokerCreds(prev => ({ ...prev, [f.key]: v }))} />
                      ))}
                      {spec.connectVia === 'keys' && (
                        <div>
                          <button onClick={connectBroker}
                            disabled={connecting || spec.fields.some(f => !(brokerCreds[f.key] ?? '').trim())}
                            style={btnPrimary(connecting)}>
                            {connecting ? 'Verifying with broker…' : 'Verify & connect'}
                          </button>
                        </div>
                      )}
                    </div>
                  );
                })()}
              </div>
            )}
          </Card>

          {/* ── AI model ── */}
          <Card title="Your AI model"
            lead={llm?.connected
              ? `Connected — your own AI (${llm.config?.model}) writes the trade reviews and daily journal. Today's AI spend: ₹${llm.config?.spentTodayInr ?? 0} of your ₹${llm.config?.dailyBudgetInr} daily limit.`
              : llm?.managedActive
                ? 'Managed AI is active — we run the AI for you, nothing to set up. It double-checks every trade and writes your daily journal.'
                : 'The AI double-checks every trade before it fires and writes your end-of-day journal. Two ways to power it — pick whichever suits you:'}
            detail={llm?.connected || llm?.managedActive ? undefined
              : 'Option 1 costs you roughly ₹30–50/month paid directly to your AI provider. Option 2 is one click, we handle everything.'}>
            {/* Both options are ALWAYS visible — a user can switch either
                way at any time. If both are configured, their own key wins
                (and they stop paying the managed pool at next renewal). */}
            {llm?.managedAvailable && (
              <div style={{
                marginTop: 10, padding: 12, borderRadius: 10,
                border: `1px solid ${llm?.managedActive ? 'var(--up)' : 'var(--accent)'}`,
                background: llm?.managedActive
                  ? 'color-mix(in oklab, var(--up) 8%, var(--paper))'
                  : 'var(--accent-tint)',
                display: 'flex', alignItems: 'center', gap: 12,
              }}>
                <div style={{ flex: 1 }}>
                  <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--ink)' }}>
                    Option 2 · Managed AI — ₹{llm?.managedPriceInr ?? 99}/month
                    {llm?.managedActive && (
                      <span style={{ marginLeft: 8, fontSize: 9, fontWeight: 700, color: 'var(--up)', border: '1px solid var(--up)', borderRadius: 99, padding: '2px 8px' }}>ACTIVE</span>
                    )}
                  </div>
                  <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 2 }}>
                    {llm?.managedActive
                      ? (llm?.connected
                          ? 'Active, but your own key below takes priority while connected.'
                          : 'Zero setup — we provide and meter the AI for you.')
                      : 'Zero setup. We provide and meter the AI for you.'}
                  </div>
                </div>
                {!llm?.managedActive && (
                  <button onClick={enableManaged} style={btnPrimary(false)}>Enable</button>
                )}
              </div>
            )}
            <div style={{ display: 'grid', gap: 8, marginTop: 8 }}>
              <div style={{ fontSize: 11, fontWeight: 600, color: 'var(--ink)' }}>
                Option 1 · Bring your own key
                {llm?.connected && (
                  <span style={{ marginLeft: 8, fontSize: 9, fontWeight: 700, color: 'var(--up)', border: '1px solid var(--up)', borderRadius: 99, padding: '2px 8px' }}>CONNECTED</span>
                )}
              </div>
              {llm?.managedActive && !llm?.connected && (
                <div style={{ fontSize: 10, color: 'var(--mute)' }}>
                  Optional — connect your own key any time and it will take
                  priority over Managed AI.
                </div>
              )}
              <Inp label="Service address" hint="Where your AI lives. For OpenAI keys, keep the default." value={baseUrl} onChange={setBaseUrl} placeholder="https://api.openai.com/v1" />
              <Inp label="Model name" hint="Which brain to use. gpt-4o-mini is fast and cheap; gpt-4o is smarter but pricier." value={model} onChange={setModel} placeholder="gpt-4o-mini" />
              <Inp label="API key" hint="Paste your key here. It's stored encrypted and never displayed again." value={apiKey} onChange={setApiKey} placeholder="sk-…" password />
              <Inp label="Daily AI budget (₹)" hint="A safety cap on what the AI may spend of YOUR key per day." value={budget} onChange={setBudget} placeholder="50" />
              <div style={{ display: 'flex', gap: 8 }}>
                <button onClick={saveLlm} disabled={saving || !apiKey} style={btnPrimary(saving || !apiKey)}>
                  {saving ? 'Connecting…' : llm?.connected ? 'Update' : 'Connect my AI'}
                </button>
                {llm?.connected && (
                  <button onClick={disconnectLlm} style={btnGhost()}>Disconnect my key</button>
                )}
              </div>
            </div>
          </Card>

          {/* ── Refer a friend (#10) ── */}
          {ref && (
            <Card title="Refer a friend"
              lead={ref.blurb}
              detail={ref.referredCount > 0
                ? `${ref.referredCount} friend${ref.referredCount === 1 ? '' : 's'} joined so far — that's ${ref.rewardMonths} free month${ref.rewardMonths === 1 ? '' : 's'} of Managed AI earned. 🎉`
                : 'Share your link below. The moment a friend joins with it, a free month lands on both accounts.'}>
              <div style={{ display: 'flex', gap: 8, marginTop: 10, alignItems: 'stretch' }}>
                <input readOnly value={inviteUrl}
                  onFocus={e => e.currentTarget.select()}
                  style={{ flex: 1, minWidth: 0, padding: '8px 10px', fontSize: 12,
                           border: '1px solid var(--line)', borderRadius: 8,
                           background: 'transparent', color: 'var(--ink)',
                           fontFamily: 'var(--font-mono)' }} />
                <button onClick={shareInvite} style={btnPrimary(false)}>
                  {copied ? 'Copied ✓' : (typeof navigator !== 'undefined' && 'share' in navigator ? 'Share' : 'Copy link')}
                </button>
              </div>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}

function cap(s: string) { return s ? s[0].toUpperCase() + s.slice(1) : s; }

function Card({ title, lead, detail, children }: {
  title: string; lead: string; detail?: string; children?: React.ReactNode;
}) {
  return (
    <div style={{ border: '1px solid var(--line)', borderRadius: 12, padding: 14, background: 'var(--card)' }}>
      <div style={{ fontSize: 10, fontWeight: 600, letterSpacing: '0.06em', textTransform: 'uppercase', color: 'var(--mute)', marginBottom: 6 }}>{title}</div>
      <div style={{ fontSize: 13, color: 'var(--ink)', lineHeight: 1.5 }}>{lead}</div>
      {detail && <div style={{ fontSize: 11, color: 'var(--mute)', marginTop: 6, lineHeight: 1.5 }}>{detail}</div>}
      {children}
    </div>
  );
}

function Inp({ label, hint, value, onChange, placeholder, password }: {
  label: string; hint: string; value: string; onChange: (v: string) => void;
  placeholder?: string; password?: boolean;
}) {
  return (
    <label style={{ display: 'block' }}>
      <div style={{ fontSize: 11, fontWeight: 500, color: 'var(--ink)' }}>{label}</div>
      <input type={password ? 'password' : 'text'} value={value} placeholder={placeholder}
        onChange={e => onChange(e.target.value)}
        style={{ width: '100%', marginTop: 3, padding: '8px 10px', fontSize: 13,
                 border: '1px solid var(--line)', borderRadius: 8,
                 background: 'transparent', color: 'var(--ink)',
                 fontFamily: 'var(--font-mono)' }} />
      <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 3, lineHeight: 1.4 }}>{hint}</div>
    </label>
  );
}

function Note({ tone, children }: { tone: 'up' | 'down'; children: React.ReactNode }) {
  return (
    <div style={{ fontSize: 12, color: `var(--${tone})`, padding: 10, borderRadius: 8,
                  background: `color-mix(in oklab, var(--${tone}) 8%, var(--paper))` }}>
      {children}
    </div>
  );
}

function btnPrimary(disabled: boolean): React.CSSProperties {
  return { padding: '8px 16px', fontSize: 12, fontWeight: 600, border: 'none',
           background: 'var(--accent)', color: 'var(--accent-ink)', borderRadius: 8,
           cursor: disabled ? 'default' : 'pointer', opacity: disabled ? 0.5 : 1 };
}
function btnGhost(): React.CSSProperties {
  return { padding: '8px 14px', fontSize: 12, fontWeight: 500,
           border: '1px solid var(--line)', background: 'transparent',
           color: 'var(--ink)', borderRadius: 8, cursor: 'pointer' };
}
