import Icon from '../primitives/Icon';

const ACCENTS: Record<string, string> = { blue: '#2563EB', teal: '#0D9488', violet: '#7C3AED', amber: '#D97706' };

interface Tweaks { theme: string; accent: string; showReasoning: boolean; dockHeight: number; }
// onSignOut accepted for backwards compat with older callers but the
// button is no longer rendered here — sign-out moved to the profile
// menu in the top-right corner where users actually look for it.
interface TweaksPanelProps { tweaks: Tweaks; setTweaks: (t: Tweaks) => void; onClose: () => void; onSignOut?: () => void; }

export default function TweaksPanel({ tweaks, setTweaks, onClose }: TweaksPanelProps) {
  const set = (k: keyof Tweaks, v: any) => {
    const next = { ...tweaks, [k]: v };
    setTweaks(next);
    if (k === 'theme') document.documentElement.dataset.theme = v;
    if (k === 'accent') document.documentElement.style.setProperty('--accent', ACCENTS[v] || ACCENTS.blue);
  };
  return (
    <div className="tweaks fade-in">
      <h4>Tweaks <button className="iconbtn" style={{ width: 24, height: 24 }} onClick={onClose}><Icon name="close" size={12} /></button></h4>
      <div className="row"><span className="k">Theme</span>
        <div className="sw">
          <button className={tweaks.theme === 'light' ? 'on' : ''} onClick={() => set('theme', 'light')}>Light</button>
          <button className={tweaks.theme === 'dark' ? 'on' : ''} onClick={() => set('theme', 'dark')}>Dark</button>
        </div>
      </div>
      <div className="row"><span className="k">Accent</span>
        <select value={tweaks.accent} onChange={e => set('accent', e.target.value)}>
          {Object.keys(ACCENTS).map(a => <option key={a} value={a}>{a}</option>)}
        </select>
      </div>
      <div className="row"><span className="k">Reasoning trace</span>
        <div className="sw">
          <button className={tweaks.showReasoning ? 'on' : ''} onClick={() => set('showReasoning', true)}>On</button>
          <button className={!tweaks.showReasoning ? 'on' : ''} onClick={() => set('showReasoning', false)}>Off</button>
        </div>
      </div>
      <div className="row"><span className="k">Dock width</span>
        <input type="range" min="280" max="720" step="20" value={tweaks.dockHeight} onChange={e => set('dockHeight', +e.target.value)} style={{ background: 'var(--paper-2)', border: '1px solid var(--line-2)', borderRadius: 6 }} />
      </div>
    </div>
  );
}
