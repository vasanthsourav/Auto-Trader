/**
 * Admin · Paper — every user's paper book in one place.
 *
 * The portal could show what each account held in REAL money but nothing about
 * its paper book, which is where almost all the activity is and where the
 * strategy is actually being measured: on 14-Aug the three accounts closed 60
 * paper trades against 7 real ones.
 *
 * WHY EDGE IS THE HEADLINE AND WIN RATE IS NOT. Every account here can show a
 * comfortable win rate while losing money, and on 14-Aug all three did:
 *
 *     AB10002   win 68.8%   avg win Rs 359   avg loss Rs 3,765   -Rs 14,882
 *
 * A 68.8% win rate at an R:R of 0.095 needs 91.3% to break even. So each card
 * carries R:R, the breakeven win rate it implies, and edge (win% - breakeven).
 * Edge is the only column that is a verdict, so it gets the size and the colour;
 * the win rate sits next to it precisely so the gap between them is visible.
 *
 * ONE hero figure per view (the book-wide day P&L) — a page with three competing
 * 34px numbers has no headline at all. Per-account totals step down to tile size.
 *
 * Read-only. Paper exits belong to the monitor, and an operator reaching for a
 * close button here is almost always looking at the real book by mistake.
 */
import { useCallback, useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import '../../styles/admin.css';

interface PaperPos {
  id: number; symbol: string; exchange?: string; side?: string;
  qty: number; entry: number; sl?: number | null; target?: number | null;
  ltp?: number | null; pnl?: number | null;
  generator?: string | null; convictionPct?: number | null;
  entryTime?: string | null; livePriced?: boolean;
}
interface PaperClosed {
  symbol: string; exchange?: string; side?: string; qty: number;
  entry: number; exit: number; exitReason?: string | null; pnl: number;
  generator?: string | null; convictionPct?: number | null;
  excluded?: boolean; entryTime?: string | null; exitTime?: string | null;
}
interface Stats {
  winPct: number | null; avgWin: number; avgLoss: number;
  rr: number | null; breakevenPct: number | null; edge: number | null;
  best: number; worst: number;
}
interface Acct {
  uid: string; positions: PaperPos[]; closed: PaperClosed[];
  openMtm: number; priced: number; closedToday: number;
  realisedToday: number; dayTotal: number; stats: Stats;
}
interface Resp { success: boolean; accounts: Acct[]; openTotal: number }

const inr = (n: number) =>
  `${n < 0 ? '-' : ''}₹${Math.abs(Math.round(n)).toLocaleString('en-IN')}`;
const dirClass = (n?: number | null) =>
  n == null ? 'a-flat' : n > 0 ? 'a-up' : n < 0 ? 'a-down' : 'a-flat';

/** Segment identity. The chip always carries its text label, which is the
 *  relief for aqua sitting below 3:1 on the light surface. */
function segOfRow(x: { exchange?: string; symbol?: string }): 'INDEX' | 'STOCK' | 'MCX' {
  const ex = (x.exchange || '').toUpperCase();
  const sym = (x.symbol || '').toUpperCase();
  if (ex === 'MCX' || /_MFO$/.test(sym)) return 'MCX';
  if (/^(NIFTY|BANKNIFTY|FINNIFTY|SENSEX|MIDCPNIFTY|BANKEX)/.test(sym)) return 'INDEX';
  return 'STOCK';
}
const SEG_CLASS = { INDEX: 'a-chip--index', STOCK: 'a-chip--stock', MCX: 'a-chip--mcx' } as const;

function Seg({ row }: { row: { exchange?: string; symbol?: string } }) {
  const s = segOfRow(row);
  return <span className={`a-chip ${SEG_CLASS[s]}`} style={{ marginLeft: 7 }}>{s}</span>;
}

/** A tinted block. The tint carries identity, the dark ink on top carries the
 *  value — that pairing is what makes the low-contrast accent hues legal, and
 *  it is why every tile keeps its text label. */
function Tile({ label, value, cls, tint, hero, title }: {
  label: string; value: string; cls?: string; tint?: string;
  hero?: boolean; title?: string;
}) {
  return (
    <div className={`a-tile ${tint ? `a-tile--${tint}` : ''}`}
         title={title} style={{ cursor: title ? 'help' : undefined }}>
      <div className="a-tile-label">{label}</div>
      <div className={`${hero ? 'a-hero' : 'a-tile-value'} ${cls || ''}`}>{value}</div>
    </div>
  );
}

export default function AdminPaper({ token }: { token: string }) {
  const [data, setData] = useState<Acct[] | null>(null);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [seg, setSeg] = useState('');

  const load = useCallback(async () => {
    setBusy(true); setErr('');
    try {
      const r = await itb.get<Resp>(
        `/api/admin/paper-positions?adminToken=${encodeURIComponent(token)}`);
      setData(r.accounts || []);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally { setBusy(false); }
  }, [token]);

  useEffect(() => {
    void load();
    const id = setInterval(() => void load(), 20000);
    return () => clearInterval(id);
  }, [load]);

  const segOk = (x: { exchange?: string; symbol?: string }) =>
    !seg || segOfRow(x) === seg;

  const totals = (data || []).reduce(
    (a, x) => ({ open: a.open + x.positions.length,
                 closed: a.closed + x.closedToday,
                 day: a.day + x.dayTotal }),
    { open: 0, closed: 0, day: 0 });

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
        <div className="a-muted" style={{ maxWidth: 560, lineHeight: 1.45 }}>
          Every user&apos;s paper book — open positions live-priced, plus everything
          closed today. Paper is the measurement book, so <b>edge</b> is the number
          to read: a high win rate with a negative edge means the wins are too
          small to pay for the losses.
        </div>
        <select className="a-select" value={seg} style={{ marginLeft: 'auto' }}
          onChange={(e) => setSeg(e.target.value)}>
          <option value="">All segments</option>
          <option value="INDEX">Index</option>
          <option value="STOCK">Stock</option>
          <option value="MCX">MCX</option>
        </select>
        <button className="a-btn" onClick={() => void load()} disabled={busy}>
          {busy ? 'Loading…' : 'Refresh'}
        </button>
      </div>

      {err && (
        <div className="a-card a-card--down">
          <span className="a-status"><i className="a-dot a-dot--critical" />{err}</span>
        </div>
      )}

      {/* The one hero on this view. */}
      {data && (
        <div className={`a-card ${totals.day >= 0 ? 'a-card--up' : 'a-card--down'}`}>
          <div className="a-tiles">
            <Tile label="paper day P&L" value={inr(totals.day)}
                  cls={dirClass(totals.day)} hero
                  tint={totals.day >= 0 ? 'up' : 'down'} />
            <Tile label="accounts" value={String(data.length)} tint="c4" />
            <Tile label="open now" value={String(totals.open)} tint="c1" />
            <Tile label="closed today" value={String(totals.closed)} tint="c3" />
          </div>
        </div>
      )}

      {data?.map((a) => {
        const s = a.stats;
        const pos = a.positions.filter(segOk);
        const cls = a.closed.filter(segOk);
        const isOpen = open[a.uid] ?? true;
        const rail = a.dayTotal > 0 ? 'a-card--up'
                   : a.dayTotal < 0 ? 'a-card--down' : 'a-card--neutral';
        return (
          <div key={a.uid} className={`a-card ${rail}`}>
            <div className="a-tiles">
              <div style={{ fontSize: 15, fontWeight: 800, letterSpacing: '-.01em' }}>
                {a.uid}
              </div>
              <span className="a-chip a-chip--paper">paper</span>
              <Tile label="day P&L" value={inr(a.dayTotal)} cls={dirClass(a.dayTotal)}
                    tint={a.dayTotal >= 0 ? 'up' : 'down'} />
              <Tile label="edge"
                    value={s.edge != null ? `${s.edge > 0 ? '+' : ''}${s.edge}` : '—'}
                    cls={dirClass(s.edge)} tint={(s.edge ?? 0) >= 0 ? 'up' : 'down'}
                    title="win% − breakeven%. Positive means the book earns." />
              <Tile label="win rate" value={s.winPct != null ? `${s.winPct}%` : '—'} tint="c1" />
              <Tile label="needs" value={s.breakevenPct != null ? `${s.breakevenPct}%` : '—'}
                    tint="c6"
                    title="the win rate this R:R requires just to break even" />
              <Tile label="R:R" value={s.rr != null ? String(s.rr) : '—'} tint="c4" />
              <Tile label="avg win" value={inr(s.avgWin)} cls="a-up" tint="c3" />
              <Tile label="avg loss" value={inr(s.avgLoss)} cls="a-down" tint="c2" />
              <Tile label="open" value={String(pos.length)} tint="c5" />
              <Tile label="closed" value={String(cls.length)} />
              <button className="a-btn" style={{ marginLeft: 'auto' }}
                onClick={() => setOpen((o) => ({ ...o, [a.uid]: !isOpen }))}>
                {isOpen ? '▾ hide trades' : '▸ show trades'}
              </button>
            </div>

            {/* The open section is ALWAYS rendered, even at zero. This book
                turns over fast — 27 trades opened and closed on 18-Aug with
                none held at any moment I looked — so an absent section reads
                as a broken panel rather than as an empty one. Say it. */}
            {isOpen && pos.length === 0 && (
              <div style={{ marginTop: 14 }}>
                <div className="a-sectionhead">open · 0</div>
                <div className="a-muted" style={{ padding: '10px 2px', lineHeight: 1.5 }}>
                  Nothing open right now{seg ? ` in ${seg}` : ''}.
                  {cls.length > 0 && (
                    <> {cls.length} closed today — this book round-trips within
                    the session, so open is often zero between entries.</>
                  )}
                </div>
              </div>
            )}
            {isOpen && pos.length > 0 && (
              <div style={{ marginTop: 14 }}>
                <div className="a-sectionhead">open · {pos.length}</div>
                <div className="a-tablewrap">
                  <table className="a-table" style={{ minWidth: 620 }}>
                    <thead><tr>
                      <th>Contract</th><th>Qty</th><th>Entry</th><th>LTP</th>
                      <th>P&L</th><th>Stop</th><th>Target</th><th style={{ textAlign: 'left' }}>Generator</th>
                    </tr></thead>
                    <tbody>
                      {pos.map((p) => (
                        <tr key={p.id}>
                          <td className="a-strong">{p.symbol}<Seg row={p} /></td>
                          <td className="a-num">{p.qty}</td>
                          <td className="a-num">{p.entry.toFixed(2)}</td>
                          <td className="a-num">{p.ltp != null ? p.ltp.toFixed(2) : '—'}</td>
                          <td className={`a-num a-strong ${dirClass(p.pnl)}`}>
                            {p.pnl != null ? inr(p.pnl) : '—'}
                          </td>
                          <td className="a-num a-down">{p.sl != null ? p.sl.toFixed(2) : '—'}</td>
                          <td className="a-num a-up">{p.target != null ? p.target.toFixed(2) : '—'}</td>
                          <td style={{ textAlign: 'left' }} className="a-muted">
                            {p.generator || '—'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {isOpen && cls.length > 0 && (
              <div style={{ marginTop: 16 }}>
                <div className="a-sectionhead">closed today · {cls.length}</div>
                <div className="a-tablewrap" style={{ maxHeight: 420, overflowY: 'auto' }}>
                  <table className="a-table" style={{ minWidth: 700 }}>
                    <thead><tr>
                      <th>Contract</th><th>Qty</th><th>Entry</th><th>Exit</th><th>P&L</th>
                      <th style={{ textAlign: 'left' }}>Why it closed</th>
                      <th style={{ textAlign: 'left' }}>Generator</th>
                    </tr></thead>
                    <tbody>
                      {cls.map((c, i) => (
                        <tr key={i}>
                          <td className="a-strong">
                            {c.symbol}<Seg row={c} />
                            {/* Quarantined rows still show — they are real paper
                                outcomes and the P&L must reconcile — but they are
                                marked, because they are excluded from learning. */}
                            {c.excluded && (
                              <span className="a-chip" title="stop never fired — excluded from learning"
                                    style={{ marginLeft: 6, color: 'var(--a-warn)' }}>excl</span>
                            )}
                          </td>
                          <td className="a-num">{c.qty}</td>
                          <td className="a-num">{c.entry.toFixed(2)}</td>
                          <td className="a-num">{c.exit.toFixed(2)}</td>
                          <td className={`a-num a-strong ${dirClass(c.pnl)}`}>{inr(c.pnl)}</td>
                          <td style={{ textAlign: 'left' }}>{c.exitReason || '—'}</td>
                          <td style={{ textAlign: 'left' }} className="a-muted">
                            {c.generator || '—'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {isOpen && !pos.length && !cls.length && (
              <div className="a-muted" style={{ marginTop: 10 }}>
                Nothing open and nothing closed today
                {seg ? ` in ${seg}` : ''} for this account.
              </div>
            )}
          </div>
        );
      })}

      {data && !data.length && (
        <div className="a-card a-muted">No paper activity yet today.</div>
      )}
    </div>
  );
}
