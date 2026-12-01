export function fmtNum(n: number | null | undefined, d = 2): string {
  if (n == null) return '—';
  const abs = Math.abs(n);
  if (abs >= 1e7) return (n / 1e7).toFixed(2) + ' Cr';
  if (abs >= 1e5) return (n / 1e5).toFixed(2) + ' L';
  if (abs >= 1e3) return n.toLocaleString(undefined, { maximumFractionDigits: d });
  return n.toFixed(d);
}

export function fmtCcy(n: number | null | undefined, ccy = '₹'): string {
  if (n == null || !Number.isFinite(n)) return ccy + '0';
  const sign = n < 0 ? '-' : '';
  return sign + ccy + fmtNum(Math.abs(n));
}

export function fmtPct(n: number | null | undefined, d = 2): string {
  // Null-safe: a missing number must not crash the whole panel with
  // "Cannot read properties of undefined (reading 'toFixed')" (2026-07-20).
  if (n == null || !Number.isFinite(n)) return '—';
  return (n > 0 ? '+' : '') + n.toFixed(d) + '%';
}
