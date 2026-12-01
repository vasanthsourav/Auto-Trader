// MoodRing — the session-mood dot in the dashboard top bar. (GoalJourneyHero
// and GoalPanel were removed 2026-07-24 when CockpitHero replaced them — the
// hero now owns goal progress. See memory/ui-redesign.)

export function MoodRing({
  goalStatus, todayPnl, drawdownPct,
}: { goalStatus: string; todayPnl: number; drawdownPct: number }) {
  // Worst-signal wins — drawdown breach overrides everything, then a
  // losing day overrides behind-plan, etc.
  let color: string;
  let label: string;
  let hint: string;
  if (drawdownPct <= -10) {
    color = '#b91c1c'; label = 'DRAWDOWN';
    hint = `Drawdown ${drawdownPct.toFixed(1)}% — consider pausing the trader.`;
  } else if (todayPnl < 0 && goalStatus === 'behind') {
    color = '#ef4444'; label = 'DANGER';
    hint = 'Losing today AND behind plan — review before next entry.';
  } else if (todayPnl < 0) {
    color = 'var(--warn)'; label = 'CAUTION';
    hint = `Today's P&L is negative (₹${Math.round(todayPnl)}).`;
  } else if (goalStatus === 'behind') {
    color = 'var(--warn)'; label = 'CATCH UP';
    hint = 'Behind plan — but the day is still positive.';
  } else if (goalStatus === 'ahead' && todayPnl > 0) {
    color = 'var(--accent)'; label = 'CRUSHING';
    hint = 'Ahead of plan and winning today. Don\'t get cocky.';
  } else if (todayPnl > 0) {
    color = 'var(--accent)'; label = 'ON TRACK';
    hint = 'Positive day, on track to goal.';
  } else {
    color = 'var(--info)'; label = 'STEADY';
    hint = 'Quiet day — no trades closed yet or net flat.';
  }
  return (
    <div
      className="mood-ring"
      title={hint}
      style={{ ['--mood-color' as string]: color }}
    >
      <span className="mood-ring-dot" />
      <span className="mood-ring-label">{label}</span>
    </div>
  );
}
