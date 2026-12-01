// Per-user localStorage (2026-08-03).
//
// THE BUG THIS FIXES: several keys held per-USER state but were named globally —
// `tt.intraday.paper.2026-08-03`, `tt.goals.saved`, `samco:strategy-allocations`
// and friends. localStorage is per-BROWSER, not per-account, so signing into a
// second account on the same machine inherited the first account's data. It
// showed as a P&L sparkline reading +₹5,723 on an account whose actual day was
// −₹1.50.
//
// Not security-critical — the backend authorises every request by its own
// session, so this never exposed data to the SERVER. It is display correctness:
// the browser was showing the wrong account's numbers.
//
// Keys become `<base>::u:<acctId>`; signed out falls back to `::u:anon` so a
// logged-out session gets its own bucket instead of polluting a real one.
//
// Reads USER_DATA DIRECTLY rather than importing ./auth: auth.ts pulls in the
// Apollo login client and generated GraphQL documents, and this module is used
// during render by low-level components. Duplicating four lines is cheaper than
// that import graph, and it matches itbApi.readSamcoUid() — the extraction the
// backend already trusts for the uid header.


/** Current account id, or 'anon' when signed out / unreadable. */
export function currentAcctId(): string {
  try {
    const stored = localStorage.getItem('USER_DATA');
    if (!stored) return 'anon';
    const parsed = JSON.parse(stored);
    const id = parsed?.acctId ?? parsed?.userId ?? parsed?.uid;
    return id ? String(id) : 'anon';
  } catch {
    return 'anon';
  }
}

/** Namespace a storage key to the signed-in account. */
export function userKey(base: string): string {
  return `${base}::u:${currentAcctId()}`;
}

export function getUserItem(base: string): string | null {
  try { return localStorage.getItem(userKey(base)); } catch { return null; }
}

export function setUserItem(base: string, value: string): void {
  try { localStorage.setItem(userKey(base), value); } catch { /* quota */ }
}

export function removeUserItem(base: string): void {
  try { localStorage.removeItem(userKey(base)); } catch { /* ignore */ }
}

export function getUserJSON<T>(base: string, fallback: T): T {
  const raw = getUserItem(base);
  if (!raw) return fallback;
  try { return JSON.parse(raw) as T; } catch { return fallback; }
}

export function setUserJSON(base: string, value: unknown): void {
  try { setUserItem(base, JSON.stringify(value)); } catch { /* quota */ }
}

// ── One-time cleanup of the pre-namespacing keys ────────────────────────
//
// Renaming the keys stops NEW writes from colliding, but every browser that ran
// the old build still holds the shared values. Nothing reads them any more, so
// they are inert — but they are also the exact stale numbers being investigated,
// and leaving them makes "is the fix working?" unanswerable by looking at
// DevTools. Removed once per browser, guarded by a marker so it never loops.

const PURGE_MARKER = 'tt.storage.namespaced.v1';
const LEGACY_EXACT = [
  'tt.goals.saved',
  'tt.getstarted.dismissed',
  'samco:strategy-allocations',
  'samco:opted-in-strategies',
  'samco:notify:trades',
];
// The sparkline key is date-stamped (`tt.intraday.<book>.<YYYY-MM-DD>`), so it
// has to be matched by prefix rather than listed.
const LEGACY_PREFIX = 'tt.intraday.';

export function purgeLegacyKeys(): number {
  try {
    if (localStorage.getItem(PURGE_MARKER)) return 0;
    let removed = 0;
    for (const k of LEGACY_EXACT) {
      if (localStorage.getItem(k) !== null) { localStorage.removeItem(k); removed++; }
    }
    // Snapshot the key list first — removing while iterating shifts indices.
    const all: string[] = [];
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      if (k) all.push(k);
    }
    for (const k of all) {
      // Only the OLD unscoped ones: namespaced keys contain '::u:'.
      if (k.startsWith(LEGACY_PREFIX) && !k.includes('::u:')) {
        localStorage.removeItem(k); removed++;
      }
    }
    localStorage.setItem(PURGE_MARKER, '1');
    return removed;
  } catch {
    return 0;
  }
}
