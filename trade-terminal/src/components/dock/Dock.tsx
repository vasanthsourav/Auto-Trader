import { useEffect, useState } from 'react';
import Icon, { type IconName } from '../primitives/Icon';
import DockPortfolio from './DockPortfolio';
import DockOrders from './DockOrders';
import DockStrategies from './DockStrategies';
import DockOptionChain from './DockOptionChain';
import DockPaperPortfolio from './DockPaperPortfolio';
import DockPaperOrders from './DockPaperOrders';
import DockTrackRecord from './DockTrackRecord';
import DockPerformance from './DockPerformance';
import DockScorecard from './DockScorecard';
import DockCoach from './DockCoach';
import DockLeaderboard from './DockLeaderboard';
import DockStreaks from './DockStreaks';
import DockGraduate from './DockGraduate';
import DockDecisions from './DockDecisions';
import { isLoggedIn, listMyStrategies } from '../../lib/strategies-api';

type TabId = 'portfolio' | 'orders' | 'strategies' | 'chain' | 'track' | 'perf' | 'edge' | 'why';

interface DockProps {
  persona: string;
  open: boolean;
  activeTab: TabId | null;
  onSelect: (tab: TabId | null) => void;
  onSendMessage?: (msg: string) => void;
  // 'trade' swaps Folio + Orders to the paper-desk versions so the
  // right dock matches the active main view (Samco GraphQL on 'chat',
  // ITB paper data on 'trade').
  mode?: 'chat' | 'trade';
  // When true, book-scoped tabs (Performance) show the LIVE real-money book.
  liveMode?: boolean;
}

interface TabDef {
  id: TabId;
  label: string;       // short label for the 56px rail (no truncation)
  fullLabel: string;   // full name shown in the panel header when open
  icon: IconName;
  count: number | null;
}

export default function Dock({ open, activeTab, onSelect, onSendMessage, mode = 'chat', liveMode = false }: DockProps) {
  // The dock NEVER auto-opens — it stays exactly where the user left it (closed
  // by default). The old persona-default effect re-opened the Portfolio dock on
  // every refresh / page load; removed entirely so it only opens on a tab click.

  // Live strategy count from the same API the panel uses, so the badge
  // and the panel body always agree. Was hardcoded to a seed array,
  // which made the badge say "3" even when the user had zero saved.
  const [strategiesCount, setStrategiesCount] = useState<number | null>(null);
  useEffect(() => {
    if (!isLoggedIn()) { setStrategiesCount(null); return; }
    let cancelled = false;
    (async () => {
      try {
        const res = await listMyStrategies();
        if (cancelled) return;
        setStrategiesCount(res?.length ?? 0);
      } catch {
        if (!cancelled) setStrategiesCount(null);
      }
    })();
    return () => { cancelled = true; };
  }, [activeTab]); // refresh when user opens/closes any tab so newly-saved strategies show up

  // Expand-to-overlay: a cramped 380px rail can't do the equity curve / edge
  // scorecard justice, so every tab opens straight into a large centred card.
  // Clicking the backdrop / Esc returns to the dashboard; the ⤡ button docks
  // it to the narrow rail for anyone who prefers that.
  const [maximized, setMaximized] = useState(true);
  useEffect(() => { setMaximized(true); }, [activeTab]); // each tab opens expanded
  useEffect(() => {
    if (!(open && maximized)) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onSelect(null); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, maximized, onSelect]);

  // Short labels for the 56px rail (no truncation); fullLabel shown in
  // the panel header when expanded so users still see the proper name.
  const tabs: TabDef[] = [
    { id: 'portfolio', label: 'Folio', fullLabel: 'Portfolio', icon: 'briefcase', count: null },
    { id: 'orders', label: 'Orders', fullLabel: 'Orders', icon: 'list', count: null },
    { id: 'strategies', label: 'Strats', fullLabel: 'Strategies', icon: 'bolt', count: strategiesCount },
    { id: 'chain', label: 'Chain', fullLabel: 'Option Chain', icon: 'grid', count: null },
    { id: 'track', label: 'Record', fullLabel: 'Track Record', icon: 'up', count: null },
    { id: 'perf', label: 'Perf', fullLabel: 'Performance', icon: 'star', count: null },
    { id: 'edge', label: 'Edge', fullLabel: 'Edge Scorecard', icon: 'sliders', count: null },
    { id: 'why', label: 'Why', fullLabel: 'Why it traded', icon: 'help', count: null },
  ];

  const current = tabs.find(t => t.id === activeTab) || null;

  const handleClick = (id: TabId) => {
    if (open && activeTab === id) {
      onSelect(null);
    } else {
      onSelect(id);
    }
  };

  const body = (
    <>
      {current?.id === 'portfolio' && (mode === 'trade' ? <DockPaperPortfolio /> : <DockPortfolio />)}
      {current?.id === 'orders' && (mode === 'trade' ? <DockPaperOrders /> : <DockOrders />)}
      {current?.id === 'strategies' && <DockStrategies onSendMessage={onSendMessage} />}
      {current?.id === 'chain' && <DockOptionChain />}
      {current?.id === 'track' && <><DockTrackRecord liveMode={liveMode} /><DockGraduate /><DockLeaderboard /></>}
      {current?.id === 'perf' && <DockPerformance liveMode={liveMode} />}
      {current?.id === 'edge' && <><DockStreaks /><DockCoach /><DockScorecard /></>}
      {current?.id === 'why' && <DockDecisions />}
    </>
  );

  return (
    <>
      {open && current && !maximized && (
        <div className="dock-panel">
          <div className="dock-panel-head">
            <span className="dock-panel-title">{current.fullLabel}</span>
            <div style={{ display: 'flex', gap: 2 }}>
              <button className="iconbtn" onClick={() => setMaximized(true)} title="Expand" style={{ fontSize: 15, lineHeight: 1 }}>⤢</button>
              <button className="iconbtn" onClick={() => onSelect(null)} title="Close">
                <Icon name="close" size={14} />
              </button>
            </div>
          </div>
          <div className="dock-body">{body}</div>
        </div>
      )}

      {open && current && maximized && (
        <div className="dock-max-overlay" onClick={() => onSelect(null)}>
          <div className="dock-max-card" onClick={e => e.stopPropagation()}>
            <div className="dock-max-head">
              <span className="dock-max-title">{current.fullLabel}</span>
              <div style={{ display: 'flex', gap: 6 }}>
                <button className="iconbtn" onClick={() => setMaximized(false)} title="Restore" style={{ fontSize: 15, lineHeight: 1 }}>⤡</button>
                <button className="iconbtn" onClick={() => { setMaximized(false); onSelect(null); }} title="Close">
                  <Icon name="close" size={15} />
                </button>
              </div>
            </div>
            <div className="dock-max-body">{body}</div>
          </div>
        </div>
      )}
      <div className="dock-rail">
        {tabs.map(t => (
          <button
            key={t.id}
            className={`dock-rail-btn ${open && activeTab === t.id ? 'active' : ''}`}
            onClick={() => handleClick(t.id)}
            title={t.fullLabel}
          >
            <Icon name={t.icon} size={18} />
            {t.count != null && <span className="dock-rail-count">{t.count}</span>}
            <span className="dock-rail-label">{t.label}</span>
          </button>
        ))}
      </div>
    </>
  );
}
