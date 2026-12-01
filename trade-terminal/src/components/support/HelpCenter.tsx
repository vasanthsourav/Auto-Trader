// Help / Support Center — self-serve guides, FAQ and troubleshooting so a
// user can solve most things before contacting support. Hash-routed at
// #/help (like the legal pages) so it's reachable signed in or out.
//
// IMAGES: drop screenshots into `public/help/<name>.png`. Until a file
// exists, each slot renders a labelled placeholder showing the expected
// path — so the guides are complete text-first and images slot in later
// with zero code changes.

import { useMemo, useState } from 'react';
import './help.css';

const SUPPORT_EMAIL = 'support@greenbook.in';
const WHATSAPP_NUMBER = '919999999999';
const TELEGRAM_HANDLE = 'greenbook_support';

interface Step { t: string; d?: string; img?: string }
interface Article { id: string; title: string; summary: string; steps: Step[] }
interface Category { id: string; label: string; icon: string; articles: Article[] }

const CATEGORIES: Category[] = [
  {
    id: 'start', label: 'Getting started', icon: '🚀',
    articles: [
      {
        id: 'what-is', title: 'What Green Book is (and isn’t)',
        summary: 'A practice simulator and AI coach — not investment advice.',
        steps: [
          { t: 'A practice simulator', d: 'Green Book is a place to learn and sharpen your trading with a virtual corpus and live market prices. No real money is ever used and no real order is ever placed.' },
          { t: 'An AI coach that explains itself', d: 'The engine takes disciplined trades for you and tells you — in plain English — why. That’s what makes it different from a plain simulator or a backtest tool.' },
          { t: 'Honest by design', d: 'We show your real win rate and drawdown, wins and losses. No cherry-picking, no “guaranteed returns”.' },
          { t: 'Not advice', d: 'Nothing here is a recommendation to buy or sell any security with real money. Green Book is not a broker or an investment adviser. It’s education and practice — you stay in control.' },
        ],
      },
      {
        id: 'signin', title: 'Create your account & sign in',
        summary: 'Two ways in: your Samco login, or a plain email account.',
        steps: [
          { t: 'Open Green Book', d: 'You land on the product showcase. Tap “Sign in / Get started”.' },
          { t: 'Choose how to sign in', d: 'Continue with your Samco credentials, or register with an email and password.', img: '/help/signin.png' },
          { t: 'You’re in', d: 'You start with a virtual corpus — no real money is ever used in paper trading.' },
        ],
      },
      {
        id: 'dashboard', title: 'Understand your dashboard',
        summary: 'Corpus, today’s P&L, and your open positions at a glance.',
        steps: [
          { t: 'Corpus & Today’s P&L', d: 'The header shows your virtual balance and today’s combined (realised + unrealised) P&L.', img: '/help/dashboard.png' },
          { t: 'The dock', d: 'The rail switches between Folio, Orders, Strategies, Chain, Track Record and Edge.' },
          { t: 'Subscription chip', d: 'Top bar shows your plan and days left — it turns amber in the last 7 days.' },
        ],
      },
    ],
  },
  {
    id: 'trading', label: 'Trading', icon: '📈',
    articles: [
      {
        id: 'paper', title: 'How paper trading works',
        summary: 'Real live prices, a virtual corpus, zero real-money risk.',
        steps: [
          { t: 'Real prices, virtual money', d: 'Trades fill against the live market feed, but your corpus is virtual — you practise with no financial risk.' },
          { t: 'The auto-trader', d: 'Strategies fire trades for you; you can also see why each one was taken (with Managed AI).' },
        ],
      },
      {
        id: 'positions', title: 'Read your open positions',
        summary: 'Deployed / at-risk, unrealised P&L, and the “Why?” explanation.',
        steps: [
          { t: 'Deployed & at-risk bar', d: 'Shows how much of your corpus is in open trades and your max spread risk right now.', img: '/help/positions.png' },
          { t: 'Unrealised P&L', d: 'Live mark-to-market on every open leg, summed the same way everywhere on the platform.' },
          { t: 'Why this trade? (AI)', d: 'Managed AI subscribers can tap “Why?” on any position for a plain-English reason it was opened. Non-subscribers see how to unlock it.' },
        ],
      },
    ],
  },
  {
    id: 'ai', label: 'AI & subscription', icon: '🤖',
    articles: [
      {
        id: 'managed-ai', title: 'What Managed AI unlocks',
        summary: 'The “Why?” explanations, the pre-trade judge, and more.',
        steps: [
          { t: 'Why-this-trade', d: 'Plain-English reasoning on every open position and spread.' },
          { t: 'Smarter entries', d: 'An AI judge gives each candidate a final take/skip/size before it fires.' },
        ],
      },
      {
        id: 'subscribe', title: 'Subscribe & manage your plan',
        summary: 'Pick a plan, set up auto-renew, and see your expiry.',
        steps: [
          { t: 'Open the paywall', d: 'Choose a plan from the subscription screen.', img: '/help/subscribe.png' },
          { t: 'Set up the mandate', d: 'Payment sets an auto-renewing mandate so your access never lapses mid-month. You can cancel anytime.' },
          { t: 'Check expiry', d: 'Your plan and expiry show in the top bar and in full detail under Profile.' },
        ],
      },
    ],
  },
  {
    id: 'studio', label: 'Strategy Studio', icon: '🧪',
    articles: [
      {
        id: 'create', title: 'Create a strategy from a template',
        summary: 'Start from a proven template and tweak your rules.',
        steps: [
          { t: 'Pick a template', d: 'e.g. Moving Average Crossover or RSI Mean Reversion.', img: '/help/studio.png' },
          { t: 'It starts in shadow', d: 'New strategies run in shadow mode — logged, not risking corpus — until proven.' },
        ],
      },
      {
        id: 'promote', title: 'Shadow → promoted to live',
        summary: 'How a strategy earns the right to trade your corpus.',
        steps: [
          { t: 'Build a record', d: 'A strategy must show ≥55% win rate over ≥30 shadow trades before it can be promoted.' },
          { t: 'Per-user proof', d: 'Your strategies are judged on your own record — not anyone else’s.' },
        ],
      },
    ],
  },
  {
    id: 'record', label: 'Track record & Edge', icon: '📊',
    articles: [
      {
        id: 'track', title: 'Read your honest track record',
        summary: 'Win rate, max drawdown and the equity curve — unfiltered.',
        steps: [
          { t: 'Win rate & expectancy', d: 'Computed from every closed trade across every book — one definition, everywhere.' },
          { t: 'Max drawdown', d: 'The worst peak-to-trough dip on your equity curve — shown honestly, good or bad.', img: '/help/track.png' },
        ],
      },
      {
        id: 'edge', title: 'The Edge map',
        summary: 'Where you win and lose, learned from your own trades.',
        steps: [
          { t: 'Win-rate buckets', d: 'Time of day, with/against trend, CE vs PE — each bucket’s win rate is tracked separately.' },
          { t: 'It learns per user', d: 'The system tunes its gates to your record, so weak setups get filtered out over time.' },
        ],
      },
    ],
  },
  {
    id: 'trouble', label: 'Troubleshooting', icon: '🛠️',
    articles: [
      {
        id: 'empty', title: 'Tabs are empty / no data',
        summary: 'Usually a brand-new account with no trades yet.',
        steps: [
          { t: 'Fresh account?', d: 'A new account has no history — panels populate once the auto-trader takes its first trades.' },
          { t: 'Right account?', d: 'Make sure you signed in with the account that has your data.' },
        ],
      },
      {
        id: 'stale', title: 'Live prices look stale',
        summary: 'The feed reconnects automatically; a brief pause is normal.',
        steps: [
          { t: 'Give it a moment', d: 'The market feed self-heals on reconnect. Prices resume within seconds.' },
          { t: 'Outside market hours?', d: 'Prices only move when the market is open (9:15–15:30 IST on trading days).' },
        ],
      },
      {
        id: 'login', title: 'Can’t sign in',
        summary: 'Reset, retry, or reach us.',
        steps: [
          { t: 'Check credentials', d: 'Re-enter carefully; passwords are case-sensitive.' },
          { t: 'Too many attempts', d: 'For your security, rapid repeated attempts are briefly blocked — wait a minute and retry.' },
        ],
      },
      {
        id: 'payment', title: 'Payment didn’t go through',
        summary: 'What to check if a subscription charge failed.',
        steps: [
          { t: 'No double charge', d: 'A failed attempt isn’t charged. Retry once from the subscription screen.' },
          { t: 'Still stuck?', d: 'Email us with the time and plan and we’ll sort it out.' },
        ],
      },
    ],
  },
];

const FAQ: { q: string; a: string }[] = [
  { q: 'Is my money at risk?', a: 'No. Green Book is paper trading — you practise with a virtual corpus against real live prices. No real money is used.' },
  { q: 'Do I need a broker to start?', a: 'No. You can start with just an email account. Connecting a broker is optional.' },
  { q: 'What does the subscription add?', a: 'Managed AI unlocks “Why this trade?” explanations, the AI pre-trade judge, and smarter entries.' },
  { q: 'Can I cancel anytime?', a: 'Yes. The auto-renew mandate can be cancelled anytime; access runs to the end of your paid period.' },
  { q: 'Why did a strategy not go live?', a: 'Strategies must prove ≥55% win rate over ≥30 shadow trades — on your own record — before they can trade your corpus.' },
];

function Shot({ src, cap }: { src: string; cap: string }) {
  const [ok, setOk] = useState(true);
  return (
    <figure className="help-shot">
      {ok
        ? <img src={src} alt={cap} loading="lazy" onError={() => setOk(false)} />
        : <div className="help-shot-ph">
            <span className="help-shot-ic">🖼️</span>
            <span className="help-shot-cap">{cap}</span>
            <code>{src}</code>
          </div>}
    </figure>
  );
}

export default function HelpCenter({ onClose }: { onClose: () => void }) {
  const [activeCat, setActiveCat] = useState<string>(CATEGORIES[0].id);
  const [q, setQ] = useState('');
  const [openArticle, setOpenArticle] = useState<string | null>(null);

  const query = q.trim().toLowerCase();
  const results = useMemo(() => {
    if (!query) return null;
    const hits: { cat: string; article: Article }[] = [];
    for (const c of CATEGORIES) {
      for (const a of c.articles) {
        const hay = (a.title + ' ' + a.summary + ' ' + a.steps.map(s => s.t + ' ' + (s.d || '')).join(' ')).toLowerCase();
        if (hay.includes(query)) hits.push({ cat: c.label, article: a });
      }
    }
    return hits;
  }, [query]);

  const cat = CATEGORIES.find(c => c.id === activeCat)!;

  const renderArticle = (a: Article, catLabel?: string) => {
    const open = openArticle === a.id;
    return (
      <div key={a.id} className={`help-article ${open ? 'open' : ''}`}>
        <button className="help-article-head" onClick={() => setOpenArticle(open ? null : a.id)}>
          <span className="help-article-t">
            {catLabel && <span className="help-article-cat">{catLabel}</span>}
            {a.title}
          </span>
          <span className="help-article-sum">{a.summary}</span>
          <span className="help-chevron">{open ? '−' : '+'}</span>
        </button>
        {open && (
          <ol className="help-steps">
            {a.steps.map((s, i) => (
              <li key={i}>
                <div className="help-step-t">{s.t}</div>
                {s.d && <div className="help-step-d">{s.d}</div>}
                {s.img && <Shot src={s.img} cap={s.t} />}
              </li>
            ))}
          </ol>
        )}
      </div>
    );
  };

  return (
    <div className="help-view">
      <header className="help-top">
        <button className="help-brand" onClick={onClose}>
          <span className="help-mark">G</span> Green Book <span className="help-brand-sub">Help</span>
        </button>
        <button className="help-close" onClick={onClose}>← Back</button>
      </header>

      <div className="help-hero">
        <h1>How can we help?</h1>
        <input
          className="help-search"
          placeholder="Search guides — e.g. “subscription”, “stale prices”…"
          value={q}
          onChange={e => { setQ(e.target.value); setOpenArticle(null); }}
          autoFocus
        />
      </div>

      <div className="help-body">
        {results ? (
          <div className="help-results">
            <div className="help-results-h">{results.length} result{results.length === 1 ? '' : 's'} for “{q}”</div>
            {results.length === 0
              ? <div className="help-empty">No guide matched. Try another word, or contact us below.</div>
              : results.map(r => renderArticle(r.article, r.cat))}
          </div>
        ) : (
          <>
            <nav className="help-nav">
              {CATEGORIES.map(c => (
                <button key={c.id}
                        className={`help-nav-btn ${c.id === activeCat ? 'active' : ''}`}
                        onClick={() => { setActiveCat(c.id); setOpenArticle(null); }}>
                  <span className="help-nav-ic">{c.icon}</span> {c.label}
                </button>
              ))}
            </nav>
            <section className="help-articles">
              <h2>{cat.icon} {cat.label}</h2>
              {cat.articles.map(a => renderArticle(a))}
            </section>
          </>
        )}
      </div>

      <div className="help-faq">
        <h2>Frequently asked</h2>
        {FAQ.map((f, i) => (
          <details key={i} className="help-faq-item">
            <summary>{f.q}</summary>
            <p>{f.a}</p>
          </details>
        ))}
      </div>

      <footer className="help-contact">
        <h2>Still need help?</h2>
        <p>We usually reply within minutes.</p>
        <div className="help-contact-row">
          <a className="help-contact-btn wa" href={`https://wa.me/${WHATSAPP_NUMBER}?text=${encodeURIComponent('Hi Green Book support, I need help with ')}`} target="_blank" rel="noreferrer">WhatsApp</a>
          <a className="help-contact-btn em" href={`mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent('Green Book support')}`}>Email</a>
          <a className="help-contact-btn tg" href={`https://t.me/${TELEGRAM_HANDLE}`} target="_blank" rel="noreferrer">Telegram</a>
        </div>
      </footer>
    </div>
  );
}
