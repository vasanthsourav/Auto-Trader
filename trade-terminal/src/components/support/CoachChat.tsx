// AI portfolio chat — a floating coach that answers questions about YOUR own
// trading data ("where am I losing?", "what should I practise?"). Grounded in
// your real numbers; practice/education, not advice. Bottom-left so it doesn't
// clash with the support widget (bottom-right).

import { useEffect, useRef, useState } from 'react';
import { coachChat, type ChatMsg } from '../../lib/itbApi';

const SUGGESTIONS = [
  'Where am I losing the most?',
  'What should I practise next?',
  'Is my risk under control?',
];

export default function CoachChat() {
  const [open, setOpen] = useState(false);
  const [msgs, setMsgs] = useState<ChatMsg[]>([]);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const bodyRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bodyRef.current?.scrollTo({ top: bodyRef.current.scrollHeight, behavior: 'smooth' });
  }, [msgs, busy]);

  const send = async (text: string) => {
    const q = text.trim();
    if (!q || busy) return;
    const next = [...msgs, { role: 'user' as const, content: q }];
    setMsgs(next);
    setInput('');
    setBusy(true);
    try {
      const r = await coachChat(q, next.slice(-6));
      setMsgs(m => [...m, { role: 'assistant', content: r.answer }]);
    } catch {
      setMsgs(m => [...m, { role: 'assistant', content: 'Something went wrong — try again in a moment.' }]);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ position: 'fixed', left: 20, bottom: 20, zIndex: 60 }}>
      {open && (
        <div style={{
          position: 'absolute', left: 0, bottom: 60, width: 340, maxWidth: '92vw',
          height: 460, maxHeight: '72vh', display: 'flex', flexDirection: 'column',
          background: 'var(--paper, #fff)', color: 'var(--ink, #0f172a)',
          border: '1px solid var(--line, #e2e8f0)', borderRadius: 16,
          boxShadow: '0 24px 60px rgba(0,0,0,0.22)', overflow: 'hidden',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '12px 14px', borderBottom: '1px solid var(--line, #e2e8f0)' }}>
            <span style={{ fontSize: 16 }}>🧠</span>
            <b style={{ fontSize: 13.5 }}>Your AI coach</b>
            <span style={{ fontSize: 10, color: '#059669', fontWeight: 700, background: 'rgba(5,150,105,0.1)', borderRadius: 99, padding: '2px 7px' }}>on your data</span>
            <button onClick={() => setOpen(false)} style={{ marginLeft: 'auto', background: 'none', border: 'none', cursor: 'pointer', fontSize: 18, color: 'var(--mute)' }}>×</button>
          </div>

          <div ref={bodyRef} style={{ flex: 1, overflowY: 'auto', padding: 14, display: 'flex', flexDirection: 'column', gap: 10 }}>
            {msgs.length === 0 && (
              <div>
                <div style={{ fontSize: 12.5, color: 'var(--ink-2, #475569)', marginBottom: 10 }}>
                  Ask me about your own trading — I read your win rate, drawdown and edge map. Practice, not advice.
                </div>
                {SUGGESTIONS.map(s => (
                  <button key={s} onClick={() => send(s)} style={{ display: 'block', width: '100%', textAlign: 'left', fontSize: 12, padding: '8px 10px', marginBottom: 6, borderRadius: 9, border: '1px solid var(--line, #e2e8f0)', background: 'var(--paper-2, #f8fafc)', cursor: 'pointer', color: 'var(--ink, #0f172a)' }}>
                    {s}
                  </button>
                ))}
              </div>
            )}
            {msgs.map((m, i) => (
              <div key={i} style={{ alignSelf: m.role === 'user' ? 'flex-end' : 'flex-start', maxWidth: '85%' }}>
                <div style={{
                  fontSize: 12.5, lineHeight: 1.5, padding: '8px 11px', borderRadius: 12,
                  background: m.role === 'user' ? '#059669' : 'var(--paper-2, #f1f5f9)',
                  color: m.role === 'user' ? '#fff' : 'var(--ink, #0f172a)',
                }}>{m.content}</div>
              </div>
            ))}
            {busy && <div style={{ fontSize: 12, color: 'var(--mute)' }}>Coach is thinking…</div>}
          </div>

          <div style={{ display: 'flex', gap: 8, padding: 10, borderTop: '1px solid var(--line, #e2e8f0)' }}>
            <input value={input} onChange={e => setInput(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter') send(input); }}
              placeholder="Ask about your trading…"
              style={{ flex: 1, padding: '9px 11px', borderRadius: 9, border: '1px solid var(--line, #cbd5e1)', fontSize: 13, background: 'var(--paper,#fff)', color: 'var(--ink,#0f172a)' }} />
            <button onClick={() => send(input)} disabled={busy || !input.trim()} style={{ padding: '0 14px', borderRadius: 9, border: 'none', background: '#059669', color: '#fff', fontWeight: 700, cursor: 'pointer', opacity: busy || !input.trim() ? 0.6 : 1 }}>↑</button>
          </div>
        </div>
      )}

      <button onClick={() => setOpen(o => !o)} aria-label="AI coach" title="Ask your AI coach"
        style={{ width: 52, height: 52, borderRadius: '50%', border: 'none', cursor: 'pointer',
          background: '#059669', color: '#fff', fontSize: 22, boxShadow: '0 8px 24px rgba(5,150,105,0.4)' }}>
        {open ? '×' : '🧠'}
      </button>
    </div>
  );
}
