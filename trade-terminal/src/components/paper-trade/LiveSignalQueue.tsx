import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';

// "Trades in line" — the signal pipeline per segment, so the user can read what
// the engine is about to fire on the dashboard instead of asking. Purely
// informational; fires nothing. Themed through design tokens since 2026-07-31 —
// the 2026-07-20 "theme variables resolve to invisible values" symptom was the
// tokens never having been DEFINED in CSS, not a fault in this panel.

const rupee = (n: unknown): string => {
  const v = typeof n === 'number' && Number.isFinite(n) ? n : 0;
  return '₹' + Math.round(v).toLocaleString('en-IN');
};

interface Candidate {
  id?: string; lotSize?: number | null;
  display: string; symbol: string; side: string; strike: number | null;
  convictionPct: number; costInr: number | null; dte: number | null;
  filterPass: boolean | null; status: string; why: string; regimeAlignment?: string;
}
interface BuyResp {
  success: boolean; reason?: string | null; ordNum?: string | null;
  qty?: number | null; symbol?: string | null;
}
interface SegInfo { enabled: boolean; threshold: number; candidates: Candidate[] }
interface QueueResp {
  success: boolean; availableInr: number; fundsOk?: boolean; at: string; regime?: string; trendPct?: number;
  segments: Record<'INDEX' | 'STOCK' | 'MCX', SegInfo>;
  // The scan is computed in the BACKGROUND (scheduler `queue_warm`, every 10s)
  // and served from cache, so this panel shows the last COMPLETED evaluation —
  // not a fresh one per poll. `ageMs` is how old that evaluation is. Surfaced
  // because a cached signal that presents as live invites acting on a gate
  // decision that no longer holds.
  asOf?: string; ageMs?: number; cached?: boolean;
}

const REGIME_STYLE: Record<string, { c: string; label: string }> = {
  TRENDING_UP: { c: 'var(--up)', label: '▲ trending up' },
  TRENDING_DOWN: { c: 'var(--down)', label: '▼ trending down' },
  RANGE: { c: 'var(--warn)', label: '↔ range-bound' },
  MIXED: { c: 'var(--warn)', label: '↔ mixed' },
  VOLATILE: { c: 'var(--down)', label: '⚡ volatile' },
  UNKNOWN: { c: 'var(--mute)', label: 'regime —' },
};
const ALIGN_STYLE: Record<string, { c: string; label: string }> = {
  with_trend: { c: 'var(--up)', label: 'with trend' },
  counter_trend: { c: 'var(--down)', label: 'counter-trend' },
  range: { c: 'var(--warn)', label: 'range' },
  neutral: { c: 'var(--mute)', label: '' },
};

const SEG_LABEL: Record<string, string> = { INDEX: 'Index options', STOCK: 'Stock options', MCX: 'MCX commodities' };
const SEG_ORDER: Array<'STOCK' | 'INDEX' | 'MCX'> = ['STOCK', 'INDEX', 'MCX'];

// Design tokens, not literals (2026-07-31). This panel hardcoded hex because
// the tokens it referenced were never DEFINED — an undefined var() invalidates
// the declaration, so the content rendered blank and hex was the way out. The
// tokens exist now, so the panel follows the theme like everything else.
// Alpha variants use color-mix: `${TOKEN}14` would produce the literal string
// "var(--up)14", which is not a colour.
const INK = 'var(--ink)';
const MUTE = 'var(--mute)';
const LINE = 'var(--line)';
const CARD = 'var(--card)';
const GREEN = 'var(--up)';
const RED = 'var(--down)';
const AMBER = 'var(--warn)';
const tint = (c: string, pct: number) => `color-mix(in srgb, ${c} ${pct}%, transparent)`;

const STATUS_LABEL: Record<string, string> = {
  ready: 'READY', waiting: 'waiting', blocked: 'blocked', disabled: 'off', 'no-funds': 'no funds',
};

// ── firing-line pieces (idea #3, 2026-07-24) ─────────────────────────
// A candidate is walked through the SAME gates the engine checks, drawn as a
// chain of pills so the eye lands on exactly which gate stops it (or FIRE).
type GateState = boolean | null; // true = pass, false = block, null = n/a
function Gate({ label, ok, first }: { label: string; ok: GateState; first: boolean }) {
  const c = ok === true ? GREEN : ok === false ? RED : MUTE;
  const mark = ok === true ? '✓' : ok === false ? '✕' : '·';
  return (
    <>
      {!first && <span style={{ color: LINE, fontSize: 11, margin: '0 1px' }}>→</span>}
      <span style={{
        display: 'inline-flex', alignItems: 'center', gap: 3, fontSize: 10.5, fontWeight: 600,
        padding: '2px 7px', borderRadius: 6, color: c,
        background: tint(c, 8), border: `1px solid ${tint(c, 22)}`, whiteSpace: 'nowrap',
      }}>
        <span style={{ fontWeight: 800 }}>{mark}</span>{label}
      </span>
    </>
  );
}
function ConvictionMeter({ pct, threshold }: { pct: number; threshold: number }) {
  const pass = pct >= threshold;
  const w = Math.max(0, Math.min(100, pct));
  const tick = Math.max(0, Math.min(100, threshold));
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
      <div style={{ position: 'relative', flex: 1, height: 6, borderRadius: 99, background: 'var(--paper-3)', overflow: 'visible' }}>
        <div style={{ height: '100%', width: `${w}%`, borderRadius: 99, background: pass ? GREEN : AMBER, transition: 'width .5s ease' }} />
        {/* threshold marker */}
        <div title={`fires ≥ ${threshold}%`} style={{ position: 'absolute', top: -2, left: `${tick}%`, width: 2, height: 10, background: INK, opacity: 0.55, borderRadius: 2 }} />
      </div>
      <span style={{ fontSize: 11, fontWeight: 700, color: pass ? GREEN : AMBER, fontVariantNumeric: 'tabular-nums', minWidth: 34, textAlign: 'right' }}>{pct}%</span>
    </div>
  );
}

// ── manual BUY (2026-07-29) ───────────────────────────────────────────────
// Places a REAL order for one signal at a lot count the user picks. Deliberately
// bypasses the ADVISORY gates (AI judge, conviction bar) — the user picking a
// card off the screen IS that judgement — while every RISK gate still runs
// server-side. Confirms first, because this spends real money.
function BuyControl({ cand, onDone }: { cand: Candidate; onDone: () => void }) {
  const [lots, setLots] = useState(1);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  if (!cand.id) return null;

  const perLot = cand.costInr ?? 0;
  const submit = () => {
    const est = perLot * lots;
    const ok = window.confirm(
      `Place a REAL order?\n\n${cand.display}\n${lots} lot${lots > 1 ? 's' : ''}` +
      (perLot ? `  ·  approx ${rupee(est)}` : '') +
      `\n\nThis spends real money on your Samco account.`);
    if (!ok) return;
    setBusy(true); setMsg(null);
    itb.post<BuyResp>('/api/signals/buy', { signalId: cand.id, lots })
      .then(r => {
        setMsg(r?.success
          ? { ok: true, text: `Order placed${r.qty ? ` · qty ${r.qty}` : ''}${r.ordNum ? ` · #${r.ordNum}` : ''}` }
          : { ok: false, text: r?.reason || 'refused' });
        if (r?.success) onDone();
      })
      .catch(e => setMsg({ ok: false, text: String(e?.message || e).slice(0, 180) }))
      .finally(() => setBusy(false));
  };

  return (
    <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8, marginTop: 8 }}>
      <label style={{ fontSize: 10.5, color: MUTE, display: 'inline-flex', alignItems: 'center', gap: 5 }}>
        lots
        <input
          type="number" min={1} max={100} value={lots} disabled={busy}
          onChange={e => setLots(Math.max(1, Math.min(100, Number(e.target.value) || 1)))}
          style={{
            width: 52, padding: '3px 6px', fontSize: 11.5, fontWeight: 700, color: INK,
            border: `1px solid ${LINE}`, borderRadius: 6, background: 'var(--paper-2)',
            fontVariantNumeric: 'tabular-nums',
          }}
        />
      </label>
      {cand.lotSize ? (
        <span style={{ fontSize: 10, color: MUTE }}>×{cand.lotSize} = {lots * cand.lotSize}</span>
      ) : null}
      <button
        type="button" onClick={submit} disabled={busy}
        style={{
          fontSize: 11, fontWeight: 800, padding: '4px 12px', borderRadius: 7,
          color: 'var(--accent-ink)', background: busy ? MUTE : RED, border: 'none',
          cursor: busy ? 'default' : 'pointer', whiteSpace: 'nowrap',
        }}
      >{busy ? 'placing…' : `BUY${perLot ? ` · ${rupee(perLot * lots)}` : ''}`}</button>
      {msg && (
        <span style={{ fontSize: 10.5, fontWeight: 600, color: msg.ok ? GREEN : RED, flex: '1 1 100%', lineHeight: 1.35 }}>
          {msg.ok ? '✓ ' : '✕ '}{msg.text}
        </span>
      )}
    </div>
  );
}

export default function LiveSignalQueue({ book = 'paper', refreshKey = 0 }: { book?: 'paper' | 'live'; refreshKey?: number }) {
  const [q, setQ] = useState<QueueResp | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [bumped, setBumped] = useState(0);

  // 1-second refresh (user request 2026-08-07).
  //
  // This was 5s because /api/live-sleeve/queue cost 3.1-5.6s: it priced every
  // candidate and re-ran the gate stack on the request path, so the panel could
  // not refresh faster than its own cost. That computation now runs in the
  // BACKGROUND (scheduler job `queue_warm`, every 10s while a market is open)
  // and the endpoint answers from the warmed cache in ~0ms, so 1s is cheap.
  //
  // Still a self-scheduling timeout rather than setInterval: the gap is 1s AFTER
  // the response settles, so a slow call delays the next one instead of stacking.
  // The response carries `asOf`/`ageMs` — the data is the last COMPLETED scan,
  // typically a few seconds old, not a live re-evaluation on every poll.
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => {
      if (alive) timer = setTimeout(load, 1000);
    };
    const load = () =>
      itb.get<QueueResp>(`/api/live-sleeve/queue?book=${book}`)
        .then(r => {
          if (!alive) return;
          if (r && r.segments) { setQ(r); setErr(null); }
          else { setErr('no segments in response'); }
        })
        .catch((e) => { if (alive) setErr(String(e?.message || e).slice(0, 160)); })
        .finally(schedule);   // next poll only after this one settles
    load();  // refetches immediately when book OR refreshKey changes (e.g. Goal settings saved)
    return () => { alive = false; if (timer) clearTimeout(timer); };
  }, [book, refreshKey, bumped]);

  const total = q?.segments
    ? SEG_ORDER.reduce((a, s) => a + (q.segments[s]?.candidates?.length ?? 0), 0)
    : 0;

  return (
    <div style={{
      marginTop: 16, background: CARD, border: `1px solid ${LINE}`,
      borderRadius: 14, overflow: 'hidden', boxShadow: 'var(--elev-2)',
    }}>
      <div style={{
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        padding: '13px 17px', borderBottom: `1px solid ${LINE}`, background: 'var(--paper-3)',
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <h3 style={{ fontSize: 14, fontWeight: 700, margin: 0, color: INK }}>Trades in line</h3>
          {q?.regime && (REGIME_STYLE[q.regime] || REGIME_STYLE.UNKNOWN) && (
            <span style={{ fontSize: 11, fontWeight: 700, padding: '2px 8px', borderRadius: 6,
              color: (REGIME_STYLE[q.regime] || REGIME_STYLE.UNKNOWN).c,
              background: `${(REGIME_STYLE[q.regime] || REGIME_STYLE.UNKNOWN).c}1a` }}>
              {(REGIME_STYLE[q.regime] || REGIME_STYLE.UNKNOWN).label}
              {q.trendPct != null && ` ${q.trendPct > 0 ? '+' : ''}${q.trendPct}%`}
            </span>
          )}
        </div>
        <span style={{ fontSize: 12, color: q && q.fundsOk === false ? AMBER : MUTE }}>
          {q ? `${q.fundsOk === false ? 'funds unavailable (re-check session)' : `funds ${rupee(q.availableInr)}`} · ${total} ${book === 'live' ? 'live' : 'paper'} signals`
             : err ? 'unavailable' : 'loading…'}
        </span>
        {q?.ageMs != null ? (
          <span
            title={`Signals are re-evaluated in the background every ~10s; this is the last completed scan${
              q.asOf ? ` (${new Date(q.asOf).toLocaleTimeString()})` : ''
            }. Gate decisions can change between scans.`}
            style={{
              marginLeft: 8, fontSize: 11.5, cursor: 'help',
              color: q.ageMs > 30000 ? 'var(--warn)' : 'var(--mute)',
            }}
          >
            {q.ageMs < 1500 ? 'just now' : `as of ${Math.round(q.ageMs / 1000)}s ago`}
          </span>
        ) : null}
      </div>

      <div style={{ padding: 14 }}>
        {!q ? (
          <div style={{ fontSize: 13, color: err ? RED : MUTE }}>
            {err ? `Signal queue error — ${err}` : 'Loading signals…'}
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
            {SEG_ORDER.map(seg => {
              const info = q.segments[seg];
              if (!info) return null;
              const cands = info.candidates || [];
              return (
                <div key={seg}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
                    <span style={{ fontSize: 13, fontWeight: 700, color: INK }}>{SEG_LABEL[seg]}</span>
                    <span style={{
                      fontSize: 10, fontWeight: 700, padding: '2px 7px', borderRadius: 6,
                      color: info.enabled ? GREEN : MUTE,
                      background: info.enabled ? tint(GREEN, 12) : tint(MUTE, 12),
                    }}>{info.enabled ? 'ON' : 'OFF'}</span>
                    <span style={{ fontSize: 11, color: MUTE }}>fires ≥ {info.threshold}% conviction</span>
                  </div>
                  {cands.length === 0 ? (
                    <div style={{ fontSize: 12.5, color: MUTE }}>No signals right now.</div>
                  ) : (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                      {cands.slice(0, 6).map((c, i) => {
                        // Walk the candidate through the engine's gates so the eye
                        // lands on exactly where it's stopped — or FIRE.
                        const convOk = c.convictionPct >= info.threshold;
                        const fundsOk = c.costInr == null ? null
                          : (q.fundsOk !== false && c.costInr <= q.availableInr);
                        const gates: Array<{ label: string; ok: GateState }> = [
                          { label: 'Segment', ok: info.enabled },
                          { label: 'Conviction', ok: convOk },
                          { label: 'Funds', ok: fundsOk },
                        ];
                        if (c.filterPass != null) gates.push({ label: 'Edge', ok: c.filterPass });
                        const ready = c.status === 'ready';
                        const blockIdx = gates.findIndex(g => g.ok === false);
                        const vColor = ready ? GREEN : blockIdx >= 0 ? RED : MUTE;
                        const vLabel = ready ? '⚡ FIRE'
                          : blockIdx >= 0 ? `Blocked · ${gates[blockIdx].label}`
                          : (STATUS_LABEL[c.status] || c.status);
                        return (
                          <div key={c.display + i} style={{
                            padding: '10px 12px', borderRadius: 10,
                            border: `1px solid ${ready ? GREEN + '55' : LINE}`,
                            background: ready ? tint(GREEN, 6) : 'var(--paper-1)',
                            borderLeft: `3px solid ${vColor}`,
                            boxShadow: ready ? `0 0 0 1px ${tint(GREEN, 14)}` : 'none',
                          }}>
                            {/* line 1 — name + verdict */}
                            <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
                              <span style={{ fontWeight: 700, color: INK, fontSize: 13 }}>{c.display}</span>
                              {c.dte != null && <span style={{ fontSize: 10, color: MUTE }}>exp {c.dte}d</span>}
                              {c.regimeAlignment && ALIGN_STYLE[c.regimeAlignment]?.label && (
                                <span style={{ fontSize: 10, fontWeight: 600, color: ALIGN_STYLE[c.regimeAlignment].c }}>
                                  {ALIGN_STYLE[c.regimeAlignment].label}
                                </span>
                              )}
                              <span style={{ marginLeft: 'auto', fontSize: 11, color: INK, fontVariantNumeric: 'tabular-nums' }}>
                                {c.costInr != null ? rupee(c.costInr) : '—'}
                              </span>
                              <span style={{
                                fontSize: 11, fontWeight: 800, padding: '2px 9px', borderRadius: 99,
                                color: ready ? 'var(--paper-2)' : vColor,
                                background: ready ? GREEN : tint(vColor, 10),
                                border: ready ? 'none' : `1px solid ${tint(vColor, 28)}`,
                                animation: ready ? 'live-pulse 1.8s ease-out infinite' : undefined,
                                whiteSpace: 'nowrap',
                              }}>{vLabel}</span>
                            </div>
                            {/* line 2 — conviction meter */}
                            <div style={{ marginTop: 7 }}>
                              <ConvictionMeter pct={c.convictionPct} threshold={info.threshold} />
                            </div>
                            {/* line 3 — gate chain */}
                            <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 2, marginTop: 8 }}>
                              {gates.map((g, gi) => <Gate key={g.label} label={g.label} ok={g.ok} first={gi === 0} />)}
                              <Gate label="Fire" ok={ready} first={false} />
                            </div>
                            {/* line 4 — the engine's own words */}
                            {c.why && <div style={{ fontSize: 10.5, color: MUTE, lineHeight: 1.3, marginTop: 6 }}>{c.why}</div>}
                            {/* line 5 — manual BUY. LIVE book only: the endpoint
                                places a REAL order, so offering it under the PAPER
                                toggle would be a lie about where the money goes. */}
                            {book === 'live' && (
                              <BuyControl cand={c} onDone={() => setBumped(n => n + 1)} />
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
