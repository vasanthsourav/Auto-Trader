// Day-loss budget meter (2026-07-30).
//
// The cap was already ENFORCED (day_loss_lock for paper, preflight for live) but
// had no surface anywhere, so a day could run straight through it unseen — paper
// closed 2026-07-30 at -Rs 10,539 against a nominal Rs 10,000 cap. A limit you
// only find out about after it trips is not a limit you can trade against.
//
// Also states the case the numbers alone hide: when no cap is set the meter says
// so loudly rather than rendering an empty bar that reads like "plenty left".

const rupee = (n: number): string =>
  (n < 0 ? '-' : '') + '₹' + Math.abs(Math.round(n)).toLocaleString('en-IN');

export interface DayLossLock {
  enabled: boolean;
  maxLoss: number;
  total: number;              // day P&L, negative = loss
  headroom: number | null;    // total + maxLoss; <=0 means the cap is spent
  locked: boolean;
}

const INK = 'var(--ink)';
const MUTE = 'var(--mute)';
const LINE = 'var(--line)';
const GREEN = 'var(--accent)';
const AMBER = 'var(--warn)';
const RED = 'var(--down)';

export default function DayLossBudget({ lock, book }: {
  lock?: DayLossLock | null;
  book: 'paper' | 'live';
}) {
  if (!lock) return null;

  const loss = lock.total < 0 ? Math.abs(lock.total) : 0;

  // No cap configured — the honest state, and the one worth acting on.
  if (!lock.enabled || lock.maxLoss <= 0) {
    return (
      <Shell>
        <span style={{ fontSize: 12, fontWeight: 700, color: INK }}>Day-loss budget</span>
        <span style={{ fontSize: 11.5, color: AMBER, fontWeight: 600 }}>
          no cap set — losses are uncapped on {book}
        </span>
        <span style={{ marginLeft: 'auto', fontSize: 11.5, color: loss > 0 ? RED : MUTE,
                       fontVariantNumeric: 'tabular-nums' }}>
          today {rupee(lock.total)}
        </span>
      </Shell>
    );
  }

  const usedPct = Math.max(0, Math.min(100, (loss / lock.maxLoss) * 100));
  const spent = lock.locked || usedPct >= 100;
  const colour = spent ? RED : usedPct >= 70 ? AMBER : GREEN;
  const left = Math.max(0, lock.maxLoss - loss);

  return (
    <Shell>
      <span style={{ fontSize: 12, fontWeight: 700, color: INK, whiteSpace: 'nowrap' }}>
        Day-loss budget
      </span>
      <div style={{ position: 'relative', flex: 1, minWidth: 90, height: 6,
                    borderRadius: 99, background: 'var(--paper-3)' }}>
        <div style={{ height: '100%', width: `${usedPct}%`, borderRadius: 99,
                      background: colour, transition: 'width .4s ease' }} />
      </div>
      <span style={{ fontSize: 11.5, fontWeight: 700, color: colour,
                     fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' }}>
        {rupee(loss)} / {rupee(lock.maxLoss)}
      </span>
      <span style={{ fontSize: 11, color: spent ? RED : MUTE, whiteSpace: 'nowrap' }}>
        {spent
          ? (lock.locked ? '· LOCKED — no new entries today' : '· budget spent')
          : `· ${rupee(left)} left`}
      </span>
    </Shell>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div style={{
      display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap',
      padding: '9px 14px', marginTop: 12, background: 'var(--paper-2)',
      border: `1px solid ${LINE}`, borderRadius: 10,
    }}>
      {children}
    </div>
  );
}
