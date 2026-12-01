/** GO / NO-GO board — the morning's silent failures as one row of cells. */
import { useEffect, useRef, useState } from 'react';
import { itb } from '../../lib/itbApi';

type Cell = { name: string; ok: boolean; detail: string };

export default function ReadinessBoard({ token }: { token: string }) {
  const [d, setD] = useState<{ go: boolean; asOf: string; cells: Cell[] } | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    let t: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const r = await itb.get<{ go: boolean; asOf: string; cells: Cell[] }>(
          `/api/admin/readiness?adminToken=${encodeURIComponent(token)}`);
        if (alive.current) setD(r);
      } catch { /* keep last */ }
      finally { if (alive.current) t = setTimeout(load, 30000); }
    };
    load();
    return () => { alive.current = false; clearTimeout(t); };
  }, [token]);
  if (!d) return null;
  return (
    <div style={{
      display: 'flex', gap: 1, borderRadius: 10, overflow: 'hidden', marginBottom: 14,
      border: `1.5px solid ${d.go ? 'var(--up)' : 'var(--down)'}`, background: 'var(--line)',
    }}>
      <div style={{
        padding: '10px 16px', minWidth: 92, display: 'flex', flexDirection: 'column',
        justifyContent: 'center', background: d.go ? 'var(--up)' : 'var(--down)', color: '#fff',
      }}>
        <b style={{ fontSize: 17, letterSpacing: '.02em' }}>{d.go ? 'GO' : 'NO-GO'}</b>
        <span style={{ fontSize: 10, opacity: .85, fontVariantNumeric: 'tabular-nums' }}>{d.asOf}</span>
      </div>
      {d.cells.map(c => (
        <div key={c.name} title={c.detail} style={{
          flex: 1, padding: '8px 12px', background: 'var(--card)', textAlign: 'left', minWidth: 0,
        }}>
          <div style={{ fontSize: 10, textTransform: 'uppercase', letterSpacing: '.08em',
                        color: c.ok ? 'var(--up)' : 'var(--down)', fontWeight: 700 }}>
            {c.ok ? '●' : '■'} {c.name}
          </div>
          <div style={{ fontSize: 11, color: 'var(--mute)', whiteSpace: 'nowrap',
                        overflow: 'hidden', textOverflow: 'ellipsis' }}>{c.detail}</div>
        </div>
      ))}
    </div>
  );
}
