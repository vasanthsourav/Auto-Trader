// Legal pages — Terms of Use, Privacy, and Risk Disclosure, written for the
// self-hosted open-source build. Reached via hash routes (#/terms, #/privacy,
// #/risk). Not legal advice: have counsel review before relying on them.

import './legal.css';

export type LegalDoc = 'terms' | 'privacy' | 'risk';

interface Section { h: string; p: string[] }
interface Doc { title: string; updated: string; intro: string; sections: Section[] }

const BRAND = 'Green Book';
const CONTACT = 'the project\'s GitHub issues';

const DOCS: Record<LegalDoc, Doc> = {
  terms: {
    title: 'Terms of Use',
    updated: '1 December 2026',
    intro: `${BRAND} is open-source software that you install and run yourself. These terms explain what it is and who is responsible for what. The licence in the repository governs your right to use, modify and share the code.`,
    sections: [
      { h: '1. What Green Book is — and is not', p: [
        `${BRAND} is trading SOFTWARE that runs on your own machine. It paper-trades by default and can place real orders only through YOUR OWN broker account, and only after you explicitly turn that on.`,
        `${BRAND} is NOT a stockbroker, exchange, portfolio manager, investment adviser or research analyst. Nobody operating this project holds your money, your securities or your broker credentials. Nothing in it is a recommendation to buy or sell any security.` ] },
      { h: '2. Your installation, your responsibility', p: [
        'You run your own copy, so you are responsible for keeping it secure: your server, your sign-in password, your settings file and your broker API keys. Keep it bound to your own machine or network unless you know how to secure it.' ] },
      { h: '3. Paper mode & live trading', p: [
        'Every installation starts in PAPER mode: simulated orders on live prices. Paper results are hypothetical and do not represent real trades.',
        'Real orders happen only after you enable live trading yourself, set its limits, and pass its checks. You are solely responsible for every real order your installation places.' ] },
      { h: '4. Broker connection', p: [
        'You connect your own Samco Trade API key. It is stored encrypted in your own database and used only by your installation. Your relationship with your broker is governed by your broker\'s terms, including its rules on API and algorithmic trading.' ] },
      { h: '5. Cost', p: [
        'The software is free. You pay your broker and, if you use one, your AI model provider directly, under their own terms.' ] },
      { h: '6. Acceptable use', p: [
        'Do not use it to trade on accounts you are not authorised to operate, to overload your broker\'s systems, or in breach of exchange or SEBI rules, including the retail algorithmic trading framework that applies to API orders.' ] },
      { h: '7. No guarantee of results', p: [
        'Trading involves substantial risk of loss. No strategy, signal or result shown by the software is a promise of profit. Past or simulated performance does not indicate future results. See the Risk Disclosure.' ] },
      { h: '8. No warranty', p: [
        'The software is provided "as is", without warranty of any kind, as stated in its licence. Its authors and contributors are not liable for trading losses or other damages arising from its use, including software errors, data or connectivity failures, or broker issues.' ] },
    ],
  },
  privacy: {
    title: 'Privacy',
    updated: '1 December 2026',
    intro: `Your installation keeps your data on infrastructure you control. The project itself collects nothing.`,
    sections: [
      { h: '1. What your installation stores', p: [
        'Your sign-in email and a hashed password, your settings, your paper and broker activity, and your encrypted broker API keys — all in the database you run.' ] },
      { h: '2. Who it talks to', p: [
        'Your broker\'s API (market data and, if you enable it, orders), the news sources you configure, and the AI model provider you configure. Each receives only what that call needs; read their privacy policies.' ] },
      { h: '3. AI processing', p: [
        'Headlines, candidate trades and summaries are sent to the AI provider whose key you supply. Do not configure a provider you would not trust with that information.' ] },
      { h: '4. Telemetry', p: [
        'None. The software does not report usage, errors or trading data to the project authors.' ] },
      { h: '5. Deleting your data', p: [
        'Disconnect the broker in Account settings to remove its stored keys. To remove everything, delete your installation\'s database volume.' ] },
    ],
  },
  risk: {
    title: 'Risk Disclosure',
    updated: '5 July 2026',
    intro: `Please read this carefully. Trading in securities and derivatives carries a high risk of loss and is not suitable for everyone. Only trade with money you can afford to lose.`,
    sections: [
      { h: '1. Market risk', p: [
        'Prices move unpredictably. You can lose part or all of your capital. Investments in securities markets are subject to market risks; read all related documents carefully before investing.' ] },
      { h: '2. Derivatives & leverage', p: [
        'Options and futures are leveraged: small price moves can cause large losses that may exceed your initial outlay. Commodity and index derivatives can be especially volatile.' ] },
      { h: '3. Simulated (paper) results', p: [
        'Paper-mode results are HYPOTHETICAL. They are generated on live prices but without real order execution, real fills, slippage in stressed markets, or the emotional pressure of real money. Simulated performance does NOT guarantee — and often overstates — live results.' ] },
      { h: '4. No guaranteed returns', p: [
        BRAND + ' does not promise profits or any win rate. Any statistic shown (returns, win rate, drawdown) is historical or simulated and is not a prediction. Do not rely on it as an assurance of future performance.' ] },
      { h: '5. Automation risk', p: [
        'Automated trading depends on software, data feeds, and connectivity that can fail, lag, or behave unexpectedly. Orders may be missed, duplicated, or filled at unfavourable prices. You are responsible for monitoring your account and your broker\'s risk controls.' ] },
      { h: '6. Your responsibility & regulatory note', p: [
        BRAND + ' is trading software, not a SEBI-registered investment adviser, research analyst, or stockbroker, and does not provide personalised advice. You make your own trading decisions and are responsible for their outcomes and for your own tax and regulatory compliance. If you need advice, consult a SEBI-registered professional.' ] },
    ],
  },
};

export default function Legal({ doc, onClose }: { doc: LegalDoc; onClose: () => void }) {
  const d = DOCS[doc];
  const tabs: { id: LegalDoc; label: string }[] = [
    { id: 'terms', label: 'Terms' },
    { id: 'privacy', label: 'Privacy' },
    { id: 'risk', label: 'Risk Disclosure' },
  ];
  return (
    <div className="legal-view">
      <nav className="legal-nav">
        <button className="legal-brand" onClick={onClose}>
          <span className="legal-mark">G</span> Green Book
        </button>
        <div className="legal-tabs">
          {tabs.map(t => (
            <a key={t.id} href={`#/${t.id}`} className={`legal-tab ${t.id === doc ? 'active' : ''}`}>{t.label}</a>
          ))}
        </div>
        <button className="legal-close" onClick={onClose}>← Back</button>
      </nav>
      <article className="legal-doc">
        <h1>{d.title}</h1>
        <div className="legal-updated">Last updated {d.updated}</div>
        <p className="legal-intro">{d.intro}</p>
        {d.sections.map(s => (
          <section key={s.h}>
            <h2>{s.h}</h2>
            {s.p.map((para, i) => <p key={i}>{para}</p>)}
          </section>
        ))}
        <div className="legal-foot">
          This document is a working draft for a paper-first trading-software product and should be
          reviewed by qualified legal counsel before public launch. Contact: {CONTACT}
        </div>
      </article>
    </div>
  );
}
