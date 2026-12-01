// Paper-trade symbol search. Type to autocomplete against the Samco
// symbol master (/api/samco3/search); pick a row to open the order
// drawer (equity → quote + BUY/SELL form; index / F&O underlying →
// quote + "View option chain" button that drops the OptionChainPanel).
//
// Designed as a slim row that sits at the top of the Paper Trade tab.

import { useEffect, useRef, useState } from 'react';
import { samcoSearch, type SamcoSearchRow } from '../../lib/itbApi';
import SymbolDrawer from './SymbolDrawer';

const OPTIONABLE_UNDERLYINGS = new Set([
  'NIFTY', 'BANKNIFTY', 'FINNIFTY', 'MIDCPNIFTY', 'SENSEX', 'BANKEX',
]);

export function isOptionable(row: SamcoSearchRow): boolean {
  const sn = (row.sn || '').toUpperCase();
  if (OPTIONABLE_UNDERLYINGS.has(sn)) return true;
  const inst = (row.inst || '').toLowerCase();
  // Most NSE equities have a corresponding F&O contract; the chain endpoint
  // will surface "no expiries" if not — let the user try.
  return inst === 'equity' || inst.includes('option') || inst.includes('future');
}

export default function SymbolSearchBar() {
  const [q, setQ] = useState('');
  const [results, setResults] = useState<SamcoSearchRow[]>([]);
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState<SamcoSearchRow | null>(null);
  const wrapRef = useRef<HTMLDivElement>(null);

  // Debounced search.
  useEffect(() => {
    if (!q.trim()) { setResults([]); return; }
    setLoading(true);
    const t = setTimeout(async () => {
      try {
        const rows = await samcoSearch(q, 12);
        setResults(rows);
      } catch (e) {
        console.warn('search failed', e);
        setResults([]);
      } finally {
        setLoading(false);
      }
    }, 250);
    return () => clearTimeout(t);
  }, [q]);

  // Click outside → close dropdown.
  useEffect(() => {
    function onDoc(e: MouseEvent) {
      if (!wrapRef.current) return;
      if (!wrapRef.current.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener('mousedown', onDoc);
    return () => document.removeEventListener('mousedown', onDoc);
  }, []);

  function pick(row: SamcoSearchRow) {
    setPicked(row);
    setOpen(false);
    setQ('');
  }

  return (
    <>
      <div ref={wrapRef} style={{ position: 'relative', flex: 1, maxWidth: 480 }}>
        <input
          value={q}
          onChange={e => { setQ(e.target.value); setOpen(true); }}
          onFocus={() => setOpen(true)}
          placeholder="Search a stock (e.g. RELIANCE, NIFTY, TCS) → quote + buy/sell"
          style={{
            width: '100%', height: 34, padding: '0 12px',
            border: '1px solid var(--line)', borderRadius: 'var(--radius-sm)',
            background: 'var(--paper-1)', color: 'var(--ink)',
            fontSize: 13, outline: 'none', boxSizing: 'border-box',
          }}
        />
        {open && q.trim() && (
          <div style={{
            position: 'absolute', top: '100%', left: 0, right: 0, marginTop: 4,
            background: 'var(--paper)', border: '1px solid var(--line)',
            borderRadius: 'var(--radius-sm)', maxHeight: 360, overflowY: 'auto',
            zIndex: 50, boxShadow: '0 4px 16px rgba(0,0,0,0.08)',
          }}>
            {loading && <div style={{ padding: 10, fontSize: 12, color: 'var(--mute)' }}>Searching…</div>}
            {!loading && results.length === 0 && (
              <div style={{ padding: 10, fontSize: 12, color: 'var(--mute)' }}>No matches.</div>
            )}
            {results.map((r, i) => {
              const label = r.sn || r.tsym || r.sym || '?';
              const meta = [r.exc, r.inst].filter(Boolean).join(' · ');
              return (
                <div
                  key={`${r.sym ?? r.tsym ?? label}-${i}`}
                  onClick={() => pick(r)}
                  style={{
                    padding: '8px 12px', cursor: 'pointer',
                    borderBottom: i < results.length - 1 ? '1px solid var(--line)' : 'none',
                    display: 'flex', alignItems: 'center', gap: 8,
                  }}
                  onMouseEnter={e => { (e.currentTarget as HTMLElement).style.background = 'var(--paper-2)'; }}
                  onMouseLeave={e => { (e.currentTarget as HTMLElement).style.background = 'transparent'; }}
                >
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: 13, fontWeight: 500 }}>{label}</div>
                    <div style={{ fontSize: 10, color: 'var(--mute)' }}>{meta}</div>
                  </div>
                  {isOptionable(r) && (
                    <span style={{
                      fontSize: 9, padding: '2px 6px', borderRadius: 99,
                      background: 'var(--accent-tint)', color: 'var(--ink)',
                      fontWeight: 500, letterSpacing: '0.04em', textTransform: 'uppercase',
                    }}>F&amp;O</span>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
      {picked && (
        <SymbolDrawer
          row={picked}
          onClose={() => setPicked(null)}
        />
      )}
    </>
  );
}
