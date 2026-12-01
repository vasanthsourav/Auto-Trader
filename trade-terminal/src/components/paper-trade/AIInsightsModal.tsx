// AIInsightsModal — single dashboard surface for the three Claude-
// powered features: Debrief (after-market review), Briefing (start of
// session), and Anomalies (real-time pattern alerts). Backed by
// /api/ai/* endpoints which Cache results server-side for a few
// minutes so this modal can be re-opened cheaply.

import { useEffect, useState } from 'react';
import { itb } from '../../lib/itbApi';
import { fmtCcy } from '../primitives/format';
import PanelErrorBoundary from '../primitives/PanelErrorBoundary';

type Tab = 'debrief' | 'briefing' | 'anomalies';

interface DebriefResp {
  date: string;
  empty?: boolean;
  error?: string;
  summary: {
    headline: string;
    wins: string[];
    lessons: string[];
    watch: string[];
    verdict: string;
  } | null;
  stats?: {
    trades: number;
    wins: number;
    losses: number;
    totalPnl: number;
    exitReasons: Record<string, number>;
  };
}

interface BriefingResp {
  date: string;
  error?: string;
  summary: {
    headline: string;
    focus: string[];
    risks: string[];
    thought: string;
  } | null;
  context: {
    yesterday: { trades: number; pnl: number; wins: number };
    openCount: number;
    topSignals: Array<{ symbol: string; side: string; convictionPct: number }>;
  };
}

interface AnomalyResp {
  lookbackMin: number;
  count: number;
  items: Array<{ severity: 'high' | 'med' | 'low'; kind: string; text: string }>;
  checkedAt: string;
}

interface Props {
  open: boolean;
  onClose: () => void;
}

export default function AIInsightsModal({ open, onClose }: Props) {
  const [tab, setTab] = useState<Tab>('debrief');
  const [debrief, setDebrief] = useState<DebriefResp | null>(null);
  const [briefing, setBriefing] = useState<BriefingResp | null>(null);
  const [anomalies, setAnomalies] = useState<AnomalyResp | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fetchTab = async (which: Tab, force = false) => {
    setLoading(true); setError(null);
    try {
      if (which === 'debrief') {
        const r = await itb.get<DebriefResp>(`/api/ai/debrief${force ? '?force=true' : ''}`);
        setDebrief(r);
      } else if (which === 'briefing') {
        const r = await itb.get<BriefingResp>(`/api/ai/briefing${force ? '?force=true' : ''}`);
        setBriefing(r);
      } else {
        const r = await itb.get<AnomalyResp>('/api/ai/anomalies?lookback_min=30');
        setAnomalies(r);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };

  // First open of each tab triggers a fetch; switching tabs preserves
  // whatever was already loaded so the user can flip back without
  // re-querying. Refresh button bypasses cache server-side.
  useEffect(() => {
    if (!open) return;
    if (tab === 'debrief' && !debrief) fetchTab('debrief');
    if (tab === 'briefing' && !briefing) fetchTab('briefing');
    if (tab === 'anomalies' && !anomalies) fetchTab('anomalies');
  }, [open, tab]);  // eslint-disable-line react-hooks/exhaustive-deps

  if (!open) return null;

  return (
    <div
      onClick={onClose}
      style={{
        position: 'fixed', inset: 0, zIndex: 1000,
        background: 'rgba(0,0,0,0.45)',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        padding: 20,
      }}
    >
      <div
        onClick={e => e.stopPropagation()}
        style={{
          background: 'var(--card)',
          border: '1px solid var(--line)',
          borderRadius: 14,
          width: 'min(720px, 100%)',
          maxHeight: '90vh',
          overflow: 'auto',
          boxShadow: '0 20px 60px rgba(0,0,0,0.35)',
        }}
      >
        <div style={{
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          padding: '14px 20px', borderBottom: '1px solid var(--line)', gap: 12,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span style={{ fontSize: 18 }}>✨</span>
            <div>
              <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink)' }}>
                AI insights
              </div>
              <div style={{ fontSize: 11, color: 'var(--mute)', marginTop: 2 }}>
                Powered by Claude · debrief, briefing, anomalies
              </div>
            </div>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <button
              onClick={() => fetchTab(tab, true)}
              disabled={loading}
              title="Force refresh (bypass cache)"
              style={smallBtn}
            >
              {loading ? '…' : '↻'}
            </button>
            <button onClick={onClose} title="Close" aria-label="Close" style={closeBtn}>×</button>
          </div>
        </div>

        <div style={{
          display: 'flex', gap: 4, padding: '10px 20px',
          borderBottom: '1px solid var(--line)',
        }}>
          <TabBtn active={tab === 'debrief'} onClick={() => setTab('debrief')}
            label="EOD Debrief" sub="Today's review" />
          <TabBtn active={tab === 'briefing'} onClick={() => setTab('briefing')}
            label="Pre-market" sub="Start-of-day briefing" />
          <TabBtn active={tab === 'anomalies'} onClick={() => setTab('anomalies')}
            label="Anomalies" sub={anomalies && anomalies.count > 0 ? `${anomalies.count} alert${anomalies.count === 1 ? '' : 's'}` : 'Real-time checks'}
            badge={anomalies?.count ?? 0} />
        </div>

        <div style={{ padding: '18px 20px 22px', minHeight: 260 }}>
          {error && <ErrorBox text={error} />}
          <PanelErrorBoundary name={`AI · ${tab}`}>
            {tab === 'debrief' && <DebriefView resp={debrief} loading={loading && !debrief} />}
            {tab === 'briefing' && <BriefingView resp={briefing} loading={loading && !briefing} />}
            {tab === 'anomalies' && <AnomaliesView resp={anomalies} loading={loading && !anomalies} />}
          </PanelErrorBoundary>
        </div>
      </div>
    </div>
  );
}

function DebriefView({ resp, loading }: { resp: DebriefResp | null; loading: boolean }) {
  if (loading) return <Loading text="Claude is reviewing today's tape…" />;
  if (!resp) return <Empty />;
  if (resp.error) return <ErrorBox text={`Couldn't generate debrief: ${resp.error}`} />;
  const s = resp.summary;
  if (resp.empty || !s) {
    return <Empty text={s?.headline ?? 'No closed trades to review yet today.'} />;
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Headline text={s.headline} />
      {resp.stats && (
        <StatsRow
          trades={resp.stats.trades}
          wins={resp.stats.wins}
          losses={resp.stats.losses}
          pnl={resp.stats.totalPnl}
        />
      )}
      <SectionList title="What worked" tone="up" items={s.wins} />
      <SectionList title="Lessons" tone="down" items={s.lessons} />
      <SectionList title="Watch tomorrow" tone="neutral" items={s.watch} />
      {s.verdict && (
        <div style={verdictBox}>{s.verdict}</div>
      )}
    </div>
  );
}

function BriefingView({ resp, loading }: { resp: BriefingResp | null; loading: boolean }) {
  if (loading) return <Loading text="Drafting your pre-market briefing…" />;
  if (!resp) return <Empty />;
  if (resp.error) return <ErrorBox text={`Couldn't generate briefing: ${resp.error}`} />;
  const s = resp.summary;
  const y = resp.context.yesterday;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {s && <Headline text={s.headline} />}
      <div style={statsRowStyle}>
        <Stat label="Yesterday" value={`${y.trades} trades · ${y.wins}W`} sub={`${y.pnl >= 0 ? '+' : ''}${fmtCcy(y.pnl)}`} />
        <Stat label="Carrying in" value={`${resp.context.openCount} open`} sub="positions" />
        <Stat label="Top signal" value={resp.context.topSignals[0]?.symbol ?? '—'}
          sub={resp.context.topSignals[0] ? `${resp.context.topSignals[0].side} · ${resp.context.topSignals[0].convictionPct}%` : ''} />
      </div>
      {s && <SectionList title="Focus today" tone="up" items={s.focus} />}
      {s && <SectionList title="Risks to watch" tone="down" items={s.risks} />}
      {s?.thought && <div style={verdictBox}>{s.thought}</div>}
    </div>
  );
}

function AnomaliesView({ resp, loading }: { resp: AnomalyResp | null; loading: boolean }) {
  if (loading) return <Loading text="Scanning the last 30 minutes…" />;
  if (!resp) return <Empty />;
  if (resp.count === 0) {
    return (
      <Empty text={`No anomalies in the last ${resp.lookbackMin} minutes. The auto-trader looks healthy.`} />
    );
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      {resp.items.map((it, i) => (
        <div key={i} style={{
          padding: '12px 14px', borderRadius: 10,
          border: `1px solid ${it.severity === 'high' ? 'var(--down)' : 'var(--line)'}`,
          background: it.severity === 'high'
            ? 'color-mix(in oklab, var(--down) 8%, var(--paper))'
            : 'var(--paper)',
        }}>
          <div style={{
            fontSize: 11, fontWeight: 700, textTransform: 'uppercase',
            letterSpacing: '0.04em',
            color: it.severity === 'high' ? 'var(--down)' : 'var(--ink-2)',
            marginBottom: 6,
          }}>
            {it.severity === 'high' ? '⚠️ ' : ''}{it.kind.replace(/_/g, ' ')}
          </div>
          <div style={{ fontSize: 13, color: 'var(--ink)', lineHeight: 1.45 }}>
            {it.text}
          </div>
        </div>
      ))}
      <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 4 }}>
        Checked at {new Date(resp.checkedAt).toLocaleTimeString()}
      </div>
    </div>
  );
}

// ── Small helpers ─────────────────────────────────────────────────────

function TabBtn({ active, onClick, label, sub, badge }: {
  active: boolean; onClick: () => void; label: string; sub: string; badge?: number;
}) {
  return (
    <button
      onClick={onClick}
      style={{
        flex: 1, padding: '8px 12px', borderRadius: 8,
        border: '1px solid ' + (active ? 'var(--accent, #e35b2d)' : 'transparent'),
        background: active
          ? 'color-mix(in oklab, var(--accent, #e35b2d) 10%, var(--paper))'
          : 'transparent',
        cursor: 'pointer',
        textAlign: 'left',
        display: 'flex', alignItems: 'center', gap: 10,
      }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{
          fontSize: 12, fontWeight: 600,
          color: active ? 'var(--accent, #e35b2d)' : 'var(--ink)',
        }}>{label}</div>
        <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 1 }}>{sub}</div>
      </div>
      {badge !== undefined && badge > 0 && (
        <span style={{
          fontSize: 10, fontWeight: 700, padding: '2px 6px', borderRadius: 99,
          background: 'var(--down)', color: 'var(--paper-2)', minWidth: 18, textAlign: 'center',
        }}>{badge}</span>
      )}
    </button>
  );
}

function Headline({ text }: { text: string }) {
  return (
    <div style={{
      fontSize: 16, fontWeight: 600, color: 'var(--ink)', lineHeight: 1.4,
      paddingBottom: 4, borderBottom: '1px solid var(--line)',
    }}>{text}</div>
  );
}

function StatsRow({ trades, wins, losses, pnl }: {
  trades: number; wins: number; losses: number; pnl: number;
}) {
  return (
    <div style={statsRowStyle}>
      <Stat label="Trades" value={String(trades)} sub={`${wins}W · ${losses}L`} />
      <Stat label="Net P&L" value={`${pnl >= 0 ? '+' : ''}${fmtCcy(pnl)}`}
        sub={trades > 0 ? `avg ${fmtCcy(pnl / trades)}` : ''}
        valueColor={pnl > 0 ? 'var(--up)' : pnl < 0 ? 'var(--down)' : 'var(--ink)'} />
      <Stat label="Win rate" value={trades > 0 ? `${Math.round((wins / trades) * 100)}%` : '—'} sub="" />
    </div>
  );
}

function Stat({ label, value, sub, valueColor }: {
  label: string; value: string; sub: string; valueColor?: string;
}) {
  return (
    <div style={{ flex: 1, padding: '10px 12px', border: '1px solid var(--line)', borderRadius: 10, background: 'var(--paper)' }}>
      <div style={{ fontSize: 10, color: 'var(--mute)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>{label}</div>
      <div style={{ fontSize: 16, fontWeight: 600, color: valueColor ?? 'var(--ink)', marginTop: 4, fontFeatureSettings: '"tnum"' }}>{value}</div>
      {sub && <div style={{ fontSize: 10, color: 'var(--mute)', marginTop: 2 }}>{sub}</div>}
    </div>
  );
}

function SectionList({ title, tone, items }: {
  title: string; tone: 'up' | 'down' | 'neutral'; items: string[];
}) {
  if (!items || items.length === 0) return null;
  const dotColor = tone === 'up' ? 'var(--up)' : tone === 'down' ? 'var(--down)' : 'var(--mute)';
  return (
    <div>
      <div style={{
        fontSize: 11, fontWeight: 700, textTransform: 'uppercase',
        letterSpacing: '0.04em', color: 'var(--ink-2)', marginBottom: 8,
      }}>{title}</div>
      <ul style={{ margin: 0, padding: 0, listStyle: 'none', display: 'flex', flexDirection: 'column', gap: 6 }}>
        {items.map((it, i) => (
          <li key={i} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 13, color: 'var(--ink)', lineHeight: 1.5 }}>
            <span style={{
              width: 6, height: 6, borderRadius: '50%', background: dotColor,
              marginTop: 7, flexShrink: 0,
            }} />
            <span>{it}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Loading({ text }: { text: string }) {
  return <div style={{ padding: 24, fontSize: 13, color: 'var(--mute)' }}>{text}</div>;
}
function Empty({ text }: { text?: string }) {
  return <div style={{ padding: 24, fontSize: 13, color: 'var(--mute)' }}>{text ?? 'Nothing yet.'}</div>;
}
function ErrorBox({ text }: { text: string }) {
  return (
    <div style={{
      padding: 12, fontSize: 12, color: 'var(--down)',
      border: '1px solid var(--line)', borderRadius: 8,
      background: 'color-mix(in oklab, var(--down) 6%, var(--paper))',
      marginBottom: 12,
    }}>{text}</div>
  );
}

const smallBtn: React.CSSProperties = {
  width: 28, height: 28, borderRadius: 8,
  border: '1px solid var(--line)', background: 'transparent',
  color: 'var(--ink-2)', cursor: 'pointer', fontSize: 14, lineHeight: 1,
};
const closeBtn: React.CSSProperties = { ...smallBtn, fontSize: 16 };
const verdictBox: React.CSSProperties = {
  fontSize: 13, fontStyle: 'italic', color: 'var(--ink-1)',
  padding: '10px 14px', borderRadius: 10,
  background: 'color-mix(in oklab, var(--accent, #e35b2d) 5%, var(--paper))',
  borderLeft: '3px solid var(--accent, #e35b2d)',
};
const statsRowStyle: React.CSSProperties = {
  display: 'flex', gap: 10,
};
