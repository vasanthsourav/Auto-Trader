import { useState, useEffect, useRef } from 'react';
import { fmtCcy } from '../primitives/format';
import { itb } from '../../lib/itbApi';
import { usePaperTradeData } from './usePaperTradeData';
import TradeJournal from './TradeJournal';
import LiveSignalQueue from './LiveSignalQueue';
import HealthAgentPanel from './HealthAgentPanel';
import RiskAlertsPanel from './RiskAlertsPanel';
import DailySummary from './DailySummary';
import PnlPerformance from './PnlPerformance';
import OpenPositionsPanel from './OpenPositionsPanel';
import SymbolSearchBar from './SymbolSearchBar';
import SamcoStrategiesModal, { useOptedInCount, useOptedInStrategies } from './SamcoStrategiesModal';
import StrategyStudioModal from './StrategyStudioModal';
import GoalSettingsModal from './GoalSettingsModal';
import LiveLimitsModal from './LiveLimitsModal';
import PnlPerformanceModal from './PnlPerformanceModal';
import { MoodRing } from './DashboardGoal';
import { SamcoOptedCard } from './SamcoOptedCard';
import { PTStrategyCard } from './PTStrategyCard';
import { PTExecutionsTable } from './PTExecutionsTable';
import { TradeToggle } from './TradeToggle';
import AIInsightsModal from './AIInsightsModal';
import PanelErrorBoundary from '../primitives/PanelErrorBoundary';
import { useTradeNotifications } from './useTradeNotifications';
import SystemStatusStrip from './SystemStatusStrip';
import AttentionStrip from './AttentionStrip';
import ExitAllButton from './ExitAllButton';
import DockTrackRecord from '../dock/DockTrackRecord';
import DockPerformance from '../dock/DockPerformance';
import GeneratorPerformance from './GeneratorPerformance';
import AdminAccounts from './AdminAccounts';
import DockScorecard from '../dock/DockScorecard';
import DockDecisions from '../dock/DockDecisions';
import PnlBars from '../primitives/PnlBars';
import Ticker from '../primitives/Ticker';
import FeedHeartbeat from './FeedHeartbeat';
import ExecutionQualityPanel from './ExecutionQualityPanel';
import HealthBeacon from './HealthBeacon';
import { fireConfetti } from '../primitives/Confetti';
import { useTargetHitConfetti } from './useTargetHitConfetti';
import { getUserItem, setUserItem } from '../../lib/userStorage';

interface Props {
  onOpenStrategy: (id: string) => void;
  liveMode?: boolean;
  onToggleMode?: (on: boolean) => void;
}

export default function PaperTradeDashboard({ onOpenStrategy, liveMode = false, onToggleMode }: Props) {
  // Calendar is the default view per user directive — the per-day
  // win-rate + P&L heatmap is the headline answer to "how am I doing?".
  // Chart view is still one click away on the toggle.
  const { loading, error, data, live, stream, refresh } = usePaperTradeData(liveMode);

  // Inline SL/target edit + one-click Exit for LIVE real positions (2026-07-27).
  // Keyed by broker `sym`; the backend resolves the open live_positions row.
  const [editCell, setEditCell] = useState<{ sym: string; field: 'sl' | 'target' } | null>(null);
  const [rowBusy, setRowBusy] = useState<string | null>(null);
  const saveProtect = async (sym: string, field: 'sl' | 'target', raw: string) => {
    setEditCell(null);
    const v = parseFloat(raw);
    if (!isFinite(v) || v <= 0) return;                 // ignore blank / bad input
    setRowBusy(`${field}-${sym}`);
    try { await itb.post('/api/live-sleeve/position/protect', { sym, [field]: v }); refresh(); }
    catch { /* row reverts on the next refresh */ }
    finally { setRowBusy(null); }
  };
  const exitLive = async (sym: string, display: string) => {
    if (!window.confirm(`Exit ${display}? This places a REAL market order to close the full position.`)) return;
    setRowBusy(`exit-${sym}`);
    try { await itb.post('/api/live-sleeve/position/exit', { sym }); refresh(); }
    catch { /* surfaced on refresh */ }
    finally { setRowBusy(null); }
  };

  // Hide the top Open Positions section when both sides are empty —
  // the user only wants it visible when there's actually something to
  // close. Defaults to "visible" so the section animates in on first
  // hit, then disappears if both counts stay 0.
  const [posCounts, setPosCounts] = useState<{ fno: number; equity: number; closed: number; spreads?: number }>({ fno: 0, equity: 0, closed: 0, spreads: 0 });
  const [samcoModalOpen, setSamcoModalOpen] = useState(false);
  const [studioOpen, setStudioOpen] = useState(false);
  const samcoOptedCount = useOptedInCount();
  const optedSamco = useOptedInStrategies();
  const [goalSettingsOpen, setGoalSettingsOpen] = useState(false);
  // Bumped when settings save so the Trades-in-line panel refetches immediately
  // (segment on/off is otherwise only picked up on its 30s poll — 2026-07-21).
  const [settingsBump, setSettingsBump] = useState(0);
  // P&L performance lives in a top-right pill that opens a modal —
  // user feedback 2026-05-21: keeping it in the dashboard flow buried
  // the headline stats and added vertical noise above Positions.
  const [pnlModalOpen, setPnlModalOpen] = useState(false);
  // Dashboard tabs (2026-07-24) — the page had every panel stacked on one
  // scroll; split into Positions / Holdings / Signals / Strategies / More so it
  // reads clean. KPI cards + goal hero stay pinned above the tabs.
  // 'home' (2026-08-11 redesign): the overview stack — hero P&L, day-loss
  // budget, daily bars, positions, summary — lives HERE and only here, so
  // every other tab is a clean single-purpose page instead of scrolling past
  // the same dashboard furniture. Approved mock: artifact a48fa1ed.
  // FOUR SECTIONS (2026-09-29, operator: "just positions, signals, p&L
  // performance, strategies"). The ten old tab keys are kept as CONTENT groups
  // rather than deleted, so every panel still has a home and nothing silently
  // stops rendering — the nav collapses, the dashboard does not lose parts.
  //   Positions  <- positions + home + holdings
  //   Signals    <- signals
  //   P&L        <- history + perf + record + edge
  //   Strategies <- strategies
  // 'more' was a catch-all utility drawer and is intentionally not surfaced.
  const [section, setSection] = useState<'positions' | 'signals' | 'pnl' | 'strategies'>('positions');
  // Dismissing the paper hint writes to storage; this forces the one re-render
  // that makes it disappear without a page reload.
  const [, setHintHidden] = useState(0);
  const TAB_GROUPS: Record<string, readonly string[]> = {
    positions: ['positions', 'home'],
    signals: ['signals'],
    pnl: ['history', 'perf', 'record', 'edge'],
    strategies: ['strategies'],
  };
  const inTab = (k: string) => (TAB_GROUPS[section] || []).includes(k);
  // Browser notifications for trade fires + closes. Opt-in, persisted
  // to localStorage. Hook handles permission, polling, and dedup.
  const notify = useTradeNotifications();
  // Fire confetti the moment a TARGET_HIT close shows up — purely
  // celebratory, runs on its own poll (5s) and is silent on first mount
  // so existing closes don't replay.
  useTargetHitConfetti();
  // Claude-powered insights: debrief / briefing / anomalies. The modal
  // fetches lazily and the backend caches each result for a few mins.
  const [aiOpen, setAiOpen] = useState(false);
  // Section is visible if there's anything to show in any tab — open
  // positions (F&O / equity) OR a non-empty closed-trades log.
  const hasPositionsActivity = posCounts.fno + posCounts.equity + posCounts.closed + (posCounts.spreads ?? 0) > 0;

  // Headline P&L animation + flash-on-tick now live inside CockpitHero
  // (idea #1, 2026-07-24) — the hero owns the "one glance" number.
  // Celebrate the day turning green — reuses the app's existing canvas confetti
  // (primitives/Confetti.fireConfetti, same one useTargetHitConfetti fires).
  // Bursts the first time today's P&L crosses positive; re-arms only after it
  // goes red again, so it can't spam near zero.
  const wasGreen = useRef(false);
  useEffect(() => {
    const t = data?.portfolio?.todayPnl ?? 0;
    if (t > 0 && !wasGreen.current) { wasGreen.current = true; fireConfetti(0.5, 70); }
    else if (t <= 0) { wasGreen.current = false; }
  }, [data?.portfolio?.todayPnl]);

  if (loading && !data) {
    return <div style={{ padding: 40, color: 'var(--mute)', fontSize: 13 }}>Loading paper-trade desk…</div>;
  }
  // RESILIENCE (2026-07-16): only hard-fail when we have NOTHING to show. A
  // backend blip (restart takes ~10s) used to blank the whole desk behind a
  // dead-end error even though the last-known data was still in hand — the hook
  // keeps `data` and re-polls every 3s, so we ride it out and self-heal. When we
  // have no data at all, say so calmly and make clear it's retrying by itself.
  if (!data) {
    return (
      <div style={{ padding: 40, fontSize: 13, color: 'var(--ink-2)' }}>
        <div style={{ fontWeight: 600, marginBottom: 6 }}>Reconnecting to the desk…</div>
        <div style={{ color: 'var(--mute)', fontSize: 12 }}>
          The backend isn’t answering right now (it may be restarting). Retrying automatically every few seconds — your
          positions keep being managed by the server regardless.
        </div>
        {error && <div style={{ color: 'var(--mute)', fontSize: 11, marginTop: 8 }}>Last error: {error}</div>}
      </div>
    );
  }

  const p = data.portfolio;
  // Stale banner: we HAVE data but the latest poll failed — show a quiet chip
  // instead of destroying the view.
  const reconnecting = Boolean(error);

  return (
    // data-book marks the REAL-trade page so the glass treatment applies there
    // only — paper keeps Bento. One attribute, so the whole visual direction is
    // scoped in CSS rather than branched through every component.
    <div className="pt-dash" data-book={liveMode ? 'live' : 'paper'}>
      {/* Quiet stale-data chip — the desk keeps showing the last-known numbers
          and heals itself on the next successful poll (every 3s). */}
      {reconnecting && (
        <div style={{
          display: 'flex', alignItems: 'center', gap: 8, alignSelf: 'flex-start',
          fontSize: 11.5, fontWeight: 600, color: 'var(--warn)',
          background: 'color-mix(in srgb, var(--warn) 10%, transparent)', border: '1px solid color-mix(in srgb, var(--warn) 28%, transparent)',
          borderRadius: 99, padding: '4px 11px',
        }}>
          <span style={{
            width: 6, height: 6, borderRadius: '50%', background: 'var(--warn)',
            animation: 'live-pulse 1.6s ease-out infinite',
          }} />
          Reconnecting — showing last known data. Positions are still managed server-side.
        </div>
      )}
      {/* Top bar — symbol search pinned to the right; quote + buy/sell +
          option chain fly out from the input. Hint text sits on the
          left so the search field itself anchors the corner. */}
      {/* Top action bar — goal-and-risk settings on the left (the
          "edit the knobs" entry point) and symbol search on the right.
          Placed before any data tiles so it's the first interactive
          surface the user sees when the dashboard loads. */}
      {/* flexWrap + rowGap (2026-09-29): this row now carries the drawdown
          badge, the health beacon, the P&L chip, the paper hint, settings and
          the PAPER/LIVE toggle. Without wrapping it overflowed on a narrow
          window and squeezed the chip until its number broke across lines. */}
      <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap',
                    gap: 12, rowGap: 8, marginBottom: 16 }}>
        <MoodRing
          goalStatus={data.goal.status}
          todayPnl={p.todayPnl}
          drawdownPct={data.goal.drawdownPct}
        />
        {/* Health traffic-light (idea #4, 2026-07-24) — one dot for "am I armed
            & protected"; expands to the failing checks only when not green. */}
        <HealthBeacon book={liveMode ? 'live' : 'paper'} />
        <button
          onClick={() => setGoalSettingsOpen(true)}
          title={liveMode
            ? 'Edit REAL-money limits — max orders/day, day-loss cap, per-trade risk, breaker'
            : 'Edit goal, conviction threshold, SL / Target / Trail, max trades/day'}
          style={{
            display: 'inline-flex', alignItems: 'center', gap: 8,
            padding: '8px 14px',
            border: '2px solid var(--ink)',
            background: liveMode ? 'color-mix(in srgb, var(--down) 12%, var(--card))' : 'var(--accent-tint)',
            color: liveMode ? 'var(--down)' : 'var(--accent, #e35b2d)',
            borderRadius: 0,
            cursor: 'pointer',
            fontSize: 13, fontWeight: 600,
          }}>
          <span style={{ fontSize: 15, lineHeight: 1 }}>⚙</span>
          {liveMode ? 'Real-money limits' : 'Goal & risk settings'}
        </button>
        <span style={{ fontSize: 11, color: 'var(--mute)' }}>
          {liveMode
            ? 'Real sleeve only — max orders/day, day-loss cap, per-trade risk · separate from paper'
            : 'Edit funds, conviction threshold, max trades/day, SL / Target / Trail · auto-applied to next tick'}
        </span>
        {/* `marginLeft: 'auto'` removed 2026-09-29. On a wide window it pinned
            this group to the right edge, but the toolbar WRAPS — and once it
            wrapped, the auto margin pushed the whole second row right and left
            a wide empty band under the settings text that reads as a layout
            bug. Flowing naturally means the row fills from the left and the
            empty space ends up after the last control, where it belongs. */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <button
            onClick={() => setAiOpen(true)}
            title="Claude-powered debrief, pre-market briefing & real-time anomaly checks"
            style={{
              display: 'inline-flex', alignItems: 'center', gap: 6,
              padding: '7px 12px',
              border: '2px solid var(--ink)',
              background: 'var(--accent-tint)',
              color: 'var(--accent, #e35b2d)',
              borderRadius: 0,
              cursor: 'pointer',
              fontSize: 12, fontWeight: 700,
            }}>
            <span style={{ fontSize: 13, lineHeight: 1 }}>✨</span>
            AI insights
          </button>
          <button
            onClick={notify.toggle}
            disabled={notify.permission === 'unsupported'}
            title={
              notify.permission === 'unsupported'
                ? 'This browser does not support desktop notifications'
                : notify.permission === 'denied'
                ? 'Notifications blocked at browser level — re-enable in site settings'
                : notify.enabled
                ? 'Trade notifications ON — click to mute'
                : 'Trade notifications OFF — click to enable desktop alerts when trades fire or close'
            }
            style={{
              display: 'inline-flex', alignItems: 'center', gap: 6,
              padding: '7px 12px',
              border: '2px solid var(--ink)',
              background: notify.enabled
                ? 'color-mix(in oklab, var(--accent, #e35b2d) 12%, var(--paper))'
                : 'var(--paper)',
              color: notify.enabled ? 'var(--accent, #e35b2d)' : 'var(--ink)',
              borderRadius: 0,
              cursor: notify.permission === 'unsupported' ? 'not-allowed' : 'pointer',
              opacity: notify.permission === 'unsupported' ? 0.5 : 1,
              fontSize: 12, fontWeight: 600,
            }}>
            <span style={{ fontSize: 13, lineHeight: 1 }}>{notify.enabled ? '🔔' : '🔕'}</span>
            {notify.enabled ? 'Alerts on' : 'Alerts off'}
          </button>
          <button
            onClick={() => setPnlModalOpen(true)}
            title="Open the daily P&L calendar and equity-curve chart"
            style={{
              display: 'inline-flex', alignItems: 'center', gap: 6,
              padding: '7px 12px',
              border: '2px solid var(--ink)',
              background: 'var(--paper)',
              color: 'var(--ink)',
              borderRadius: 0,
              cursor: 'pointer',
              fontSize: 12, fontWeight: 600,
            }}>
            <span style={{ fontSize: 13, lineHeight: 1 }}>📅</span>
            P&amp;L performance
          </button>
          <SymbolSearchBar />
          {/* HEADLINE P&L CHIP — the whole point of the dashboard in one glance.
            `p.pnl` is net = realised lifetime + currently-open unrealised, and
            it re-renders on every poll, so this ticks live. Colour carries the
            sign (green up / red down) and the border+tint are derived from the
            same token, so a loss is legible at the edge of vision without
            reading the digits. */}
        <span
          title={`Net P&L — realised ${fmtCcy(p.realisedPnl)} + open ${fmtCcy(p.unrealisedPnl)}`}
          style={{
            marginLeft: 'auto',
            display: 'inline-flex', alignItems: 'center', gap: 8,
            padding: '5px 12px', borderRadius: 0,
            // NOWRAP + NO SHRINK (2026-09-29): the first build wrapped — the
            // label broke across two lines and the "L" of "-Rs 4.59 L" fell to
            // a second row. A number you have to reassemble by eye is worse
            // than no number, so the chip must never reflow.
            whiteSpace: 'nowrap', flexShrink: 0, lineHeight: 1.15,
            fontVariantNumeric: 'tabular-nums',
            border: `1px solid ${p.pnl >= 0 ? 'var(--up, #0F9D58)' : 'var(--down, #be4238)'}`,
            background: p.pnl >= 0
              ? 'color-mix(in srgb, var(--up, #0F9D58) 9%, #fff)'
              : 'color-mix(in srgb, var(--down, #be4238) 9%, #fff)',
            boxShadow: '0 1px 2px rgba(15,23,42,0.06)',
          }}
        >
          <span style={{ fontSize: 9.5, letterSpacing: '0.07em', textTransform: 'uppercase',
                         color: 'var(--mute)', fontWeight: 700, whiteSpace: 'nowrap' }}>P&amp;L</span>
          <strong style={{ fontSize: 16, fontWeight: 700, whiteSpace: 'nowrap',
                           color: p.pnl >= 0 ? 'var(--up, #0F9D58)' : 'var(--down, #be4238)' }}>
            {p.pnl >= 0 ? '+' : ''}{fmtCcy(p.pnl)}
          </strong>
          <span style={{ fontSize: 10.5, color: 'var(--mute)', whiteSpace: 'nowrap',
                         paddingLeft: 2, borderLeft: '1px solid var(--line)', marginLeft: 2 }}>
            <span style={{ paddingLeft: 6 }}>
              today{' '}
              <span style={{ fontWeight: 600,
                             color: p.todayPnl >= 0 ? 'var(--up, #0F9D58)' : 'var(--down, #be4238)' }}>
                {p.todayPnl >= 0 ? '+' : ''}{fmtCcy(p.todayPnl)}
              </span>
            </span>
          </span>
        </span>
        {!liveMode && getUserItem('tt.hint.paper') !== 'hide' && (
          <span
            title="Paper trading: practice money, live market prices. No broker needed."
            style={{
              display: 'inline-flex', alignItems: 'center', gap: 6,
              fontSize: 11, color: 'var(--mute)', whiteSpace: 'nowrap',
              padding: '2px 8px', borderRadius: 999,
              border: '2px solid var(--ink)',
            }}
          >
            practice money · live prices
            <button
              onClick={() => { setUserItem('tt.hint.paper', 'hide'); setHintHidden(h => h + 1); }}
              aria-label="Dismiss"
              style={{
                border: 0, background: 'transparent', cursor: 'pointer',
                color: 'var(--mute)', fontSize: 12, lineHeight: 1, padding: 0,
              }}
            >×</button>
          </span>
        )}
      </div>
      </div>

      {/* Hero goal-journey strip — sits above the stat tiles so the
          first thing the user sees is their progress toward target.
          Updates live via the 15s usePaperTradeData poll because the
          backend's goal.current includes floating unrealised. */}
      {liveMode ? (
        <div style={{
          marginBottom: 16, padding: '12px 16px', borderRadius: 0,
          border: `1px solid ${live?.connected ? 'var(--down, #dc2626)' : 'var(--warn, #d97706)'}`,
          background: live?.connected
            ? 'color-mix(in oklab, var(--down, #dc2626) 7%, var(--paper))'
            : 'color-mix(in oklab, var(--warn, #d97706) 8%, var(--paper))',
          display: 'flex', alignItems: 'center', gap: 12,
        }}>
          <span style={{ fontSize: 18 }}>{live?.connected ? '🔴' : '⚠️'}</span>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--ink)' }}>
              {live?.connected
                ? 'LIVE — real money · your actual Samco account'
                : 'Live account not connected'}
            </div>
            <div style={{ fontSize: 12, color: 'var(--mute)', marginTop: 2 }}>
              {live?.connected
                ? 'Funds, positions, P&L and goal below are your real account — not paper.'
                : (live?.reason || 'Re-login to your Samco account to see live funds & positions.')}
            </div>
            {live?.connected && (
              <div style={{ fontSize: 11, marginTop: 4, display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center' }}>
                <span style={{ color: (live.cashInr ?? 0) > 100 ? 'var(--up)' : 'var(--down)', fontWeight: 600 }}>
                  Cash {fmtCcy(live.cashInr ?? 0)} <span style={{ color: 'var(--mute)', fontWeight: 400 }}>(to BUY options)</span>
                </span>
                <span style={{ color: 'var(--mute)' }}>
                  Collateral {fmtCcy(live.collateralInr ?? 0)} <span style={{ opacity: 0.7 }}>(margin for spreads)</span>
                </span>
                {live.canBuyOptions === false && (
                  <span style={{ color: 'var(--down)' }}>⚠ No cash — option buys rejected until you add funds.</span>
                )}
              </div>
            )}
          </div>
          {/* Trade ON/OFF — the daily go/no-go for REAL orders. OFF ⇒ the
              engine takes NO live trades until switched ON. */}
          <TradeToggle on={!!live?.enabled} onDone={refresh} />
          <button onClick={() => onToggleMode?.(false)} style={{
            padding: '6px 12px', fontSize: 12, fontWeight: 600, borderRadius: 0,
            border: '2px solid var(--ink)', background: 'transparent',
            color: 'var(--ink)', cursor: 'pointer' }}>
            Back to paper
          </button>
        </div>
      ) : (
        /* GET-STARTED CARD DEMOTED TO A HINT (2026-09-29, operator).
           It was a full-width three-column panel repeating, on every load, that
           paper trading needs no broker — onboarding copy for a book that has
           been running for months. The actions it offered (goal/limits) already
           live in the header's settings button, so nothing is lost. Kept as a
           one-line hint in the top-right, and still dismissible. */
        null
      )}

      {/* Cockpit hero (idea #1, 2026-07-24) — one giant live-ticking P&L number
          (lens-swappable Today / Open / Portfolio), an intraday sparkline that
          builds through the session, and the always-visible goal bar. Replaces
          the compact KPI strip so the FIRST thing the eye lands on is "am I up
          or down, and what's the shape of the day". */}
      {/* COCKPIT HERO REMOVED (2026-09-29, operator): "make this widget small…
          profit as a whole in a small number, green for positive red for -ve,
          top right corner". It was a full-width panel carrying six figures, a
          sparkline and a goal bar. The one number that matters is now a chip in
          the header (see PnlChip below), visible from every section instead of
          only this one. The component is left in the tree, unused, rather than
          deleted — it is the only place the goal bar and the intraday sparkline
          are implemented. */}

      {/* Day-loss budget strip REMOVED (2026-09-29, operator). Paper carries no
          day-loss cap by design (2026-08-13 directive: it is the measurement
          book), so the meter rendered "no cap set — losses are uncapped" on
          every single page load — a permanent banner stating the intended
          state. The component and its data are left in place, not deleted, so
          the LIVE book can surface it again if a cap is ever set there. */}

      {/* Daily P&L (2026-07-31) — the shape of the run, above the fold. Replaces
          reading 20+ rupee figures out of a calendar grid: a streak, an outsized
          loss, or winners the size of losers all read pre-attentively here. */}
      {/* Hardcoded #FFFFFF / #E2E8F0 / #0F172A removed 2026-09-29: they
          overrode the card tokens, so this panel stayed flat white through two
          theme changes and made the restyle look like it had not applied.
          Surfaces come from the stylesheet, never from literals. */}
      {(data.dailyPnL?.length ?? 0) > 0 && inTab('perf') && (
        <div className="pt-section" style={{ marginTop: 18, flexShrink: 0 }}>
          <div className="pt-section-head">
            <h3>Daily P&amp;L</h3>
            <span style={{ fontSize: 12, color: 'var(--mute)' }}>
              {liveMode ? 'real account' : 'practice book'}
            </span>
          </div>
          <div className="pt-section-body" style={{ padding: '12px 14px 8px' }}>
            <PnlBars data={data.dailyPnL} />
          </div>
        </div>
      )}

      {/* Execution quality (2026-07-30) — LIVE only: it reads the real order
          book and real stop fills, which paper (filling at the mark, zero
          slippage) has no equivalent of. Answers "are my stops wrong, or are my
          fills bad?" — indistinguishable from P&L alone. */}
      {liveMode && <ExecutionQualityPanel />}

      {/* System status strip (2026-07-27) — makes the SILENT live failures
          visible: order-capable session, broker throttling, funds, and the exact
          blocker reason. Live view only (paper has no real session/broker). */}
      {liveMode && (
        <PanelErrorBoundary name="System status"><SystemStatusStrip /></PanelErrorBoundary>
      )}

      {/* Attention strip (idea #2, 2026-07-24) — surfaces only positions that
          need a hand (near stop / near target / trailing); everything calm
          collapses to a one-line "all healthy". LIVE reads the positions the
          dashboard already holds; PAPER polls /api/positions itself. */}
      <AttentionStrip liveMode={liveMode} livePositions={live?.positions} />

      {/* Tabbed layout (2026-07-24) — LEFT vertical tab rail + RIGHT content, so
          the page is neatly aligned instead of one long downward scroll. The SAME
          component drives PAPER and LIVE (via liveMode), so both get the tabs. */}
      <div style={{ display: 'flex', gap: 16, alignItems: 'flex-start' }}>
        {/* LEFT — sticky vertical tab rail */}
        <div className="pt-tabs" role="tablist" style={{
          display: 'flex', flexDirection: 'column', gap: 2,
          flexShrink: 0, width: 168, position: 'sticky', top: 12,
        }}>
          {([
            ['positions', 'Positions'],
            ['signals', 'Signals'],
            ['pnl', 'P&L performance'],
            ['strategies', 'Strategies'],
          ] as const).map(([key, label]) => (
            <button
              key={key}
              role="tab"
              aria-selected={section === key}
              onClick={() => setSection(key)}
              style={{
                // Active = a solid MUSTARD block with a hard navy outline and
                // offset shadow; inactive = a transparent slot of the same
                // size. Selection reads as a physical object, which is the
                // whole point of this language — a tinted pill would be the
                // soft treatment the operator rejected three times.
                textAlign: 'left', padding: '10px 13px', borderRadius: 0,
                cursor: 'pointer', fontSize: 13,
                textTransform: 'uppercase', letterSpacing: '0.05em',
                transition: 'box-shadow .12s ease',
                fontWeight: 700,
                color: 'var(--ink)',
                background: section === key ? 'var(--accent)' : 'transparent',
                border: section === key
                  ? '2.5px solid var(--ink)'
                  : '2.5px solid transparent',
                boxShadow: section === key ? '3px 3px 0 var(--ink)' : 'none',
              }}>
              {label}
            </button>
          ))}
        </div>

        {/* RIGHT — active-tab content */}
        <div style={{ flex: 1, minWidth: 0 }}>

      {/* Headline KPIs (2026-09-29). The operator asked for a chart-led layout
          with "bigger headline numbers, less dense" — so the four figures that
          answer "how am I doing" are stated once, large, above every tab,
          instead of being recovered from tables further down.

          Deliberately four and no more: a strip that grows becomes the wall of
          numbers it replaced. Total and Today come from the same canonical
          source the tiles used (app/services/pnl.py), so this adds no new
          arithmetic — see the Total-vs-Samco reconciliation work. */}
      <div className="pt-kpis">
        <div className="pt-kpi">
          <span className="k">Total P&amp;L</span>
          <span className="v" style={{ color: p.pnl >= 0 ? 'var(--up)' : 'var(--down)' }}>
            {p.pnl >= 0 ? '+' : ''}{fmtCcy(p.pnl)}
          </span>
          <span className="sub">{liveMode ? 'real account' : 'practice book'}</span>
        </div>
        <div className="pt-kpi">
          <span className="k">Today</span>
          <span className="v" style={{ color: p.todayPnl >= 0 ? 'var(--up)' : 'var(--down)' }}>
            {p.todayPnl >= 0 ? '+' : ''}{fmtCcy(p.todayPnl)}
          </span>
          <span className="sub">
            realised {fmtCcy(p.todayRealisedPnl)} · open {fmtCcy(p.todayUnrealisedPnl)}
          </span>
        </div>
        <div className="pt-kpi">
          <span className="k">Win rate</span>
          <span className="v">{Math.round(p.winRate)}%</span>
          <span className="sub">{p.won}W / {p.lost}L of {p.totalTrades}</span>
        </div>
        <div className="pt-kpi">
          <span className="k">Open</span>
          <span className="v">{posCounts.fno + posCounts.equity + (posCounts.spreads ?? 0)}</span>
          <span className="sub">
            {[posCounts.fno > 0 ? `${posCounts.fno} F&O` : null,
              posCounts.equity > 0 ? `${posCounts.equity} equity` : null,
              (posCounts.spreads ?? 0) > 0 ? `${posCounts.spreads} spread` : null,
             ].filter(Boolean).join(' · ') || 'nothing held'}
          </span>
        </div>
      </div>


      {/* ── POSITIONS + HISTORY TABS ──
          One guard covers both because the live blocks are nested here; each
          inner section then declares which tab it belongs to. Positions answers
          "what am I holding now"; History answers "what did I do". */}
      {(inTab('home') || inTab('positions') || inTab('history')) && (<>
      {/* Positions — LIVE shows the REAL account's open positions; PAPER shows
          the practice book (OpenPositionsPanel, which polls its own data). */}
      {liveMode ? (
        <div style={{ marginBottom: 16, display: (inTab('positions') || inTab('home')) ? 'block' : 'none' }}>
          {/* Primary: open risk is the reason this page exists. */}
          <div className="pt-section pt-section--primary">
            <div className="pt-section-head">
              <h3>Live positions</h3>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                <FeedHeartbeat stream={stream} />
                <span style={{ fontSize: 12, color: 'var(--mute)' }}>
                  {(live?.positions?.length ?? 0)} open · real account
                </span>
                {/* Emergency flat (2026-07-31). Deliberately NOT styled like the
                    other controls — this fires real market orders on every open
                    leg, so it should look like the thing you only press when you
                    mean it. Confirms with the count and net P&L first. */}
                {(live?.positions?.length ?? 0) > 0 && (
                  <ExitAllButton
                    positions={live?.positions ?? []}
                    onDone={refresh}
                  />
                )}
              </div>
            </div>
            <div className="pt-section-body">
              {!live?.connected ? (
                <div style={{ fontSize: 13, color: 'var(--mute)', padding: 12 }}>
                  {live?.reason || 'Live account not connected — re-login to your Samco account.'}
                </div>
              ) : (live?.positions?.length ?? 0) === 0 ? (
                <div style={{ fontSize: 13, color: 'var(--mute)', padding: 12 }}>
                  No open positions on your live account.
                </div>
              ) : (
                <table className="tbl">
                  <thead>
                    <tr>
                      <th>Symbol</th><th>Side</th>
                      <th style={{ textAlign: 'right' }}>Qty</th>
                      <th style={{ textAlign: 'right' }}>Avg</th>
                      <th style={{ textAlign: 'right' }}>LTP</th>
                      <th style={{ textAlign: 'right' }}>SL ✎</th>
                      <th style={{ textAlign: 'right' }}>Target ✎</th>
                      <th style={{ textAlign: 'right' }}>P&amp;L</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {(live?.positions ?? []).map((pos, i) => (
                      <tr key={pos.sym + i}>
                        <td>
                          {pos.display || pos.sym}
                          {pos.why && (
                            <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 2, maxWidth: 260, whiteSpace: 'normal', lineHeight: 1.3 }}>
                              💡 {pos.why}
                            </div>
                          )}
                        </td>
                        <td style={{ color: pos.side === 'BUY' ? 'var(--up)' : 'var(--down)' }}>{pos.side}</td>
                        <td className="num">{pos.qty}</td>
                        <td className="num">{fmtCcy(pos.avgPrice)}</td>
                        {/* Eases to the new tick and flashes direction, so a
                            price change reads as movement rather than a value
                            that silently swapped between polls (2026-07-31). */}
                        <td className="num">
                          <Ticker value={pos.ltp} format={fmtCcy} />
                        </td>
                        <td className="num" style={{ color: 'var(--down)' }} title={pos.trailStop ? `Trailing stop: ₹${pos.trailStop}` : 'Click to edit stop-loss'}>
                          {editCell?.sym === pos.sym && editCell.field === 'sl' ? (
                            <input autoFocus type="number" step="0.05" defaultValue={pos.sl ?? ''}
                              onBlur={(e) => saveProtect(pos.sym, 'sl', e.target.value)}
                              onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); if (e.key === 'Escape') setEditCell(null); }}
                              style={{ width: 72, textAlign: 'right', font: 'inherit', color: 'var(--ink)', background: 'var(--paper-2)', border: '1px solid var(--accent)', borderRadius: 4, padding: '1px 4px' }} />
                          ) : (
                            <span onClick={() => setEditCell({ sym: pos.sym, field: 'sl' })} style={{ cursor: 'pointer', borderBottom: '1px dashed var(--line-2)' }}>
                              {rowBusy === `sl-${pos.sym}` ? '…' : (pos.sl != null ? fmtCcy(pos.trailStop && pos.trailStop > pos.sl ? pos.trailStop : pos.sl) : '—')}
                              {pos.trailActive ? ' ⤴' : ''}
                            </span>
                          )}
                          {pos.trailArmsAt != null && (
                            <div style={{ fontSize: 9, color: pos.trailActive ? 'var(--up)' : 'var(--mute)', marginTop: 2, whiteSpace: 'nowrap' }}>
                              {pos.trailActive
                                ? `🔒 trailing (locks ≥ ₹${pos.trailFloor})`
                                : `arms @ ₹${pos.trailArmsAt} (+${pos.trailActivatePct}%)`}
                            </div>
                          )}
                        </td>
                        <td className="num" style={{ color: 'var(--up)' }} title="Click to edit target">
                          {editCell?.sym === pos.sym && editCell.field === 'target' ? (
                            <input autoFocus type="number" step="0.05" defaultValue={pos.target ?? ''}
                              onBlur={(e) => saveProtect(pos.sym, 'target', e.target.value)}
                              onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); if (e.key === 'Escape') setEditCell(null); }}
                              style={{ width: 72, textAlign: 'right', font: 'inherit', color: 'var(--ink)', background: 'var(--paper-2)', border: '1px solid var(--accent)', borderRadius: 4, padding: '1px 4px' }} />
                          ) : (
                            <span onClick={() => setEditCell({ sym: pos.sym, field: 'target' })} style={{ cursor: 'pointer', borderBottom: '1px dashed var(--line-2)' }}>
                              {rowBusy === `target-${pos.sym}` ? '…' : (pos.target != null ? fmtCcy(pos.target) : '—')}
                              {pos.trailActive ? ' ⤴' : ''}
                            </span>
                          )}
                          {pos.trailActive && (
                            <div style={{ fontSize: 9, color: 'var(--up)', marginTop: 2, whiteSpace: 'nowrap' }}>trailing target</div>
                          )}
                        </td>
                        <td className="num">
                          <Ticker
                            value={pos.pnl}
                            colorBySign
                            format={(n) => `${n >= 0 ? '+' : ''}${fmtCcy(n)}`}
                          />
                        </td>
                        <td style={{ textAlign: 'right' }}>
                          <button
                            onClick={() => exitLive(pos.sym, pos.display || pos.sym)}
                            disabled={rowBusy === `exit-${pos.sym}`}
                            title="Close this position with a real market order"
                            style={{ font: 'inherit', fontSize: 12, padding: '2px 10px', borderRadius: 6, cursor: 'pointer', color: 'var(--down)', background: 'transparent', border: '1px solid var(--down)' }}>
                            {rowBusy === `exit-${pos.sym}` ? '…' : 'Exit'}
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>

          {/* Live track record — the sleeve's own ledger of REAL orders. History
              tab only: it is a log, not a live holding. */}
          {/* Quiet: history is context for the open book, not the subject. */}
          <div className="pt-section pt-section--quiet" style={{ marginTop: 16, display: inTab('history') ? 'block' : 'none' }}>
            <div className="pt-section-head">
              <h3>Live track record</h3>
              <span style={{ fontSize: 12, color: 'var(--mute)' }}>
                {(live?.orders?.length ?? 0)} order{(live?.orders?.length ?? 0) === 1 ? '' : 's'} · real money
              </span>
            </div>
            <div className="pt-section-body">
              {(live?.orders?.length ?? 0) === 0 ? (
                <div style={{ fontSize: 13, color: 'var(--mute)', padding: 12 }}>
                  No real orders yet. When a disciplined trade fires, it appears here.
                </div>
              ) : (
                <table className="tbl">
                  <thead>
                    <tr>
                      <th>Time</th><th>Symbol</th><th>Side</th>
                      <th style={{ textAlign: 'right' }}>Qty</th>
                      <th style={{ textAlign: 'right' }}>Fill</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(live?.orders ?? []).map((o, i) => (
                      <tr key={(o.ord_num || '') + i}>
                        <td style={{ fontSize: 11, color: 'var(--mute)' }}>{String(o.placed_at).slice(0, 16).replace('T', ' ')}</td>
                        <td>{o.display || o.sym}</td>
                        <td style={{ color: o.side === 'BUY' ? 'var(--up)' : 'var(--down)' }}>{o.side}</td>
                        <td className="num">{o.qty}</td>
                        <td className="num">{o.fill_price ? fmtCcy(o.fill_price) : '—'}</td>
                        <td style={{ fontSize: 11, color: o.ok ? 'var(--up)' : 'var(--down)' }}>
                          {o.ok ? (o.status || 'placed') : (o.reason || 'rejected')}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>

          {/* Closed live positions — real trade history with the WHY. History tab. */}
          <div className="pt-section pt-section--quiet" style={{ marginTop: 16, display: inTab('history') ? 'block' : 'none' }}>
            <div className="pt-section-head">
              <h3>Closed positions</h3>
              <span style={{ fontSize: 12, color: 'var(--mute)' }}>
                {(() => {
                  // Realised P&L = sum of the booked results below (last 50 closed).
                  const realised = (live?.closed ?? []).reduce((a, c) => a + (c.pnl ?? 0), 0);
                  const wins = (live?.closed ?? []).filter(c => (c.pnl ?? 0) > 0).length;
                  return (
                    <>
                      <span style={{ color: realised >= 0 ? 'var(--up)' : 'var(--down)', fontWeight: 700 }}>
                        Realised {realised >= 0 ? '+' : ''}{fmtCcy(realised)}
                      </span>
                      <span style={{ margin: '0 6px', opacity: 0.5 }}>·</span>
                      {(live?.closed?.length ?? 0)} closed ({wins}W)
                    </>
                  );
                })()}
              </span>
            </div>
            <div className="pt-section-body">
              {(live?.closed?.length ?? 0) === 0 ? (
                <div style={{ fontSize: 13, color: 'var(--mute)', padding: 12 }}>
                  No closed live trades yet.
                </div>
              ) : (
                <table className="tbl">
                  <thead>
                    <tr>
                      <th>Symbol</th><th>Side</th>
                      <th style={{ textAlign: 'right' }}>Entry</th>
                      <th style={{ textAlign: 'right' }}>Exit</th>
                      <th style={{ textAlign: 'right' }}>P&amp;L</th>
                      <th>Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(live?.closed ?? []).map((c, i) => (
                      <tr key={(c.sym || '') + i}>
                        <td>
                          {c.display || c.sym}
                          {c.why && (
                            <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 2, maxWidth: 260, whiteSpace: 'normal', lineHeight: 1.3 }}>
                              💡 {c.why}
                            </div>
                          )}
                        </td>
                        <td style={{ color: c.side === 'BUY' ? 'var(--up)' : 'var(--down)' }}>{c.side}</td>
                        <td className="num">{c.entry != null ? fmtCcy(c.entry) : '—'}</td>
                        <td className="num">{c.exit != null ? fmtCcy(c.exit) : '—'}</td>
                        <td className="num" style={{ color: (c.pnl ?? 0) >= 0 ? 'var(--up)' : 'var(--down)' }}>
                          {(c.pnl ?? 0) >= 0 ? '+' : ''}{c.pnl != null ? fmtCcy(c.pnl) : '—'}
                        </td>
                        <td style={{ fontSize: 11, color: 'var(--mute)' }}>{c.exitReason || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </div>
      ) : (
        <>
          <div style={{ display: (hasPositionsActivity && (inTab('positions') || inTab('home'))) ? 'block' : 'none', marginTop: 16, marginBottom: 16 }}>
            {/* Primary: open risk is the reason this page exists. */}
            <div className="pt-section pt-section--primary">
              <div className="pt-section-head">
                <h3>Positions</h3>
                <span style={{ fontSize: 12, color: 'var(--mute)' }}>
                  {[
                    posCounts.fno > 0 ? `${posCounts.fno} F&O` : null,
                    (posCounts.spreads ?? 0) > 0 ? `${posCounts.spreads} spread${posCounts.spreads === 1 ? '' : 's'}` : null,
                    posCounts.equity > 0 ? `${posCounts.equity} equity` : null,
                    posCounts.closed > 0 ? `${posCounts.closed} closed` : null,
                  ].filter(Boolean).join(' · ')}
                </span>
              </div>
              <div className="pt-section-body">
                <PanelErrorBoundary name="Open positions"><OpenPositionsPanel onCountsChange={setPosCounts} /></PanelErrorBoundary>
              </div>
            </div>
          </div>
          {!hasPositionsActivity && (
            <div style={{ position: 'absolute', visibility: 'hidden', pointerEvents: 'none' }} aria-hidden>
              <PanelErrorBoundary name="Open positions"><OpenPositionsPanel onCountsChange={setPosCounts} /></PanelErrorBoundary>
            </div>
          )}
        </>
      )}

      {/* MOVED OFF POSITIONS (2026-09-29, operator). "Today's summary" is a
          P&L artefact — a day headline, win rate, and a long table of today's
          EXITS. Positions is about what is open right now; a closed-trade log
          underneath it answers a different question and buried the live rows.
          It renders under P&L performance instead. */}
      {inTab('perf') && (
        <PnlPerformance equityCurve={data.equityCurve} dailyPnL={data.dailyPnL} />
      )}
      {inTab('perf') && <DailySummary liveMode={liveMode} />}
      </>)}

      {/* ── STRATEGIES / POSITIONS / HOLDINGS / MORE panels (was a 2-col grid,
          now a single column split across tabs via per-section display 2026-07-24) ── */}
      <div className="pt-body" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        <div className="pt-left" style={{ display: 'contents' }}>
          <div className="pt-section" style={{ display: inTab('strategies') ? 'block' : 'none' }}>
            <div className="pt-section-head" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <h3 style={{ margin: 0 }}>Strategies</h3>
              <span style={{ fontSize: 12, color: 'var(--mute)' }}>{data.strategies.length} total</span>
              <button
                onClick={() => setStudioOpen(true)}
                title="Build your own strategy — it practices on paper-shadow until proven"
                style={{
                  marginLeft: 'auto',
                  padding: '4px 12px', border: '1px solid var(--accent)',
                  borderRadius: 99, background: 'transparent',
                  cursor: 'pointer', fontSize: 12, fontWeight: 600, color: 'var(--accent-text)',
                }}>
                + Strategy Studio
              </button>
              <button
                onClick={() => setSamcoModalOpen(true)}
                title="Browse Samco's curated strategies and opt in"
                style={{
                  display: 'inline-flex', alignItems: 'center', gap: 6,
                  padding: '4px 10px 4px 4px', border: '2px solid var(--ink)',
                  borderRadius: 99, background: 'var(--paper)',
                  cursor: 'pointer', fontSize: 12, color: 'var(--ink)',
                }}>
                <span style={{
                  display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
                  width: 20, height: 20, borderRadius: '50%',
                  background: 'var(--accent, #e35b2d)', color: 'var(--accent-ink)',
                  fontSize: 11, fontWeight: 700,
                }}>S</span>
                Samco strategies
                <span style={{
                  fontSize: 11, fontWeight: 600,
                  padding: '1px 7px', borderRadius: 99,
                  background: samcoOptedCount > 0
                    ? 'var(--accent, #e35b2d)'
                    : 'var(--line, #2a2a2a)',
                  color: 'var(--paper-2)', minWidth: 18, textAlign: 'center',
                }}>{samcoOptedCount}</span>
                <span style={{ color: 'var(--mute)', marginLeft: 2 }}>›</span>
              </button>
            </div>
            {/* Opted-in Samco strategies appear at the TOP of the
                Strategies section with a prominent SAMCO badge so the
                user sees at a glance which curated strategies they've
                turned on. Empty state hidden — the dashboard cleans
                itself when nothing is opted in. */}
            {optedSamco.items.length > 0 && (
              <div style={{
                padding: '12px 16px 4px',
                borderBottom: '1px solid var(--line)',
              }}>
                <div style={{
                  fontSize: 11, fontWeight: 700, textTransform: 'uppercase',
                  letterSpacing: '0.06em', color: 'var(--mute)', marginBottom: 8,
                  display: 'flex', alignItems: 'center', gap: 8,
                }}>
                  <span style={{
                    display: 'inline-flex', alignItems: 'center', gap: 4,
                    padding: '2px 8px', borderRadius: 99,
                    background: 'var(--accent, #e35b2d)', color: 'var(--accent-ink)',
                    fontSize: 10, fontWeight: 700, letterSpacing: '0.04em',
                  }}>SAMCO</span>
                  <span>Opted-in strategies · {optedSamco.items.length}</span>
                </div>
                <div style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))',
                  gap: 8, paddingBottom: 12,
                }}>
                  {optedSamco.items.map(c => (
                    <SamcoOptedCard
                      key={c.id} c={c}
                      onOpenSamco={() => setSamcoModalOpen(true)}
                    />
                  ))}
                </div>
              </div>
            )}
            {data.strategies.length === 0 ? (
              <div style={{ padding: 24, color: 'var(--mute)', fontSize: 12 }}>No strategies yet.</div>
            ) : (
              <div className="pt-strat-grid">
                {data.strategies.map(s => (
                  <PTStrategyCard
                    key={s.id} s={s}
                    onClick={() => onOpenStrategy(s.id)}
                    onChanged={refresh}
                  />
                ))}
              </div>
            )}
          </div>

          {/* Historical: moved off Positions (2026-07-31). The positions tab should
              answer "what am I holding right now"; anything already closed is a
              different question and belongs behind its own tab. */}
          <div className="pt-section" style={{ display: inTab('history') ? 'block' : 'none' }}>
            <div className="pt-section-head">
              <h3>Recent executions</h3>
              <span style={{ fontSize: 12, color: 'var(--mute)' }}>Last {data.executions.length} orders</span>
            </div>
            <div className="pt-section-body">
              {data.executions.length === 0
                ? <div style={{ padding: 24, color: 'var(--mute)', fontSize: 12 }}>No orders yet.</div>
                : <PTExecutionsTable executions={data.executions} strategies={data.strategies} />}
            </div>
          </div>

          {inTab('record') && (
            <div className="pt-section"><div className="pt-section-body">
              <DockTrackRecord liveMode={liveMode} />
            </div></div>
          )}
          {inTab('perf') && (
            <>
              <div className="pt-section"><div className="pt-section-body">
                <DockPerformance liveMode={liveMode} />
              </div></div>
              {/* Per-generator split + conviction calibration (2026-08-03) —
                  the view that makes a losing generator inside a winning
                  strategy visible at a glance. */}
              <div className="pt-section"><div className="pt-section-body">
                <GeneratorPerformance />
              </div></div>
            </>
          )}
          {inTab('edge') && (
            <div className="pt-section"><div className="pt-section-body">
              <DockScorecard />
            </div></div>
          )}

          {/* Operator board — every account's live state on one screen. First in
              the More tab because "which accounts can actually trade right now"
              is the question you open this tab to answer. */}
          <div className="pt-section" style={{ display: inTab('more') ? 'block' : 'none' }}>
            <div className="pt-section-head">
              <h3>Accounts · admin</h3>
              <span style={{ fontSize: 12, color: 'var(--mute)' }}>All real-money accounts</span>
            </div>
            <div className="pt-section-body">
              <AdminAccounts />
            </div>
          </div>
          <div className="pt-section" style={{ display: inTab('more') ? 'block' : 'none' }}>
            <div className="pt-section-head">
              <h3>Trade journal</h3>
              <span style={{ fontSize: 12, color: 'var(--mute)' }}>Click any row to expand</span>
            </div>
            <div className="pt-section-body" style={{ maxHeight: 420, overflow: 'auto' }}>
              <PanelErrorBoundary name="Trade journal"><TradeJournal /></PanelErrorBoundary>
            </div>
          </div>

        </div>

        <div className="pt-right" style={{ display: 'contents' }}>

          <div className="pt-section" style={{ display: inTab('more') ? 'block' : 'none' }}>
            <div className="pt-section-head"><h3>Risk &amp; alerts</h3></div>
            <PanelErrorBoundary name="Risk & alerts"><RiskAlertsPanel /></PanelErrorBoundary>
          </div>

          <div className="pt-section" style={{ display: inTab('more') ? 'block' : 'none' }}>
            <div className="pt-section-head"><h3>Market news</h3></div>
            <div>
              {data.news.length === 0 && (
                <div style={{ padding: 16, color: 'var(--mute)', fontSize: 12 }}>No news yet.</div>
              )}
              {data.news.slice(0, 4).map((n, i) => (
                <div className="pt-news-card" key={i}>
                  <div className="title">{n.title}</div>
                  <div className="meta">
                    <span>{n.source}</span>
                    <span>{n.time}</span>
                    <span className={`sent-badge ${n.sentLabel.toLowerCase()}`}>{n.sentLabel}</span>
                  </div>
                  {n.stocks.length > 0 && (
                    <div className="stocks" style={{ marginTop: 4 }}>
                      {n.stocks.map(s => <span className="stock-chip" key={s}>{s}</span>)}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>

      {/* ── SIGNALS TAB — Trades in line, book-aware (live vs paper). ── */}
      {inTab('signals') && (
        <div style={{ marginTop: 4 }}>
          <PanelErrorBoundary name="Trades in line"><LiveSignalQueue book={liveMode ? 'live' : 'paper'} refreshKey={settingsBump} /></PanelErrorBoundary>
          <div className="pt-section" style={{ marginTop: 16 }}>
            <div className="pt-section-body">
              <h3 style={{ margin: '0 0 4px', fontSize: 15 }}>Why it traded, why it didn't</h3>
              <PanelErrorBoundary name="Decisions"><DockDecisions /></PanelErrorBoundary>
            </div>
          </div>
        </div>
      )}

      {/* ── MORE TAB — System health (tester/watchdog agent). ── */}
      {inTab('more') && (
        <div style={{ marginTop: 16 }}>
          <PanelErrorBoundary name="System health"><HealthAgentPanel book={liveMode ? 'live' : 'paper'} /></PanelErrorBoundary>
        </div>
      )}
        </div>{/* /right content column */}
      </div>{/* /flex row (left rail + content) */}

      <SamcoStrategiesModal
        open={samcoModalOpen}
        onClose={() => setSamcoModalOpen(false)}
      />

      <StrategyStudioModal
        open={studioOpen}
        onClose={() => setStudioOpen(false)}
        onChanged={refresh}
      />

      {/* Live mode edits the REAL sleeve's own limits (live_settings); paper mode
          edits the paper Goal/profile. Separate widgets so a paper change can
          never look like it moved a real-money cap (2026-07-21). */}
      {liveMode ? (
        <LiveLimitsModal
          open={goalSettingsOpen}
          onClose={() => setGoalSettingsOpen(false)}
          onSaved={() => { setSettingsBump(n => n + 1); refresh(); }}
        />
      ) : (
        <GoalSettingsModal
          open={goalSettingsOpen}
          onClose={() => setGoalSettingsOpen(false)}
          onSaved={() => { setUserItem('tt.goals.saved', '1'); setSettingsBump(n => n + 1); refresh(); }}
        />
      )}

      {pnlModalOpen && (
        <PnlPerformanceModal
          dailyPnL={data.dailyPnL}
          onClose={() => setPnlModalOpen(false)}
        />
      )}

      <AIInsightsModal open={aiOpen} onClose={() => setAiOpen(false)} />
    </div>
  );
}

// MoodRing — single coloured dot in the top action bar that reads the
// trader's current session "mood" from goal status + today's P&L +
// drawdown. Designed for the multi-monitor user: at a glance, am I
// fine (green), neutral (blue), wobbling (amber), or in trouble (red)?
