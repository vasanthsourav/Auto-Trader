// One-click customer support — a floating button that opens WhatsApp, email,
// or Telegram in a single tap. Mounted app-wide (main.tsx) so it's reachable
// from every screen: landing, sign-in, legal, and the dashboard.
//
// Edit the three constants below with your real support handles.

import { useEffect, useRef, useState } from 'react';
import './support.css';

const WHATSAPP_NUMBER = '919999999999';         // country code + number, no '+' or spaces
const SUPPORT_EMAIL = 'support@greenbook.in';
const TELEGRAM_HANDLE = 'greenbook_support';    // without the leading '@'
const PREFILL = 'Hi Green Book support, I need help with ';

const CHANNELS = [
  {
    id: 'whatsapp', label: 'WhatsApp', hint: 'Chat now · fastest',
    color: '#25D366',
    href: `https://wa.me/${WHATSAPP_NUMBER}?text=${encodeURIComponent(PREFILL)}`,
    icon: (
      <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><path d="M17.5 14.4c-.3-.15-1.7-.85-2-.95-.26-.1-.46-.15-.65.15-.2.3-.75.94-.92 1.13-.17.2-.34.22-.63.08-.3-.15-1.25-.46-2.38-1.47-.88-.78-1.47-1.75-1.64-2.05-.17-.3-.02-.46.13-.6.13-.13.3-.34.44-.5.15-.18.2-.3.3-.5.1-.2.05-.37-.02-.52-.08-.15-.65-1.57-.9-2.15-.24-.56-.48-.48-.65-.5h-.56c-.2 0-.5.07-.77.37-.26.3-1 .98-1 2.4 0 1.4 1.02 2.76 1.17 2.96.15.2 2 3.05 4.85 4.28.68.3 1.2.47 1.62.6.68.22 1.3.19 1.78.11.55-.08 1.7-.7 1.94-1.36.24-.67.24-1.24.17-1.36-.07-.12-.26-.2-.56-.34zM12.05 21.5h-.02a9.4 9.4 0 01-4.8-1.32l-.34-.2-3.57.94.95-3.48-.22-.36a9.44 9.44 0 01-1.44-5.02c0-5.2 4.25-9.44 9.47-9.44 2.53 0 4.9.99 6.69 2.78a9.4 9.4 0 012.77 6.68c0 5.2-4.25 9.44-9.46 9.44zm8.05-17.5A11.36 11.36 0 0012.05 0C5.8 0 .72 5.08.72 11.32c0 2 .52 3.95 1.52 5.67L.63 24l7.17-1.88a11.3 11.3 0 004.24.83h.01c6.24 0 11.32-5.08 11.32-11.32 0-3.03-1.18-5.87-3.32-8.01z"/></svg>
    ),
  },
  {
    id: 'email', label: 'Email', hint: SUPPORT_EMAIL,
    color: '#0EA5E9',
    href: `mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent('Green Book support')}`,
    icon: (
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-10 6L2 7"/></svg>
    ),
  },
  {
    id: 'telegram', label: 'Telegram', hint: `@${TELEGRAM_HANDLE}`,
    color: '#229ED9',
    href: `https://t.me/${TELEGRAM_HANDLE}`,
    icon: (
      <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><path d="M21.94 4.3l-3.3 15.56c-.25 1.1-.9 1.37-1.83.85l-5.05-3.72-2.44 2.35c-.27.27-.5.5-1.02.5l.36-5.14L18.5 6.1c.4-.36-.09-.56-.63-.2L6.32 13.1l-5-1.56c-1.08-.34-1.1-1.08.23-1.6L20.53 2.7c.9-.34 1.7.2 1.4 1.6z"/></svg>
    ),
  },
];

export default function SupportWidget() {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', onDoc);
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('mousedown', onDoc); document.removeEventListener('keydown', onKey); };
  }, [open]);

  return (
    <div className="support-fab" ref={ref}>
      {open && (
        <div className="support-menu" role="menu">
          <div className="support-menu-head">
            <b>Talk to us</b>
            <span>We usually reply within minutes</span>
          </div>
          <a className="support-ch support-ch-help"
             href="#/help"
             onClick={() => setOpen(false)}>
            <span className="support-ch-ic" style={{ background: '#059669' }}>
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="12" cy="12" r="10"/><path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12" y2="17"/></svg>
            </span>
            <span className="support-ch-txt">
              <span className="support-ch-label">Browse help guides</span>
              <span className="support-ch-hint">Answers before you ask · fastest</span>
            </span>
            <span className="support-ch-go">→</span>
          </a>
          {CHANNELS.map(c => (
            <a key={c.id} className="support-ch" href={c.href}
               target={c.id === 'email' ? undefined : '_blank'} rel="noreferrer"
               onClick={() => setOpen(false)}>
              <span className="support-ch-ic" style={{ background: c.color }}>{c.icon}</span>
              <span className="support-ch-txt">
                <span className="support-ch-label">{c.label}</span>
                <span className="support-ch-hint">{c.hint}</span>
              </span>
              <span className="support-ch-go">→</span>
            </a>
          ))}
        </div>
      )}
      <button className={`support-btn ${open ? 'open' : ''}`} onClick={() => setOpen(o => !o)}
              aria-label="Customer support" title="Support">
        {open ? (
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
        ) : (
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
        )}
      </button>
    </div>
  );
}
