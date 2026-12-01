/**
 * Admin · Standing — win ratio by day, week and month.
 *
 * WHY THIS TAB LEADS WITH EDGE, NOT WIN%.
 *
 * A win-rate column on its own is not a measure of profitability, and on this
 * book it has repeatedly pointed the wrong way. 13-Aug won 71.3% of 150 trades
 * and lost Rs 38,727. Zoom out and the pattern is the whole story of the last
 * two months:
 *
 *     July     win 44.5%   R:R 1.672   edge  +7.08   net  +Rs 534,718
 *     August   win 58.4%   R:R 0.396   edge -13.23   net  -Rs 361,718
 *
 * The win rate went UP by fourteen points while the book went from half a
 * million up to a third of a million down, because the average win collapsed.
 * So every row here carries the three numbers that decide profitability
 * together — R:R, the breakeven win% that R:R demands (100/(1+R:R)), and edge
 * (win% - breakeven). Edge is the only column that is a verdict, so it is the
 * one that gets the colour.
 *
 * Paper and live sit side by side and are never summed: paper measures the
 * strategy, live measures the money.
 */
import { useCallback, useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import '../../styles/admin.css';
import { WinRateMeter, EdgeColumns, ExitReasonBars, HourWheel } from './AdminCharts';

interface Row {
  bucket: string | null;
  trades: number; wins: number; losses: number; winPct: number;
  avgWin: number; avgLoss: number;
  rr: number | null; breakevenPct: number | null; edge: number | null;
  net: number;
}
interface GenRow extends Row { generator: string }
interface Resp {
  days: number; account: string; generator: string;
  day: { paper: Row[]; live: Row[] };
  week: { paper: Row[]; live: Row[] };
  month: { paper: Row[]; live: Row[] };
  byGenerator: GenRow[];
  byExitReason: { reason: string; net: number; trades: number; winPct: number }[];
  byHour: { hour: number; net: number; trades: number; winPct: number }[];
  quarantined: { trades: number; pnl: number; note: string };
}

type Grain = 'day' | 'week' | 'month';

const inr = (n: number) =>
  `${n < 0 ? '-' : ''}₹${Math.abs(Math.round(n)).toLocaleString('en-IN')}`;

/** Edge is the verdict, so it carries the colour. Everything else is context. */
const edgeColor = (e: number | null) =>
  e === null ? 'var(--a-mute)' : e > 0 ? 'var(--a-up)' : 'var(--a-down)';

function Table({ rows, grain, book }: { rows: Row[]; grain: Grain; book: string }) {
  if (!rows.length) {
    return (
      <div style={{ padding: '18px 4px', color: 'var(--a-mute)', fontSize: 12.5 }}>
        No closed {book} trades in this window.
      </div>
    );
  }
  // Shared dense-table spec (styles/admin.css): tabular figures, hairline
  // rules, sticky header, numerics right-aligned, first column left.
  const th: React.CSSProperties = {};
  const td: React.CSSProperties = {};
  return (
    <div className="a-tablewrap">
      <table className="a-table" style={{ minWidth: 660 }}>
        <thead>
          <tr>
            <th style={{ ...th, textAlign: 'left' }}>
              {grain === 'day' ? 'Day' : grain === 'week' ? 'Week of' : 'Month'}
            </th>
            <th style={th}>Trades</th>
            <th style={th}>W / L</th>
            <th style={th}>Win %</th>
            <th style={th}>Avg win</th>
            <th style={th}>Avg loss</th>
            <th style={th}>R:R</th>
            <th style={th} title="The win% this R:R requires just to break even">
              Breakeven
            </th>
            <th style={th} title="win% minus breakeven% — positive means the book earns">
              Edge
            </th>
            <th style={th}>Net</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.bucket ?? Math.random()}>
              <td style={{ ...td, textAlign: 'left', fontWeight: 600 }}>{r.bucket}</td>
              <td style={td}>{r.trades}</td>
              <td style={{ ...td, color: 'var(--a-mute)' }}>{r.wins} / {r.losses}</td>
              <td style={td}>{r.winPct.toFixed(1)}%</td>
              <td style={{ ...td, color: 'var(--a-up)' }}>{inr(r.avgWin)}</td>
              <td style={{ ...td, color: 'var(--a-down)' }}>{inr(r.avgLoss)}</td>
              <td style={td}>{r.rr === null ? '—' : r.rr.toFixed(2)}</td>
              <td style={{ ...td, color: 'var(--a-mute)' }}>
                {r.breakevenPct === null ? '—' : `${r.breakevenPct.toFixed(1)}%`}
              </td>
              <td style={{ ...td, fontWeight: 700, color: edgeColor(r.edge) }}>
                {r.edge === null ? '—' : `${r.edge > 0 ? '+' : ''}${r.edge.toFixed(2)}`}
              </td>
              <td style={{ ...td, fontWeight: 600, color: r.net >= 0 ? 'var(--a-up)' : 'var(--a-down)' }}>
                {inr(r.net)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function AdminStanding({ token }: { token: string }) {
  const [grain, setGrain] = useState<Grain>('day');
  const [days, setDays] = useState(90);
  const [account, setAccount] = useState('');
  const [accounts, setAccounts] = useState<string[]>([]);
  const [data, setData] = useState<Resp | null>(null);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    itb.get<{ accounts: { uid: string }[] }>(
      `/api/admin/accounts?deep=false&adminToken=${encodeURIComponent(token)}`)
      .then((r) => setAccounts((r.accounts || []).map((a) => a.uid)))
      .catch(() => { /* the filter is optional — never block the page on it */ });
  }, [token]);

  const load = useCallback(async () => {
    setBusy(true); setErr('');
    try {
      setData(await itb.get<Resp>(
        `/api/admin/win-ratio?days=${days}&account=${encodeURIComponent(account)}`
        + `&adminToken=${encodeURIComponent(token)}`));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }, [token, days, account]);

  useEffect(() => { void load(); }, [load]);

  const pill = (active: boolean): React.CSSProperties => ({
    font: 'inherit', fontSize: 12, fontWeight: 600, cursor: 'pointer',
    padding: '6px 13px', borderRadius: 8,
    color: active ? 'var(--a-surface)' : 'var(--a-ink-2)',
    background: active ? 'var(--a-ink)' : 'var(--a-surface)',
    border: `1px solid ${active ? 'var(--a-ink)' : 'var(--a-line)'}`,
  });

  const latest = data?.[grain]?.paper?.[0];

  return (
    <div>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 14 }}>
        {(['day', 'week', 'month'] as const).map((g) => (
          <button key={g} onClick={() => setGrain(g)} style={pill(grain === g)}>
            {g === 'day' ? 'Day wise' : g === 'week' ? 'Week wise' : 'Month wise'}
          </button>
        ))}
        <span style={{ width: 10 }} />
        <select value={account} onChange={(e) => setAccount(e.target.value)}
          style={{ font: 'inherit', fontSize: 12, padding: '5px 8px', borderRadius: 7,
            border: '1px solid var(--a-line)', background: 'var(--a-surface)', color: 'var(--a-ink)' }}>
          <option value="">All accounts</option>
          {accounts.map((a) => <option key={a} value={a}>{a}</option>)}
        </select>
        <select value={days} onChange={(e) => setDays(Number(e.target.value))}
          style={{ font: 'inherit', fontSize: 12, padding: '5px 8px', borderRadius: 7,
            border: '1px solid var(--a-line)', background: 'var(--a-surface)', color: 'var(--a-ink)' }}>
          {[30, 60, 90, 180, 365].map((d) => <option key={d} value={d}>Last {d} days</option>)}
        </select>
        <button onClick={() => void load()} style={pill(false)} disabled={busy}>
          {busy ? 'Loading…' : 'Refresh'}
        </button>
      </div>

      {/* The headline answers "where do we stand" in one line, and it is edge —
          not win%, which is the number that has been misleading us. */}
      {latest && (
        <div className={`a-card ${(latest.edge ?? 0) >= 0 ? 'a-card--up' : 'a-card--down'}`}
             style={{ display: 'flex', gap: 22, flexWrap: 'wrap',
                      alignItems: 'baseline', marginBottom: 16 }}>
          <div>
            <div style={{ fontSize: 9.5, textTransform: 'uppercase', letterSpacing: '.09em', color: 'var(--a-mute)', fontWeight: 700 }}>
              Latest {grain} · paper
            </div>
            <div style={{ fontSize: 15, fontWeight: 700 }}>{latest.bucket}</div>
          </div>
          <div>
            <div style={{ fontSize: 9.5, textTransform: 'uppercase', letterSpacing: '.09em', color: 'var(--a-mute)', fontWeight: 700 }}>
              Win rate
            </div>
            <div style={{ fontSize: 15, fontWeight: 700 }}>{latest.winPct.toFixed(1)}%</div>
          </div>
          <div>
            <div style={{ fontSize: 9.5, textTransform: 'uppercase', letterSpacing: '.09em', color: 'var(--a-mute)', fontWeight: 700 }}>
              Needs (breakeven)
            </div>
            <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--a-mute)' }}>
              {latest.breakevenPct === null ? '—' : `${latest.breakevenPct.toFixed(1)}%`}
            </div>
          </div>
          <div>
            <div style={{ fontSize: 9.5, textTransform: 'uppercase', letterSpacing: '.09em', color: 'var(--a-mute)', fontWeight: 700 }}>
              Edge
            </div>
            <div className="a-hero" style={{ color: edgeColor(latest.edge) }}>
              {latest.edge === null ? '—' : `${latest.edge > 0 ? '+' : ''}${latest.edge.toFixed(2)}`}
            </div>
          </div>
          <div style={{ flex: 1, minWidth: 220, fontSize: 11.5, color: 'var(--a-mute)', lineHeight: 1.45 }}>
            Edge = win% − breakeven%. A high win rate with a negative edge means
            the wins are too small to pay for the losses — which is exactly what
            August looks like.
          </div>
        </div>
      )}

      {err && (
        <div style={{ padding: '10px 14px', marginBottom: 12, borderRadius: 8, fontSize: 12.5,
          color: 'var(--a-down)', background: 'color-mix(in oklab, var(--a-down) 8%, transparent)',
          border: '1px solid color-mix(in oklab, var(--a-down) 25%, transparent)' }}>
          {err}
        </div>
      )}

      {data && (
        <>
          {/* The visual layer. Each form was chosen for the data's job — see
              AdminCharts.tsx. The tables below carry the same numbers, so
              nothing here is readable only as colour. */}
          <div style={{ display: 'grid', gap: 14,
                        gridTemplateColumns: 'repeat(auto-fit, minmax(330px, 1fr))',
                        marginBottom: 16 }}>
            {latest && (
              <div className="a-card">
                <div className="a-sectionhead">the gap that decides everything</div>
                <WinRateMeter winPct={latest.winPct} breakevenPct={latest.breakevenPct}
                              label={`latest ${grain} · win rate vs breakeven`} />
                <div className="a-muted" style={{ marginTop: 8, fontSize: 11.5, lineHeight: 1.45 }}>
                  The bar is what the book won; the line is what its reward-to-risk
                  <b> requires</b>. Short of the line means a losing system however
                  good the win rate looks.
                </div>
              </div>
            )}
            <div className="a-card">
              <div className="a-sectionhead">edge by {grain} · paper</div>
              <EdgeColumns rows={data[grain].paper} />
              <div className="a-muted" style={{ fontSize: 11.5 }}>
                Above the line earns, below it bleeds.
              </div>
            </div>
            {data.byExitReason?.length > 0 && (
              <div className="a-card">
                <div className="a-sectionhead">where the money goes · by exit</div>
                <ExitReasonBars rows={data.byExitReason} />
              </div>
            )}
            {data.byHour?.length > 0 && (
              <div className="a-card">
                <div className="a-sectionhead">when we trade · 24h dial</div>
                <HourWheel rows={data.byHour} />
              </div>
            )}
          </div>

          <h3 style={{ fontSize: 13, margin: '18px 0 6px' }}>Paper book</h3>
          <Table rows={data[grain].paper} grain={grain} book="paper" />

          <h3 style={{ fontSize: 13, margin: '22px 0 6px' }}>
            Live book <span style={{ fontWeight: 400, color: 'var(--a-mute)' }}>· real money</span>
          </h3>
          <Table rows={data[grain].live} grain={grain} book="live" />

          <h3 style={{ fontSize: 13, margin: '22px 0 6px' }}>
            By generator <span style={{ fontWeight: 400, color: 'var(--a-mute)' }}>
              · paper, last {data.days} days
            </span>
          </h3>
          <Table
            rows={data.byGenerator.map((g) => ({ ...g, bucket: g.generator }))}
            grain="day" book="paper" />

          {data.quarantined.trades > 0 && (
            <div style={{ marginTop: 18, padding: '10px 14px', borderRadius: 8,
              fontSize: 11.5, lineHeight: 1.5, color: 'var(--a-mute)',
              background: 'var(--a-surface)', border: '1px dashed var(--a-line)' }}>
              <strong style={{ color: 'var(--a-ink)' }}>
                {data.quarantined.trades} trades ({inr(data.quarantined.pnl)}) excluded
              </strong>{' '}
              — {data.quarantined.note}. They remain in the P&amp;L and in the
              database; they are kept out of these figures because they record a
              defect rather than a strategy outcome.
            </div>
          )}
        </>
      )}
    </div>
  );
}
