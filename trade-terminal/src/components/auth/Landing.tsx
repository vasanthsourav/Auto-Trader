// Landing — the product showcase shown to signed-out visitors.
// Sells the system with its OWN artifacts (day locks, journal, spreads,
// scoreboard) instead of stock marketing shapes. "Get started" flips to
// the Login page (same component as before).

import { useEffect, useState } from 'react';
import './landing.css';

interface Props { onSignIn: () => void; }

const BROKER_FALLBACK = [
  { name: 'Samco Trade API', price: 'Supported', promoted: true },
];

const BENEFITS = [
  { icon: '🏦', title: 'Green days get banked',
    body: 'When the day hits your profit target, winners are squared off and the engine stops. A banked +₹6k counts the same as a maybe-₹50k — and it never round-trips to red.' },
  { icon: '🛑', title: 'Red days stay small',
    body: 'Hit your daily max-loss line and everything is flattened instantly, no new trades until tomorrow. One bad day can never erase a week of good ones.' },
  { icon: '🎓', title: 'Strategies practice first',
    body: 'Every strategy — ours or one you build — trades on paper-shadow until it PROVES its win rate over 30+ trades. Untested ideas never touch capital.' },
  { icon: '🔌', title: 'Your broker, your account',
    body: 'Connect the broker you already use through its trade API. Your credentials stay encrypted on your account; we never hold your money.' },
  { icon: '🤖', title: 'An AI that answers for itself',
    body: 'Your own AI (or our managed one) judges every entry, writes a nightly journal of what worked and what didn\'t, and proposes tuning that YOU approve.' },
  { icon: '🧾', title: 'An honest record',
    body: 'P&L is net of brokerage and charges. Costs, slippage, the lot. If the scoreboard says green, it\'s green after the real world took its cut.' },
];

interface Showcase {
  enabled: boolean; dayTotal?: number; realisedToday?: number;
  bestDay?: { pnl: number; date: string; trades: number; wins: number } | null;
  spreadsClosedToday?: { label: string; pnl: number }[];
}

export default function Landing({ onSignIn }: Props) {
  const [brokers, setBrokers] = useState(BROKER_FALLBACK);
  const [live, setLive] = useState<Showcase | null>(null);
  useEffect(() => {
    fetch('/itb/api/auth/broker-apis')
      .then(r => r.json())
      .then(d => { if (Array.isArray(d?.brokers) && d.brokers.length) setBrokers(d.brokers); })
      .catch(() => {});
    // Live showcase numbers — the hero cards show what the engine ACTUALLY
    // did today when the backend enables it; static snapshot otherwise.
    fetch('/itb/api/auth/showcase')
      .then(r => r.json())
      .then(d => { if (d?.enabled) setLive(d); })
      .catch(() => {});
  }, []);
  const inr = (n: number) => `${n >= 0 ? '+' : '−'}₹${Math.abs(Math.round(n)).toLocaleString('en-IN')}`;

  return (
    <div className="landing">
      {/* Sticky nav */}
      <nav className="ld-nav">
        <div className="ld-brand">
          <span className="ld-mark">G</span>
          <span>Green Book</span>
        </div>
        <div className="ld-links">
          <a href="#how">How it works</a>
          <a href="#brokers">Brokers</a>
        </div>
        <button className="ld-cta-sm" onClick={onSignIn}>Sign in</button>
      </nav>

      {/* Hero */}
      <header className="ld-hero">
        <div className="ld-hero-copy">
          <div className="ld-eyebrow">Open source · self-hosted · paper trading first</div>
          <h1>Your strategies, on autopilot.<br /><em>On practice money.</em></h1>
          <p>
            A disciplined AI trading engine that practices on paper with live market
            prices — banks green days, caps red ones, and explains every trade it takes.
            It's a place to learn and sharpen your edge, not investment advice, and it
            never places a real order.
          </p>
          <div className="ld-cta-row">
            <button className="ld-cta" onClick={onSignIn}>Start free in paper mode →</button>
            <a className="ld-cta-ghost" href="#how">See how it works</a>
          </div>
          <div className="ld-trust">
            Practice, not advice — real prices, virtual money, zero real-money risk.
            No card needed to look around.
          </div>
        </div>

        {/* The day-lock story, told as the product's own artifacts.
            The hero P&L card only ever shows GREEN: today's live number when
            it's positive, otherwise the best real green day on record (never a
            loss on the marketing page). */}
        <div className="ld-hero-stack">
          {(() => {
            const todayGreen = live && (live.dayTotal ?? 0) > 0;
            const best = live?.bestDay || null;
            if (todayGreen) {
              return (
                <div className="ld-card ld-card-a">
                  <div className="ld-card-head">TODAY'S P&L · LIVE</div>
                  <div className="ld-card-big up">{inr(live!.dayTotal ?? 0)}</div>
                  <div className="ld-card-sub">Booked {inr(live!.realisedToday ?? 0)} · paper account</div>
                </div>
              );
            }
            if (best) {
              return (
                <div className="ld-card ld-card-a">
                  <div className="ld-card-head">BEST DAY · PAPER RECORD</div>
                  <div className="ld-card-big up">{inr(best.pnl)}</div>
                  <div className="ld-card-sub">{best.wins}/{best.trades} winners · one green session</div>
                </div>
              );
            }
            return (
              <div className="ld-card ld-card-a">
                <div className="ld-card-head">EXAMPLE · A GREEN PAPER DAY</div>
                <div className="ld-card-big up">+₹7,004</div>
                <div className="ld-card-sub">R +₹7,004 · U ₹0 · 2W / 0L · paper account</div>
              </div>
            );
          })()}
          <div className="ld-card ld-card-b">
            <div className="ld-card-head">🔔 DAY BANKED</div>
            <div className="ld-card-body">
              Daily profit target hit. Winners closed, entries stopped.
              {' '}<b>A green day in the book beats a bigger maybe.</b>
            </div>
          </div>
          <div className="ld-card ld-card-c">
            <div className="ld-card-head">SPREADS · TODAY</div>
            <table>
              <tbody>
                {(live?.spreadsClosedToday?.length
                  ? live.spreadsClosedToday
                  : [{ label: 'FINNIFTY Bull Put · 2 lots', pnl: 6890 },
                     { label: 'GOLDTEN · session exit', pnl: 109 },
                     { label: 'SILVER100 · session exit', pnl: 6 }]
                ).map(s => (
                  <tr key={s.label}>
                    <td>{s.label}</td>
                    <td className={s.pnl >= 0 ? 'up' : ''}>{inr(s.pnl)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </header>

      {/* Why us — crisp, short differentiation (3D glass) */}
      <section className="ld-diff" id="why">
        <div className="ld-diff-aura" />
        <div className="ld-diff-eyebrow">Why Green Book</div>
        <h2>Most apps just <span className="ld-strike">alert you</span>.<br />Ours <em>trades, protects, and learns.</em></h2>
        <div className="ld-diff-grid">
          <div className="ld-diff-card">
            <div className="ld-diff-ic">🛡️</div>
            <h3>Protects first</h3>
            <p>Auto-banks green days, flattens at your max-loss line. Others let a winner round-trip back to red.</p>
          </div>
          <div className="ld-diff-card">
            <div className="ld-diff-ic">🎓</div>
            <h3>Proves before it risks</h3>
            <p>Every strategy trades your main practice corpus only after 30+ shadow trades prove its edge. Others deploy untested.</p>
          </div>
          <div className="ld-diff-card">
            <div className="ld-diff-ic">🤖</div>
            <h3>Learns every night</h3>
            <p>An AI analyst grades each trade, journals the lesson, and tunes itself. Others run fixed rules forever.</p>
          </div>
        </div>
        <div className="ld-compare">
          {[
            ['Risk control', 'Manual stop-loss', 'Auto day-lock — banks green, caps red'],
            ['New strategies', 'Backtest, then hope', 'Live shadow-proof before a rupee'],
            ['Intelligence', 'Fixed rules forever', 'Self-learning AI journal'],
            ['Your broker', 'Their servers hold your keys', 'Your own Trade API key, on your own machine'],
            ['The P&L', 'Gross, flattering', 'Net of real brokerage & charges'],
          ].map(([f, them, us]) => (
            <div className="ld-compare-row" key={f}>
              <span className="ld-cmp-f">{f}</span>
              <span className="ld-cmp-them">{them}</span>
              <span className="ld-cmp-us">{us}</span>
            </div>
          ))}
        </div>
      </section>

      {/* How it works */}
      <section className="ld-section" id="how">
        <h2>How it works</h2>
        <div className="ld-steps">
          <div className="ld-step">
            <span className="ld-step-n">1</span>
            <h3>Create an account</h3>
            <p>Email + password. You land in paper mode instantly — the full engine on practice money with live market prices.</p>
          </div>
          <div className="ld-step">
            <span className="ld-step-n">2</span>
            <h3>Set your two numbers</h3>
            <p>"Bank the day at ₹X. Stop me at −₹Y." The locks enforce them every 5 seconds, without emotions, forever.</p>
          </div>
          <div className="ld-step">
            <span className="ld-step-n">3</span>
            <h3>Let strategies earn their place</h3>
            <p>Strategies trade shadow-first and are promoted only on a proven win rate. Watch the green-day scoreboard climb before anything scales.</p>
          </div>
          <div className="ld-step">
            <span className="ld-step-n">4</span>
            <h3>Read the journal</h3>
            <p>Every evening the AI analyst writes what it learned — from winners AND losers — and proposes tuning you approve or reject.</p>
          </div>
        </div>
      </section>

      {/* Benefits grid */}
      <section className="ld-section ld-alt">
        <h2>Built around one goal: more green days</h2>
        <div className="ld-grid">
          {BENEFITS.map(b => (
            <div key={b.title} className="ld-benefit">
              <div className="ld-benefit-icon">{b.icon}</div>
              <h3>{b.title}</h3>
              <p>{b.body}</p>
            </div>
          ))}
        </div>
      </section>

      {/* Brokers */}
      <section className="ld-section ld-alt" id="brokers">
        <h2>Your broker connection</h2>
        <p className="ld-section-sub">
          Market data (and, only if you opt in, real orders) go through your own
          Samco Trade API key, on your own account. Other brokers can be added as adapters.
        </p>
        <div className="ld-brokers">
          {brokers.map(b => (
            <div key={b.name} className={`ld-broker ${b.promoted ? 'hot' : ''}`}>
              <span className="ld-broker-name">
                {b.name}
                {b.promoted && <span className="ld-badge-sm">RECOMMENDED</span>}
              </span>
              <span className={`ld-broker-price ${b.price === 'Free' ? 'up' : ''}`}>{b.price}</span>
            </div>
          ))}
        </div>
        <div className="ld-trust" style={{ marginTop: 14 }}>
          Setup: create an app under API keys at tradeapi.samco.in, then paste its key and secret in Account settings.
        </div>
      </section>

      {/* Final CTA */}
      <section className="ld-final">
        <h2>"A green day banked beats a bigger maybe."</h2>
        <p>That's the rule this terminal trades by. See it work on paper first — no card, no risk.</p>
        <button className="ld-cta ld-cta-big" onClick={onSignIn}>Start free in paper mode →</button>
      </section>

      <footer className="ld-foot">
        <div>
          <a href="#how">How it works</a>
          <a href="#brokers">Supported brokers</a>
          <a href="#/terms">Terms</a>
          <a href="#/privacy">Privacy</a>
          <a href="#/risk">Risk disclosure</a>
        </div>
        <p>
          Green Book · Paper-first automated trading software. Not investment
          advice. You trade through your own broker on your own account.
          Investments in securities markets are subject to market risks; read all
          documents carefully.
        </p>
      </footer>
    </div>
  );
}
