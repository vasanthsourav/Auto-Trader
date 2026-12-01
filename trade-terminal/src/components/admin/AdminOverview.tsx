/**
 * Admin Overview — the portal's landing view (2026-08-11 redesign).
 *
 * Chart-forward, hover-for-detail: three SVG panels computed live from
 * /api/admin/activity (today, all accounts, both books). No text tables —
 * every mark carries a tooltip, per the approved design (artifact a48fa1ed):
 * calm surface, detail on hover, money colors reserved for money.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { itb } from '../../lib/itbApi';

type Ev = {
  book: 'live' | 'paper'; account: string; symbol: string; qty: number;
  generator?: string | null; kind: 'entry' | 'exit'; t: string;
  price?: number | null; pnl?: number | null; reason?: string | null;
  why?: string | null;
};

const UP = 'var(--up)', DOWN = 'var(--down)', MUT = 'var(--mute)';
const mono: React.CSSProperties = {
  fontFamily: 'var(--font-mono)', fontVariantNumeric: 'tabular-nums',
};
const inr = (v: number) =>
  `${v < 0 ? '−' : '+'}₹${Math.abs(v).toLocaleString('en-IN', { maximumFractionDigits: 0 })}`;

/** One shared tooltip; every mark sets its content on hover. */
function useTip() {
  const [tip, setTip] = useState<{ x: number; y: number; html: string } | null>(null);
  const show = (e: React.MouseEvent, html: string) =>
    setTip({ x: Math.min(e.clientX + 14, window.innerWidth - 280), y: e.clientY + 14, html });
  const hide = () => setTip(null);
  const node = tip ? (
    <div style={{
      position: 'fixed', left: tip.x, top: tip.y, zIndex: 99, pointerEvents: 'none',
      background: 'var(--ink)', color: 'var(--paper)', padding: '8px 11px',
      borderRadius: 7, fontSize: 11.5, lineHeight: 1.5, maxWidth: 260,
      boxShadow: '0 8px 24px rgba(28,38,32,.28)', textAlign: 'left',
    }} dangerouslySetInnerHTML={{ __html: tip.html }} />
  ) : null;
  return { show, hide, node };
}

function Panel({ title, sub, children }: {
  title: string; sub?: string; children: React.ReactNode;
}) {
  return (
    <div className="pt-section" style={{ textAlign: 'left' }}>
      <div className="pt-section-head">
        <h3>{title}</h3>
        {sub && <span style={{ fontSize: 12, color: MUT }}>{sub}</span>}
      </div>
      <div className="pt-section-body" style={{ padding: '10px 14px 14px' }}>{children}</div>
    </div>
  );
}

export default function AdminOverview() {
  const [events, setEvents] = useState<Ev[]>([]);
  // LIVE ALONE vs PAPER STATS (user 2026-08-11): one surface, filtered — the
  // admin's first question is "what is REAL money doing", the second is "what
  // is the practice fleet learning".
  const [book, setBook] = useState<'all' | 'live' | 'paper'>('live');
  const [err, setErr] = useState<string | null>(null);
  const alive = useRef(true);
  const { show, hide, node: tipNode } = useTip();

  useEffect(() => {
    alive.current = true;
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const r = await itb.get<{ events: Ev[] }>('/api/admin/activity?limit=300');
        if (alive.current) { setEvents(r.events || []); setErr(null); }
      } catch (e: unknown) {
        if (alive.current) setErr((e as { message?: string })?.message || String(e));
      } finally {
        if (alive.current) timer = setTimeout(load, 10000);
      }
    };
    load();
    return () => { alive.current = false; clearTimeout(timer); };
  }, []);

  const m = useMemo(() => {
    const scoped = book === 'all' ? events : events.filter(e => e.book === book);
    const exits = scoped.filter(e => e.kind === 'exit' && e.pnl != null);
    // per account × book
    const acct = new Map<string, { pnl: number; n: number; w: number }>();
    for (const e of exits) {
      const k = `${e.account} · ${e.book}`;
      const a = acct.get(k) || { pnl: 0, n: 0, w: 0 };
      a.pnl += e.pnl!; a.n += 1; a.w += e.pnl! >= 0 ? 1 : 0;
      acct.set(k, a);
    }
    // per exit reason
    const reason = new Map<string, { pnl: number; n: number }>();
    for (const e of exits) {
      const k = e.reason || 'EXIT';
      const r = reason.get(k) || { pnl: 0, n: 0 };
      r.pnl += e.pnl!; r.n += 1;
      reason.set(k, r);
    }
    // per generator — WHY the desk traded, at strategy level
    const gen = new Map<string, { pnl: number; n: number; w: number }>();
    for (const e of exits) {
      const k = e.generator || (e.why?.startsWith('Manually opened') ? 'manual' : 'unattributed');
      const g = gen.get(k) || { pnl: 0, n: 0, w: 0 };
      g.pnl += e.pnl!; g.n += 1; g.w += e.pnl! >= 0 ? 1 : 0;
      gen.set(k, g);
    }
    // per hour flow (entries vs exits)
    const hours = new Map<number, { ins: number; outs: number; pnl: number }>();
    for (const e of scoped) {
      const h = parseInt(e.t.slice(11, 13), 10);
      if (Number.isNaN(h)) continue;
      const b = hours.get(h) || { ins: 0, outs: 0, pnl: 0 };
      if (e.kind === 'entry') b.ins += 1; else { b.outs += 1; b.pnl += e.pnl ?? 0; }
      hours.set(h, b);
    }
    return {
      acct: [...acct.entries()].sort((a, b) => a[1].pnl - b[1].pnl),
      reason: [...reason.entries()].sort((a, b) => a[1].pnl - b[1].pnl),
      hours: [...hours.entries()].sort((a, b) => a[0] - b[0]),
      gen: [...gen.entries()].sort((a, b) => a[1].pnl - b[1].pnl),
      total: exits.reduce((s, e) => s + e.pnl!, 0),
      nExit: exits.length, nEntry: scoped.filter(e => e.kind === 'entry').length,
    };
  }, [events, book]);

  if (err) return <div style={{ padding: 16, color: DOWN, fontSize: 13 }}>{err}</div>;

  const maxA = Math.max(1, ...m.acct.map(([, v]) => Math.abs(v.pnl)));
  const maxR = Math.max(1, ...m.reason.map(([, v]) => Math.abs(v.pnl)));
  const maxH = Math.max(1, ...m.hours.map(([, v]) => v.ins + v.outs));

  return (
    <div style={{ display: 'grid', gap: 14, maxWidth: 980, margin: '0 auto', width: '100%' }}>
      {tipNode}

      {/* headline strip */}
      <div style={{ display: 'flex', gap: 24, padding: '2px 4px', alignItems: 'baseline', textAlign: 'left' }}>
        <span style={{ display: 'inline-flex', gap: 4 }}>
          {(['live', 'paper', 'all'] as const).map(b => (
            <button key={b} onClick={() => setBook(b)} style={{
              font: 'inherit', fontSize: 11.5, fontWeight: 650, cursor: 'pointer',
              padding: '4px 12px', borderRadius: 7, textTransform: 'uppercase', letterSpacing: '.03em',
              color: book === b ? 'var(--accent-ink)' : 'var(--mute)',
              background: book === b ? 'var(--accent)' : 'var(--chip)',
              border: `1px solid ${book === b ? 'var(--accent)' : 'var(--line-2)'}`,
            }}>{b === 'all' ? 'both' : b === 'live' ? 'live · real' : 'paper'}</button>
          ))}
        </span>
        <span style={{ fontSize: 12, color: MUT }}>today · all accounts</span>
        <span style={{ ...mono, fontSize: 22, fontWeight: 650, color: m.total >= 0 ? UP : DOWN }}>{inr(m.total)}</span>
        <span style={{ ...mono, fontSize: 12, color: MUT }}>{m.nExit} exits · {m.nEntry} entries</span>
      </div>

      {/* 1 ── realised by account */}
      <Panel title="Realised P&L — by account" sub="hover a bar">
        <svg viewBox={`0 0 640 ${m.acct.length * 30 + 8}`} style={{ width: '100%', display: 'block' }}>
          <line x1="320" y1="0" x2="320" y2={m.acct.length * 30} stroke="var(--chart-zero)" />
          {m.acct.map(([k, v], i) => {
            const w = Math.max(3, Math.abs(v.pnl) / maxA * 290);
            const x = v.pnl >= 0 ? 320 : 320 - w;
            return (
              <g key={k}
                 onMouseMove={(e) => show(e, `<b>${k}</b><br/>${v.n} closed · ${v.w} wins (${Math.round(100 * v.w / v.n)}%)<br/>net <b>${inr(v.pnl)}</b>`)}
                 onMouseLeave={hide} style={{ cursor: 'help' }}>
                <rect x={x} y={i * 30 + 6} width={w} height={16} rx={3}
                      fill={v.pnl >= 0 ? 'var(--chart-up)' : 'var(--chart-down)'} />
                <text x={v.pnl >= 0 ? 314 : 326} y={i * 30 + 18} fontSize="11"
                      textAnchor={v.pnl >= 0 ? 'end' : 'start'} fill="var(--ink-2)">{k}</text>
                {(() => {
                  // Never clip a money figure: if the label would run past the
                  // chart edge, set it INSIDE the bar in surface-white instead.
                  const out = v.pnl >= 0 ? x + w + 6 > 596 : x - 6 < 44;
                  const lx = v.pnl >= 0 ? (out ? x + w - 6 : x + w + 6)
                                        : (out ? x + 6 : x - 6);
                  const anchor = v.pnl >= 0 ? (out ? 'end' : 'start')
                                            : (out ? 'start' : 'end');
                  return <text x={lx} y={i * 30 + 18} fontSize="11" textAnchor={anchor}
                               style={mono}
                               fill={out ? 'var(--paper)' : (v.pnl >= 0 ? UP : DOWN)}>{inr(v.pnl)}</text>;
                })()}
              </g>
            );
          })}
        </svg>
      </Panel>

      {/* 2 ── exits by reason */}
      <Panel title="Exits — by reason" sub="which exit machinery is earning and which is bleeding">
        <svg viewBox={`0 0 640 ${m.reason.length * 28 + 8}`} style={{ width: '100%', display: 'block' }}>
          <line x1="320" y1="0" x2="320" y2={m.reason.length * 28} stroke="var(--chart-zero)" />
          {m.reason.map(([k, v], i) => {
            const w = Math.max(3, Math.abs(v.pnl) / maxR * 290);
            const x = v.pnl >= 0 ? 320 : 320 - w;
            return (
              <g key={k}
                 onMouseMove={(e) => show(e, `<b>${k}</b><br/>${v.n} exit${v.n === 1 ? '' : 's'} · avg ${inr(v.pnl / v.n)}<br/>net <b>${inr(v.pnl)}</b>`)}
                 onMouseLeave={hide} style={{ cursor: 'help' }}>
                <rect x={x} y={i * 28 + 5} width={w} height={15} rx={3}
                      fill={v.pnl >= 0 ? 'var(--chart-up)' : 'var(--chart-down)'} />
                <text x={v.pnl >= 0 ? 314 : 326} y={i * 28 + 16.5} fontSize="10.5"
                      textAnchor={v.pnl >= 0 ? 'end' : 'start'} style={mono} fill="var(--ink-2)">
                  {k} ×{v.n}
                </text>
              </g>
            );
          })}
        </svg>
      </Panel>

      {/* 3 ── WHY: P&L by generator (strategy attribution) */}
      <Panel title="Why trades were taken — P&L by strategy" sub="generator attribution · hover for hit rate">
        {m.gen.length === 0
          ? <div style={{ fontSize: 12, color: MUT }}>no attributed exits yet in this view</div>
          : (() => { const maxG = Math.max(1, ...m.gen.map(([, v]) => Math.abs(v.pnl))); return (
          <svg viewBox={`0 0 640 ${m.gen.length * 28 + 8}`} style={{ width: '100%', display: 'block' }}>
            <line x1="320" y1="0" x2="320" y2={m.gen.length * 28} stroke="var(--chart-zero)" />
            {m.gen.map(([k, v], i) => {
              const w = Math.max(3, Math.abs(v.pnl) / maxG * 290);
              const x = v.pnl >= 0 ? 320 : 320 - w;
              return (
                <g key={k}
                   onMouseMove={(e) => show(e, `<b>${k}</b><br/>${v.n} closed · ${v.w} wins (${Math.round(100 * v.w / v.n)}%)<br/>net <b>${inr(v.pnl)}</b> · avg ${inr(v.pnl / v.n)}`)}
                   onMouseLeave={hide} style={{ cursor: 'help' }}>
                  <rect x={x} y={i * 28 + 5} width={w} height={15} rx={3}
                        fill={v.pnl >= 0 ? 'var(--chart-up)' : 'var(--chart-down)'} />
                  <text x={v.pnl >= 0 ? 314 : 326} y={i * 28 + 16.5} fontSize="10.5"
                        textAnchor={v.pnl >= 0 ? 'end' : 'start'} style={mono} fill="var(--ink-2)">
                    {k} ×{v.n}
                  </text>
                </g>
              );
            })}
          </svg> ); })()}
      </Panel>

      {/* 4 ── order flow by hour */}
      <Panel title="Order flow — by hour" sub="entries above the line, exits below · hover a column">
        <svg viewBox="0 0 640 120" style={{ width: '100%', display: 'block' }}>
          <line x1="16" y1="60" x2="624" y2="60" stroke="var(--chart-zero)" />
          {m.hours.map(([h, v]) => {
            const x = 16 + ((h - 9) * (608 / 15));
            const hi = Math.max(2, v.ins / maxH * 46);
            const lo = Math.max(2, v.outs / maxH * 46);
            return (
              <g key={h}
                 onMouseMove={(e) => show(e, `<b>${String(h).padStart(2, '0')}:00–${String(h + 1).padStart(2, '0')}:00</b><br/>${v.ins} entr${v.ins === 1 ? 'y' : 'ies'} · ${v.outs} exit${v.outs === 1 ? '' : 's'}<br/>realised <b>${inr(v.pnl)}</b>`)}
                 onMouseLeave={hide} style={{ cursor: 'help' }}>
                <rect x={x} y={60 - hi} width={22} height={hi} rx={2} fill="var(--chart-up)" opacity={0.85} />
                <rect x={x} y={61} width={22} height={lo} rx={2}
                      fill={v.pnl >= 0 ? 'var(--chart-up)' : 'var(--chart-down)'} opacity={0.55} />
                <text x={x + 11} y={116} fontSize="9" textAnchor="middle" fill={MUT} style={mono}>{h}</text>
              </g>
            );
          })}
        </svg>
      </Panel>
    </div>
  );
}
