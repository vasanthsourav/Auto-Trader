// SamcoStrategiesModal — opt-in catalog of curated Samco strategies.
import { userKey } from '../../lib/userStorage';
//
// Data comes from the recows.example.invalid proxy (paper-trade-api
// `/api/samco/recos/category-stats`). The upstream gives per-category
// stats (win rate %, avg gains %, holding period, counts) — we shape
// those into the design's strategy-card grid. Fields not in the
// upstream payload (Sharpe, max drawdown, backtest win rate, asset
// class, release date, opted-in user count) render as "—" until Samco
// exposes them.
//
// Opt-in state is local-only today (localStorage). Backend placeholder
// at POST /api/samco/recos/{id}/update lets us swap to a real call
// once Samco ships the opt-in API.

import { useEffect, useMemo, useState } from 'react';
import {
  getSamcoRecoStats, updateSamcoReco,
  type SamcoRecoCategory,
} from '../../lib/itbApi';

// A FUNCTION, not a const (2026-08-03): userKey() must be evaluated at CALL
// time. As a module-level constant it resolved once at import, so switching
// accounts without a full page reload would keep writing the old account's key.
const OPTED_IN_KEY = () => userKey('samco:opted-in-strategies');
// Per-category capital allocation in INR — { [categoryId]: amountInr }.
// Lives client-side until spec section 5 (auto-execution settings)
// moves to the server. The mock backend reads ``amountInr`` from each
// /entry call body and computes lots = floor(amount / lotCostInr), so
// every entry the user (or auto-executor) places honours the per-
// strategy budget set here.
// Per account (2026-08-03) — was browser-global, so a second account
// inherited the first account's allocations.
// A FUNCTION, not a const (2026-08-03): userKey() must be evaluated at CALL
// time. As a module-level constant it resolved once at import, so switching
// accounts without a full page reload would keep writing the old account's key.
const ALLOCATIONS_KEY = () => userKey('samco:strategy-allocations');

function readOptedIn(): Set<number> {
  try {
    const raw = localStorage.getItem(OPTED_IN_KEY());
    if (!raw) return new Set();
    const arr = JSON.parse(raw) as number[];
    return new Set(arr);
  } catch {
    return new Set();
  }
}

function writeOptedIn(s: Set<number>) {
  localStorage.setItem(OPTED_IN_KEY(), JSON.stringify([...s]));
  window.dispatchEvent(new CustomEvent('samco:opted-in-changed'));
}

export function readAllocations(): Record<number, number> {
  try {
    const raw = localStorage.getItem(ALLOCATIONS_KEY());
    if (!raw) return {};
    return JSON.parse(raw) as Record<number, number>;
  } catch {
    return {};
  }
}

export function writeAllocations(a: Record<number, number>) {
  localStorage.setItem(ALLOCATIONS_KEY(), JSON.stringify(a));
  window.dispatchEvent(new CustomEvent('samco:allocations-changed'));
}

export function setStrategyAllocation(categoryId: number, amountInr: number | null) {
  const a = readAllocations();
  if (amountInr == null || !Number.isFinite(amountInr) || amountInr <= 0) {
    delete a[categoryId];
  } else {
    a[categoryId] = Math.round(amountInr);
  }
  writeAllocations(a);
}

// Keyword-based asset-class inference from category name. The upstream
// doesn't carry an explicit asset class field; this best-effort tag
// powers the modal's filter buttons.
function inferAssetClass(name: string): 'Equity' | 'Options' | 'Futures' | 'ETF' {
  const n = name.toLowerCase();
  if (n.includes('etf')) return 'ETF';
  if (n.includes('future')) return 'Futures';
  if (n.includes('option') || n.includes('straddle') || n.includes('iron condor')) return 'Options';
  return 'Equity';
}

function fmtPct(n: number | null | undefined, d = 2): string {
  if (n == null || Number.isNaN(n)) return '—';
  const sign = n > 0 ? '+' : '';
  return `${sign}${n.toFixed(d)}%`;
}

function fmtPctPlain(n: number | null | undefined, d = 0): string {
  if (n == null || Number.isNaN(n)) return '—';
  return `${n.toFixed(d)}%`;
}

// Tiny sparkline. The upstream doesn't ship a time series — we draw a
// gentle synthetic curve tinted by overall performance so the card has
// a visual anchor. Replace with a real series when Samco exposes one.
function MiniSparkline({ trendUp }: { trendUp: boolean }) {
  const color = trendUp ? 'var(--up, #1aa260)' : 'var(--down, #d34141)';
  const seed = trendUp ? [20, 22, 18, 25, 23, 28, 26, 31, 33, 38] : [38, 35, 36, 32, 34, 30, 28, 26, 22, 19];
  const w = 200, h = 50;
  const max = Math.max(...seed), min = Math.min(...seed);
  const step = w / (seed.length - 1);
  const norm = (v: number) => h - ((v - min) / (max - min || 1)) * (h - 4) - 2;
  const path = seed.map((v, i) => `${i === 0 ? 'M' : 'L'} ${i * step} ${norm(v)}`).join(' ');
  const area = `${path} L ${w} ${h} L 0 ${h} Z`;
  return (
    <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none"
         style={{ width: '100%', height: 40, display: 'block' }}>
      <path d={area} fill={color} opacity={0.12} />
      <path d={path} stroke={color} strokeWidth={1.5} fill="none" />
    </svg>
  );
}

interface CardProps {
  c: SamcoRecoCategory;
  optedIn: boolean;
  onToggle: () => Promise<void> | void;
  onDetails: () => void;
}

function StrategyCard({ c, optedIn, onToggle, onDetails }: CardProps) {
  const assetClass = inferAssetClass(c.category_name);
  // Use annualized as the "CAGR"-equivalent, else fall back to average.
  const cagr = c.annualized_average_gains_pct ?? c.average_gains_pct;
  const trendUp = (cagr ?? 0) >= 0;
  const [pending, setPending] = useState(false);

  return (
    <div style={{
      border: '1px solid var(--line)',
      borderRadius: 12,
      padding: 16,
      background: 'var(--paper, #fff)',
      display: 'flex',
      flexDirection: 'column',
      gap: 12,
    }}>
      {/* Badge row */}
      <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
        <span style={{
          display: 'inline-flex', alignItems: 'center', gap: 4,
          fontSize: 10, fontWeight: 600, padding: '2px 8px', borderRadius: 99,
          background: 'color-mix(in oklab, var(--accent) 12%, var(--paper))',
          color: 'var(--accent, #e35b2d)',
          border: '1px solid color-mix(in oklab, var(--accent) 30%, transparent)',
        }}>
          <span style={{
            width: 14, height: 14, borderRadius: 3, background: 'var(--accent, #e35b2d)',
            color: 'var(--paper-2)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
            fontSize: 9, fontWeight: 700,
          }}>S</span>
          Samco
        </span>
        {(c.win_rate_pct ?? 0) >= 60 && (
          <span style={{
            fontSize: 10, fontWeight: 600, padding: '2px 8px', borderRadius: 99,
            background: 'color-mix(in oklab, var(--accent) 8%, var(--paper))',
            color: 'var(--accent-text)', letterSpacing: 0.5,
          }}>FEATURED</span>
        )}
      </div>

      {/* Title + meta */}
      <div>
        <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink)' }}>{c.category_name}</div>
        <div style={{ fontSize: 11, color: 'var(--mute)', marginTop: 4, display: 'flex', gap: 8 }}>
          <span style={{ textTransform: 'uppercase', letterSpacing: 0.5 }}>{assetClass}</span>
          <span>·</span>
          <span>{c.total_recos.toLocaleString()} recos</span>
          <span>·</span>
          <span>{c.average_holding_period != null ? `${c.average_holding_period.toFixed(1)}d avg hold` : 'holding —'}</span>
        </div>
      </div>

      {/* Mini sparkline + CAGR */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: 12, alignItems: 'center' }}>
        <MiniSparkline trendUp={trendUp} />
        <div style={{ textAlign: 'right' }}>
          <div style={{ fontSize: 10, color: 'var(--mute)' }}>CAGR</div>
          <div style={{
            fontSize: 16, fontWeight: 600,
            color: trendUp ? 'var(--up, #1aa260)' : 'var(--down, #d34141)',
            fontFeatureSettings: '"tnum"',
          }}>{fmtPct(cagr)}</div>
        </div>
      </div>

      {/* Stat grid */}
      <div style={{
        display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 8,
        fontFeatureSettings: '"tnum"',
      }}>
        <Stat label="Win rate (live)" value={fmtPctPlain(c.win_rate_pct)} />
        <Stat label="Win rate (backtest)" value="—" muted />
        <Stat label="Sharpe" value="—" muted />
        <Stat label="Max drawdown" value={c.total_avg_loss_pct != null ? fmtPct(c.total_avg_loss_pct) : '—'}
              valueColor={(c.total_avg_loss_pct ?? 0) < 0 ? 'var(--down)' : undefined} />
      </div>

      {/* Footer: details + opt-in */}
      <div style={{ display: 'flex', gap: 6, marginTop: 4 }}>
        <button onClick={onDetails} style={{
          flex: 1, padding: '8px 12px', fontSize: 12, fontWeight: 500,
          border: '1px solid var(--line)', background: 'transparent',
          color: 'var(--ink)', borderRadius: 8, cursor: 'pointer',
        }}>Details</button>
        <button
          disabled={pending}
          onClick={async () => {
            setPending(true);
            try { await onToggle(); } finally { setPending(false); }
          }}
          style={{
            flex: 1, padding: '8px 12px', fontSize: 12, fontWeight: 500,
            border: 'none', borderRadius: 8, cursor: 'pointer',
            background: optedIn
              ? 'color-mix(in oklab, var(--up, #1aa260) 12%, var(--paper))'
              : 'var(--accent, #e35b2d)',
            color: optedIn ? 'var(--up, #1aa260)' : 'var(--paper-2)',
            opacity: pending ? 0.6 : 1,
          }}>
          {pending ? '…' : optedIn ? '✓ Opted in' : 'Opt in'}
        </button>
      </div>
    </div>
  );
}

function Stat({ label, value, valueColor, muted }:
              { label: string; value: string; valueColor?: string; muted?: boolean }) {
  return (
    <div>
      <div style={{ fontSize: 10, color: 'var(--mute)' }}>{label}</div>
      <div style={{ fontSize: 13, fontWeight: 600,
                    color: valueColor || (muted ? 'var(--mute)' : 'var(--ink)') }}>{value}</div>
    </div>
  );
}

interface Props {
  open: boolean;
  onClose: () => void;
}

type AssetFilter = 'All' | 'Equity' | 'Options' | 'Futures' | 'ETF';
type SortKey = 'featured' | 'cagr' | 'winrate' | 'recos';
type ReleasedFilter = 'All time' | 'Last 1M' | 'Last 3M' | 'Last 6M';

// Maps the UI's "Released" filter into a days_back query param. The
// upstream returns categories with activity in the requested window
// only — "All time" is just a wide window (5 years).
const RELEASED_TO_DAYS: Record<ReleasedFilter, number> = {
  'All time': 1825,
  'Last 1M': 30,
  'Last 3M': 90,
  'Last 6M': 180,
};

export default function SamcoStrategiesModal({ open, onClose }: Props) {
  const [data, setData] = useState<SamcoRecoCategory[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [query, setQuery] = useState('');
  const [assetFilter, setAssetFilter] = useState<AssetFilter>('All');
  const [released, setReleased] = useState<ReleasedFilter>('All time');
  const [sort, setSort] = useState<SortKey>('featured');
  const [optedIn, setOptedIn] = useState<Set<number>>(readOptedIn());
  const [detailFor, setDetailFor] = useState<SamcoRecoCategory | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null); setLoading(true);
    getSamcoRecoStats({
      daysBack: RELEASED_TO_DAYS[released],
      pageSize: 100,
    }).then(r => {
      setData(r.categories);
    }).catch(e => setError(e?.message ?? 'Failed to load Samco strategies'))
      .finally(() => setLoading(false));
  }, [open, released]);

  const filtered = useMemo(() => {
    if (!data) return [];
    let xs = data;
    if (query.trim()) {
      const q = query.trim().toLowerCase();
      xs = xs.filter(c => c.category_name.toLowerCase().includes(q));
    }
    if (assetFilter !== 'All') {
      xs = xs.filter(c => inferAssetClass(c.category_name) === assetFilter);
    }
    return [...xs].sort((a, b) => {
      switch (sort) {
        case 'cagr': {
          const av = a.annualized_average_gains_pct ?? -Infinity;
          const bv = b.annualized_average_gains_pct ?? -Infinity;
          return bv - av;
        }
        case 'winrate': {
          const av = a.win_rate_pct ?? -Infinity;
          const bv = b.win_rate_pct ?? -Infinity;
          return bv - av;
        }
        case 'recos': return b.total_recos - a.total_recos;
        default: {
          // featured = win rate first, then total recos
          const aFeat = (a.win_rate_pct ?? 0) >= 60 ? 1 : 0;
          const bFeat = (b.win_rate_pct ?? 0) >= 60 ? 1 : 0;
          if (bFeat !== aFeat) return bFeat - aFeat;
          return b.total_recos - a.total_recos;
        }
      }
    });
  }, [data, query, assetFilter, sort]);

  const toggleOpt = async (c: SamcoRecoCategory) => {
    const next = new Set(optedIn);
    const isOptingIn = !next.has(c.id);

    // When opting IN, prompt for the per-strategy capital allocation
    // so every reco that fires under this category respects the user's
    // budget. The mock /entry endpoint reads `amountInr` from the
    // request body and computes lots = floor(amount / per-lot-cost).
    // Cancelling the prompt cancels the opt-in (consistent with the
    // requirement — opt-in without a budget is meaningless).
    if (isOptingIn) {
      const existing = readAllocations()[c.id];
      const raw = window.prompt(
        `Capital to allocate for "${c.category_name}" (₹):\n\n` +
        `When a reco fires under this strategy, lots will be computed as ` +
        `floor(this amount ÷ per-lot cost). Edit later from the dashboard.`,
        existing ? String(existing) : '30000'
      );
      if (raw == null) return;  // user hit Cancel
      const amount = Number(String(raw).replace(/[,\s₹]/g, ''));
      if (!Number.isFinite(amount) || amount < 1000) {
        window.alert('Please enter a valid amount (₹1,000 minimum).');
        return;
      }
      next.add(c.id);
      setStrategyAllocation(c.id, amount);
    } else {
      next.delete(c.id);
      // Opting out clears the allocation so a later opt-in re-prompts.
      setStrategyAllocation(c.id, null);
    }

    setOptedIn(next);
    writeOptedIn(next);
    try {
      await updateSamcoReco(c.id, { optedIn: next.has(c.id) });
    } catch {
      // placeholder route — ignore errors silently
    }
  };

  if (!open) return null;

  return (
    <div onClick={onClose} style={{
      position: 'fixed', inset: 0, zIndex: 1000,
      background: 'rgba(0,0,0,0.45)',
      display: 'flex', alignItems: 'center', justifyContent: 'center',
      padding: 24,
    }}>
      <div onClick={e => e.stopPropagation()} style={{
        background: 'var(--paper, #fff)', borderRadius: 16,
        width: 'min(1100px, 100%)', maxHeight: '85vh',
        display: 'flex', flexDirection: 'column', overflow: 'hidden',
        boxShadow: '0 20px 60px rgba(0,0,0,0.25)',
      }}>
        {/* Header */}
        <div style={{
          display: 'flex', alignItems: 'flex-start', gap: 12,
          padding: '16px 20px', borderBottom: '1px solid var(--line)',
        }}>
          <div style={{
            width: 32, height: 32, borderRadius: 8,
            background: 'var(--accent, #e35b2d)', color: 'var(--paper-2)',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            fontWeight: 700, fontSize: 14, flex: '0 0 auto',
          }}>S</div>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 16, fontWeight: 600, color: 'var(--ink)' }}>Samco strategies</div>
            <div style={{ fontSize: 12, color: 'var(--mute)', marginTop: 4 }}>
              Curated, research-backed strategies from Samco. Opt in to receive
              automated entry and exit signals in your paper trade account.
            </div>
          </div>
          <span style={{
            fontSize: 11, padding: '4px 10px', borderRadius: 99,
            background: 'color-mix(in oklab, var(--accent) 10%, var(--paper))',
            color: 'var(--accent-text)', fontWeight: 600,
          }}>{optedIn.size} active</span>
          <button onClick={onClose} aria-label="Close" style={{
            background: 'transparent', border: 'none', cursor: 'pointer',
            fontSize: 18, color: 'var(--mute)', padding: 4,
          }}>×</button>
        </div>

        {/* Filter row */}
        <div style={{
          display: 'flex', gap: 16, padding: '12px 20px',
          borderBottom: '1px solid var(--line)', flexWrap: 'wrap',
          alignItems: 'center',
        }}>
          <input
            value={query}
            onChange={e => setQuery(e.target.value)}
            placeholder="Search strategies, stocks, asset…"
            style={{
              flex: '1 1 240px', minWidth: 200, padding: '8px 12px',
              border: '1px solid var(--line)', borderRadius: 8,
              fontSize: 12, background: 'transparent', color: 'var(--ink)',
            }}
          />
          <FilterGroup label="ASSET CLASS" value={assetFilter} onChange={setAssetFilter}
            options={['All', 'Equity', 'Options', 'Futures', 'ETF']} />
          <FilterGroup label="RELEASED" value={released} onChange={setReleased}
            options={['All time', 'Last 1M', 'Last 3M', 'Last 6M']} />
          <div>
            <div style={{ fontSize: 10, color: 'var(--mute)', marginBottom: 4 }}>SORT BY</div>
            <select value={sort} onChange={e => setSort(e.target.value as SortKey)}
                    style={{
                      padding: '6px 10px', border: '1px solid var(--line)', borderRadius: 8,
                      fontSize: 12, background: 'transparent', color: 'var(--ink)',
                    }}>
              <option value="featured">Featured</option>
              <option value="cagr">CAGR</option>
              <option value="winrate">Win rate</option>
              <option value="recos">Total recos</option>
            </select>
          </div>
        </div>

        {/* Body */}
        <div style={{ flex: 1, overflowY: 'auto', padding: 20, background: 'var(--bg, #fafafa)' }}>
          {error && (
            <div style={{ padding: 20, color: 'var(--down)', fontSize: 12 }}>{error}</div>
          )}
          {!error && data == null && (
            <div style={{ padding: 20, color: 'var(--mute)', fontSize: 12 }}>Loading…</div>
          )}
          {!error && data && (
            <>
              <div style={{ fontSize: 12, color: 'var(--mute)', marginBottom: 12 }}>
                {filtered.length} {filtered.length === 1 ? 'strategy' : 'strategies'} found
                {loading && <span style={{ marginLeft: 8, opacity: 0.7 }}>· updating…</span>}
              </div>
              <div style={{
                display: 'grid', gap: 14,
                gridTemplateColumns: 'repeat(auto-fill, minmax(420px, 1fr))',
              }}>
                {filtered.map(c => (
                  <StrategyCard
                    key={`${c.id}-${c.strategy_id}`}
                    c={c}
                    optedIn={optedIn.has(c.id)}
                    onToggle={() => toggleOpt(c)}
                    onDetails={() => setDetailFor(c)}
                  />
                ))}
              </div>
              {filtered.length === 0 && (
                <div style={{ padding: 40, textAlign: 'center', color: 'var(--mute)', fontSize: 12 }}>
                  No strategies match your filters.
                </div>
              )}
            </>
          )}
        </div>
      </div>

      {/* Detail drawer */}
      {detailFor && (
        <div onClick={(e) => e.stopPropagation()} style={{
          position: 'fixed', right: 24, top: 80, bottom: 80, width: 360,
          background: 'var(--paper, #fff)', border: '1px solid var(--line)',
          borderRadius: 12, padding: 16, overflowY: 'auto', zIndex: 1100,
          boxShadow: '0 20px 60px rgba(0,0,0,0.25)',
        }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
            <div style={{ fontSize: 14, fontWeight: 600 }}>{detailFor.category_name}</div>
            <button onClick={() => setDetailFor(null)} style={{
              background: 'transparent', border: 'none', cursor: 'pointer',
              fontSize: 18, color: 'var(--mute)',
            }}>×</button>
          </div>
          <div style={{ fontSize: 11, color: 'var(--mute)', marginTop: 2 }}>
            strategy_id: {detailFor.strategy_id} · {inferAssetClass(detailFor.category_name)}
          </div>
          <div style={{ marginTop: 16, display: 'grid', gap: 8, fontSize: 12,
                        fontFeatureSettings: '"tnum"' }}>
            <Row label="Total recos" value={String(detailFor.total_recos)} />
            <Row label="Open"        value={`${detailFor.open_recos}  (profit ${detailFor.open_profit_recos} / loss ${detailFor.open_loss_recos})`} />
            <Row label="Closed"      value={`${detailFor.closed_recos}  (profit ${detailFor.closed_profit_recos} / loss ${detailFor.closed_loss_recos})`} />
            <Row label="Win rate"    value={fmtPctPlain(detailFor.win_rate_pct)} />
            <Row label="Avg gains"   value={fmtPct(detailFor.average_gains_pct)} />
            <Row label="Annualised"  value={fmtPct(detailFor.annualized_average_gains_pct)} />
            <Row label="Avg hold"    value={detailFor.average_holding_period != null ? `${detailFor.average_holding_period.toFixed(2)} d` : '—'} />
            <Row label="Avg profit %" value={fmtPct(detailFor.total_avg_profit_pct)} />
            <Row label="Avg loss %"   value={fmtPct(detailFor.total_avg_loss_pct)} />
          </div>
          <div style={{ marginTop: 16, fontSize: 10, color: 'var(--mute)' }}>
            Sharpe, max drawdown, backtest win rate and asset class are not
            currently exposed by the Samco upstream — these will populate
            automatically once the endpoint adds those fields.
          </div>
        </div>
      )}
    </div>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
      <span style={{ color: 'var(--mute)' }}>{label}</span>
      <span style={{ color: 'var(--ink)' }}>{value}</span>
    </div>
  );
}

function FilterGroup<T extends string>({ label, value, onChange, options }: {
  label: string; value: T; onChange: (v: T) => void; options: T[];
}) {
  return (
    <div>
      <div style={{ fontSize: 10, color: 'var(--mute)', marginBottom: 4 }}>{label}</div>
      <div style={{ display: 'flex', gap: 4, padding: 3, border: '1px solid var(--line)', borderRadius: 99 }}>
        {options.map(o => (
          <button key={o} onClick={() => onChange(o)} style={{
            fontSize: 11, padding: '4px 10px', borderRadius: 99,
            border: 'none', cursor: 'pointer',
            background: value === o ? 'var(--ink)' : 'transparent',
            color: value === o ? 'var(--paper)' : 'var(--ink-1)',
          }}>{o}</button>
        ))}
      </div>
    </div>
  );
}

// Exposed for the dashboard so its pill button can show the opted-in count.
export function useOptedInCount(): number {
  const [n, setN] = useState(() => readOptedIn().size);
  useEffect(() => {
    const upd = () => setN(readOptedIn().size);
    window.addEventListener('samco:opted-in-changed', upd);
    window.addEventListener('storage', upd);
    return () => {
      window.removeEventListener('samco:opted-in-changed', upd);
      window.removeEventListener('storage', upd);
    };
  }, []);
  return n;
}


// Resolves the opted-in IDs (localStorage) to the full SamcoRecoCategory
// objects so the dashboard can render real strategy cards (name, win
// rate, CAGR) without each consumer re-fetching the stats. Module-level
// cache lives for the page session so repeated mounts of the dashboard
// don't re-spend on the API. Re-renders on `samco:opted-in-changed`.

let _statsCache: SamcoRecoCategory[] | null = null;
let _statsPromise: Promise<SamcoRecoCategory[]> | null = null;

async function loadAllStats(): Promise<SamcoRecoCategory[]> {
  if (_statsCache) return _statsCache;
  if (_statsPromise) return _statsPromise;
  _statsPromise = (async () => {
    try {
      // pageSize: 100 matches what the modal itself fetches — without
      // this the backend defaults to 10, so any opted-in strategy
      // outside the first 10 silently dropped off the dashboard.
      const r = await getSamcoRecoStats({ daysBack: 1825, pageSize: 100 });
      _statsCache = r.categories ?? [];
      return _statsCache;
    } catch {
      _statsCache = [];
      return _statsCache;
    } finally {
      _statsPromise = null;
    }
  })();
  return _statsPromise;
}

export function useOptedInStrategies(): {
  loading: boolean;
  items: SamcoRecoCategory[];
} {
  const [ids, setIds] = useState<Set<number>>(() => readOptedIn());
  const [items, setItems] = useState<SamcoRecoCategory[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const all = await loadAllStats();
      if (cancelled) return;
      setItems(all.filter(c => ids.has(c.id)));
      setLoading(false);
    })();
    return () => { cancelled = true; };
  }, [ids]);

  useEffect(() => {
    const upd = () => setIds(readOptedIn());
    window.addEventListener('samco:opted-in-changed', upd);
    window.addEventListener('storage', upd);
    return () => {
      window.removeEventListener('samco:opted-in-changed', upd);
      window.removeEventListener('storage', upd);
    };
  }, []);

  return { loading, items };
}
