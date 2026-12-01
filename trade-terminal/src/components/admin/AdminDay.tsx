/**
 * Admin · Day — what the system actually did for one account today.
 *
 * The portal could show an account's CURRENT positions and settings but nothing
 * about its DAY: no entries, no exits, no reasons, no per-generator breakdown.
 * So "what did the system do for this user today?" — the question an operator
 * most often needs answered — could only be answered by reading the database by
 * hand. This closes that.
 *
 * Read-only by design. Acting on a position stays in the Accounts tab, so an
 * admin reviewing history cannot fat-finger a trade.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { itb } from '../../lib/itbApi';

interface DayRow {
  symbol: string; side?: string; qty?: number;
  entry?: number | null; exit?: number | null; ltp?: number | null;
  pnl?: number | null; unrealised?: number | null;
  status?: string; exitReason?: string | null; why?: string | null;
  generator?: string | null; conviction?: number | null; thesis?: string | null;
  openedAt?: string | null; closedAt?: string | null;
  entryTime?: string | null; exitTime?: string | null;
  product?: string | null; exchange?: string | null;
}
interface GenRow { generator: string; book?: 'live' | 'paper';
                   trades: number; wins: number; pnl: number }
interface BookStats {
  trades: number; wins: number; losses: number; winPct: number | null;
  avgWin: number | null; avgLoss: number | null;
  best: number | null; worst: number | null;
  rr: number | null; breakevenPct: number | null; edgePts: number | null;
  total: number;
}
interface DayResp {
  uid: string;
  summary: {
    liveClosed: number; liveOpen: number; livePnl: number;
    liveEngineClosed?: number; liveEnginePnl?: number;
    liveAdoptedClosed?: number; liveAdoptedPnl?: number;
    paperClosed: number; paperPnl: number; paperOpen: number; paperUnrealised: number;
  };
  byGenerator: GenRow[];
  stats?: { engine: BookStats; manual: BookStats; paper: BookStats };
  live: DayRow[]; paperClosed: DayRow[]; paperOpen: DayRow[];
}

const money = (n?: number | null) =>
  n == null ? '—' : `${n < 0 ? '−' : ''}₹${Math.abs(n).toLocaleString('en-IN',
    { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

// Timestamps arrive as UTC. Render in IST explicitly rather than relying on the
// browser's zone — the same class of bug made fresh news read as "6h ago".
const hhmm = (iso?: string | null) => {
  if (!iso) return '—';
  const d = new Date(/(?:Z|[+-]\d{2}:?\d{2})$/.test(iso) ? iso : `${iso.replace(' ', 'T')}Z`);
  return isNaN(d.getTime()) ? '—'
    : d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit',
                                      hour12: false, timeZone: 'Asia/Kolkata' });
};

const REFRESH_MS = 8000;

export default function AdminDay({ token }: { token: string }) {
  const [accounts, setAccounts] = useState<string[]>([]);
  const [target, setTarget] = useState('');
  const [data, setData] = useState<DayResp | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    itb.get<{ accounts: { uid: string }[] }>(
      `/api/admin/accounts?deep=false&adminToken=${encodeURIComponent(token)}`)
      .then(r => {
        const ids = (r.accounts ?? []).map(a => a.uid);
        setAccounts(ids);
        if (ids.length && !target) setTarget(ids[0]);
      })
      .catch(e => setErr((e as Error).message));
  }, [token]);   // eslint-disable-line react-hooks/exhaustive-deps

  // AUTO-REFRESH (2026-08-13). This tab had no polling at all — it loaded once
  // on mount and then sat frozen, so an operator watching the day's trades saw
  // nothing after an order filled unless they hit Refresh by hand. That is the
  // one screen whose whole job is "what just happened".
  //
  // `silent` refreshes skip the busy flag so the table does not flicker every
  // cycle, and a failed silent refresh KEEPS the last good data on screen
  // rather than blanking the page on one bad response — a transient error must
  // not erase the day. Only the manual button shows state and clears data.
  const inFlight = useRef(false);
  const load = useCallback(async (silent = false) => {
    if (!target || inFlight.current) return;
    inFlight.current = true;
    if (!silent) { setBusy(true); setErr(null); }
    try {
      setData(await itb.get<DayResp>(
        `/api/admin/day?target=${encodeURIComponent(target)}&adminToken=${encodeURIComponent(token)}`));
      if (silent) setErr(null);
    } catch (e) {
      setErr((e as Error).message);
      if (!silent) setData(null);
    } finally {
      if (!silent) setBusy(false);
      inFlight.current = false;
    }
  }, [target, token]);

  useEffect(() => {
    load();
    const id = setInterval(() => load(true), REFRESH_MS);
    return () => clearInterval(id);
  }, [load]);

  const card: React.CSSProperties = {
    background: 'var(--paper-2)', border: '1px solid var(--rule, #e3e7ee)',
    borderRadius: 12, padding: '12px 14px',
  };
  const th: React.CSSProperties = {
    textAlign: 'left', fontSize: 10, fontWeight: 700, letterSpacing: '.05em',
    textTransform: 'uppercase', color: 'var(--mute)', padding: '0 8px 6px',
    borderBottom: '1.5px solid var(--rule, #e3e7ee)', whiteSpace: 'nowrap',
  };
  const td: React.CSSProperties = {
    padding: '7px 8px', borderBottom: '1px solid var(--rule, #e3e7ee)',
    fontVariantNumeric: 'tabular-nums', verticalAlign: 'top',
  };
  const pnlColor = (n?: number | null) =>
    n == null ? 'var(--mute)' : n >= 0 ? 'var(--up, #0b7a5e)' : 'var(--down, #b8352c)';

  const s = data?.summary;

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
        <select value={target} onChange={e => setTarget(e.target.value)}
          style={{ font: 'inherit', fontSize: 13, padding: '7px 10px', borderRadius: 8,
                   border: '1px solid var(--rule, #e3e7ee)', background: 'var(--paper)',
                   color: 'var(--ink)' }}>
          {accounts.map(a => <option key={a} value={a}>{a}</option>)}
        </select>
        {/* () => load() deliberately: onClick passes the MouseEvent as the
            first argument, which would land in `silent` and make the manual
            button do a silent refresh that never clears a stale error. */}
        <button onClick={() => load()} disabled={busy}
          style={{ font: 'inherit', fontSize: 12.5, fontWeight: 600, cursor: 'pointer',
                   padding: '7px 14px', borderRadius: 8, border: '1px solid var(--rule)',
                   background: 'var(--paper)', color: 'var(--ink)' }}>
          {busy ? 'Loading…' : 'Refresh'}
        </button>
        {err && <span style={{ fontSize: 12, color: 'var(--down)' }}>{err}</span>}
      </div>

      {s && (
        <div style={{ display: 'grid', gap: 10,
                      gridTemplateColumns: 'repeat(auto-fit,minmax(150px,1fr))' }}>
          {[
            // Engine vs operator, split (2026-08-12). One blended "live P&L"
            // mixed the engine's trades with positions the operator opened by
            // hand at the broker, so the number could not answer the only
            // question this panel is for: is the ENGINE making money?
            ['Engine closed', String(s.liveEngineClosed ?? s.liveClosed), null],
            ['Engine P&L', money(s.liveEnginePnl ?? s.livePnl), s.liveEnginePnl ?? s.livePnl],
            ['Manual closed', String(s.liveAdoptedClosed ?? 0), null],
            ['Manual P&L', money(s.liveAdoptedPnl ?? 0), s.liveAdoptedPnl ?? 0],
            ['Live total', money(s.livePnl), s.livePnl],
            ['Paper closed', String(s.paperClosed), null],
            ['Paper P&L', money(s.paperPnl), s.paperPnl],
            ['Paper open', String(s.paperOpen), null],
            ['Unrealised', money(s.paperUnrealised), s.paperUnrealised],
          ].map(([l, v, n]) => (
            <div key={l as string} style={card}>
              <div style={{ fontSize: 10, letterSpacing: '.06em', textTransform: 'uppercase',
                            color: 'var(--mute)' }}>{l}</div>
              <div style={{ fontSize: 19, fontWeight: 700, marginTop: 2,
                            fontVariantNumeric: 'tabular-nums',
                            color: n == null ? 'var(--ink)' : pnlColor(n as number) }}>{v}</div>
            </div>
          ))}
        </div>
      )}

      {data?.stats && (
        <div style={card}>
          <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 2 }}>
            Win / loss profile
          </div>
          <div style={{ fontSize: 11, color: 'var(--mute)', marginBottom: 8 }}>
            R:R is avg win ÷ avg loss. <b>Breakeven</b> is the win rate that R:R needs
            just to break even — <b>edge</b> is how far above it you actually are.
            A negative edge loses money however high the win rate.
          </div>
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12.5,
                            minWidth: 720 }}>
              <thead><tr>
                {['Book', 'Trades', 'W / L', 'Win %', 'Avg win', 'Avg loss',
                  'Best', 'Worst', 'R:R', 'Breakeven', 'Edge', 'Total'].map(h => (
                  <th key={h} style={th}>{h}</th>
                ))}
              </tr></thead>
              <tbody>
                {([['Engine (real)', data.stats.engine],
                   ['Manual (real)', data.stats.manual],
                   ['Paper', data.stats.paper]] as [string, BookStats][])
                  .filter(([, st]) => st && st.trades > 0)
                  .map(([label, st]) => (
                  <tr key={label}>
                    <td style={{ ...td, fontWeight: 650 }}>{label}</td>
                    <td style={td}>{st.trades}</td>
                    <td style={td}>
                      <span style={{ color: 'var(--up, #0b7a5e)' }}>{st.wins}</span>
                      {' / '}
                      <span style={{ color: 'var(--down, #b8352c)' }}>{st.losses}</span>
                    </td>
                    <td style={td}>{st.winPct == null ? '—' : `${st.winPct}%`}</td>
                    <td style={{ ...td, color: 'var(--up, #0b7a5e)' }}>{money(st.avgWin)}</td>
                    <td style={{ ...td, color: 'var(--down, #b8352c)' }}>{money(st.avgLoss)}</td>
                    <td style={{ ...td, color: 'var(--up, #0b7a5e)' }}>{money(st.best)}</td>
                    <td style={{ ...td, color: 'var(--down, #b8352c)' }}>{money(st.worst)}</td>
                    <td style={{ ...td, fontWeight: 700 }}>{st.rr == null ? '—' : st.rr.toFixed(2)}</td>
                    <td style={td}>{st.breakevenPct == null ? '—' : `${st.breakevenPct}%`}</td>
                    <td style={{ ...td, fontWeight: 700,
                                 color: st.edgePts == null ? 'var(--mute)'
                                   : st.edgePts >= 0 ? 'var(--up, #0b7a5e)' : 'var(--down, #b8352c)' }}>
                      {st.edgePts == null ? '—' : `${st.edgePts > 0 ? '+' : ''}${st.edgePts} pts`}
                    </td>
                    <td style={{ ...td, color: pnlColor(st.total), fontWeight: 700 }}>
                      {money(st.total)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {!!data?.byGenerator?.length && (
        <div style={card}>
          <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 8 }}>
            Which brain produced the day
          </div>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12.5 }}>
            <thead><tr>
              <th style={th}>Generator</th><th style={th}>Book</th><th style={th}>Trades</th>
              <th style={th}>Wins</th><th style={th}>P&amp;L</th>
            </tr></thead>
            <tbody>
              {data.byGenerator.map(g => (
                <tr key={`${g.generator}:${g.book ?? 'paper'}`}>
                  <td style={td}>{g.generator}</td>
                  <td style={td}>
                    <span style={{
                      fontSize: 10, fontWeight: 700, padding: '1px 7px', borderRadius: 999,
                      color: g.book === 'live' ? 'var(--down)' : 'var(--mute)',
                      border: `1px solid ${g.book === 'live'
                        ? 'color-mix(in oklab, var(--down) 35%, transparent)' : 'var(--rule, #e3e7ee)'}`,
                    }}>{g.book === 'live' ? 'REAL' : 'paper'}</span>
                  </td>
                  <td style={td}>{g.trades}</td>
                  <td style={td}>{g.wins}</td>
                  <td style={{ ...td, color: pnlColor(g.pnl), fontWeight: 600 }}>{money(g.pnl)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <Section title={`Live trades today (${data?.live?.length ?? 0})`}
               rows={data?.live ?? []} th={th} td={td} pnlColor={pnlColor}
               timeIn={r => hhmm(r.openedAt)} timeOut={r => hhmm(r.closedAt)}
               reason={r => r.exitReason || r.status} note={r => r.why} />

      <Section title={`Paper closed today (${data?.paperClosed?.length ?? 0})`}
               rows={data?.paperClosed ?? []} th={th} td={td} pnlColor={pnlColor}
               timeIn={r => hhmm(r.entryTime)} timeOut={r => hhmm(r.exitTime)}
               reason={r => r.exitReason}
               note={r => [r.generator, r.conviction ? `${r.conviction.toFixed(0)}%` : null,
                           r.thesis].filter(Boolean).join(' · ')} />

      <Section title={`Paper still open (${data?.paperOpen?.length ?? 0})`}
               rows={data?.paperOpen ?? []} th={th} td={td} pnlColor={pnlColor}
               timeIn={r => hhmm(r.entryTime)} timeOut={() => '—'}
               reason={r => `${r.product ?? ''} ${r.exchange ?? ''}`.trim()}
               note={r => [r.generator, r.conviction ? `${r.conviction.toFixed(0)}%` : null]
                            .filter(Boolean).join(' · ')}
               useUnrealised />
    </div>
  );
}

function Section({ title, rows, th, td, pnlColor, timeIn, timeOut, reason, note, useUnrealised }: {
  title: string; rows: DayRow[];
  th: React.CSSProperties; td: React.CSSProperties;
  pnlColor: (n?: number | null) => string;
  timeIn: (r: DayRow) => string; timeOut: (r: DayRow) => string;
  reason: (r: DayRow) => string | null | undefined;
  note: (r: DayRow) => string | null | undefined;
  useUnrealised?: boolean;
}) {
  return (
    <div style={{ background: 'var(--paper-2)', border: '1px solid var(--rule, #e3e7ee)',
                  borderRadius: 12, padding: '12px 14px' }}>
      <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 8 }}>{title}</div>
      {!rows.length ? (
        <div style={{ fontSize: 12, color: 'var(--mute)' }}>Nothing today.</div>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12.5 }}>
            <thead><tr>
              <th style={th}>In</th><th style={th}>Out</th><th style={th}>Contract</th>
              <th style={th}>Side</th><th style={th}>Qty</th><th style={th}>Entry</th>
              <th style={th}>Exit / LTP</th><th style={th}>P&amp;L</th>
              <th style={th}>Reason</th><th style={th}>Detail</th>
            </tr></thead>
            <tbody>
              {rows.map((r, i) => {
                const p = useUnrealised ? r.unrealised : r.pnl;
                return (
                  <tr key={i}>
                    <td style={td}>{timeIn(r)}</td>
                    <td style={td}>{timeOut(r)}</td>
                    <td style={{ ...td, fontWeight: 600 }}>{r.symbol}</td>
                    <td style={td}>{r.side ?? '—'}</td>
                    <td style={td}>{r.qty ?? '—'}</td>
                    <td style={td}>{r.entry?.toFixed(2) ?? '—'}</td>
                    <td style={td}>{(r.exit ?? r.ltp)?.toFixed(2) ?? '—'}</td>
                    <td style={{ ...td, color: pnlColor(p), fontWeight: 600 }}>
                      {p == null ? '—' : money(p)}
                    </td>
                    <td style={{ ...td, color: 'var(--mute)' }}>{reason(r) || '—'}</td>
                    <td style={{ ...td, color: 'var(--mute)', maxWidth: 280 }}>{note(r) || '—'}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
