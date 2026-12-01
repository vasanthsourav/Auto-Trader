// Per-generator P&L + conviction calibration (2026-08-03).
//
// Every signal generator pools into one strategy_id, so a losing generator hides
// inside a winning strategy — index-trend lost ₹49,510 unnoticed inside "Agentic
// Bounce + News", and it took a backtest to find rather than a glance at a
// dashboard. This is that glance.
//
// The calibration table is the more important half. It asks one question: does a
// generator's HIGH-conviction bucket actually win more than its low one? If not,
// that generator's conviction number is noise — and conviction drives the firing
// gate, the ranking, AND position size, so noise there is expensive. That exact
// check would have caught the index-trend bug months earlier; it was impossible
// before 2026-08-03 because conviction was never persisted on a trade.

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import { fmtCcy } from '../primitives/format';

interface GenRow {
  generator: string; trades: number; wins: number;
  winPct: number | null; pnl: number; avgPnl: number;
  avgConviction: number | null;
}
interface CalRow {
  generator: string; bucket: string; trades: number;
  wins: number; winPct: number | null; pnl: number;
}
interface Resp {
  success: boolean; days: number;
  generators: GenRow[]; calibration: CalRow[]; attributedTrades: number;
}

const PRE = '(pre-attribution)';
const tone = (n: number) => (n > 0 ? 'var(--up)' : n < 0 ? 'var(--down)' : 'var(--ink)');

export default function GeneratorPerformance() {
  const [d, setD] = useState<Resp | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    itb.get<Resp>('/api/generator-performance?days=90')
      .then((r) => { if (alive) setD(r); })
      .catch((e) => { if (alive) setErr(String(e?.message || e)); });
    return () => { alive = false; };
  }, []);

  if (err) return <Note>Couldn’t load generator performance — {err}</Note>;
  if (!d) return <Note>Loading…</Note>;

  const attributed = d.generators.filter((g) => g.generator !== PRE);
  const pre = d.generators.find((g) => g.generator === PRE);

  return (
    <div>
      <Head>P&amp;L by generator · last {d.days} days</Head>

      {attributed.length === 0 ? (
        // Honest empty state. Attribution began 2026-08-03 and CANNOT be
        // backfilled — old positions stored the reduced position dict, not the
        // signal, so the generator was never captured. Saying so beats an empty
        // table that reads like a bug.
        <Note>
          No attributed trades yet. Per-generator tracking started <b>3 Aug 2026</b> and
          fills in as trades close from here — it cannot be backfilled, because trades
          before that date never recorded which generator produced them.
          {pre && <> {pre.trades} earlier trade{pre.trades === 1 ? '' : 's'} are grouped
            as <i>pre-attribution</i>.</>}
        </Note>
      ) : (
        <Table
          cols={['Generator', 'Trades', 'Win %', 'Avg conviction', 'Avg P&L', 'Total P&L']}
          rows={attributed.map((g) => [
            <b>{g.generator}</b>,
            g.trades,
            g.winPct === null ? '—' : `${g.winPct}%`,
            g.avgConviction === null ? '—' : `${g.avgConviction.toFixed(1)}%`,
            <span style={{ color: tone(g.avgPnl) }}>{fmtCcy(g.avgPnl)}</span>,
            <b style={{ color: tone(g.pnl) }}>{fmtCcy(g.pnl)}</b>,
          ])}
        />
      )}

      {d.calibration.length > 0 && (
        <>
          <Head style={{ marginTop: 22 }}>Conviction calibration</Head>
          <div style={{ fontSize: 11.5, color: 'var(--mute)', marginBottom: 8, lineHeight: 1.55 }}>
            Win rate by the conviction the generator claimed. If the high bucket doesn’t
            beat the low one, that conviction number carries no information — and it
            drives the firing gate, the ranking <i>and</i> position size.
          </div>
          <Table
            cols={['Generator', 'Conviction', 'Trades', 'Win %', 'P&L']}
            rows={d.calibration.map((c) => [
              c.generator, c.bucket.replace(/^[a-d] /, ''), c.trades,
              c.winPct === null ? '—' : `${c.winPct}%`,
              <span style={{ color: tone(c.pnl) }}>{fmtCcy(c.pnl)}</span>,
            ])}
          />
        </>
      )}
    </div>
  );
}

function Head({ children, style }: { children: React.ReactNode; style?: React.CSSProperties }) {
  return (
    <div style={{
      fontSize: 10.5, fontWeight: 600, letterSpacing: '0.06em',
      textTransform: 'uppercase', color: 'var(--mute)', marginBottom: 8, ...style,
    }}>{children}</div>
  );
}

function Note({ children }: { children: React.ReactNode }) {
  return (
    <div style={{
      fontSize: 12.5, color: 'var(--mute)', lineHeight: 1.6,
      padding: '14px 16px', borderRadius: 10,
      background: 'var(--paper-2)', border: '1px solid var(--line)',
    }}>{children}</div>
  );
}

function Table({ cols, rows }: { cols: string[]; rows: React.ReactNode[][] }) {
  return (
    <div style={{ overflowX: 'auto' }}>
      <table style={{
        width: '100%', borderCollapse: 'collapse', fontSize: 12.5,
        fontVariantNumeric: 'tabular-nums',
      }}>
        <thead>
          <tr>{cols.map((c, i) => (
            <th key={c} style={{
              textAlign: i === 0 ? 'left' : 'right',
              fontSize: 10, fontWeight: 600, letterSpacing: '0.05em',
              textTransform: 'uppercase', color: 'var(--mute)',
              padding: '0 8px 7px', borderBottom: '1px solid var(--line)',
              whiteSpace: 'nowrap',
            }}>{c}</th>
          ))}</tr>
        </thead>
        <tbody>
          {rows.map((r, ri) => (
            <tr key={ri}>{r.map((cell, ci) => (
              <td key={ci} style={{
                textAlign: ci === 0 ? 'left' : 'right',
                padding: '8px', borderBottom: '1px solid var(--line)',
                whiteSpace: 'nowrap',
              }}>{cell}</td>
            ))}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
