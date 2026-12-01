// The user's live auto-trader strategies, from the paper-trade backend
// (/api/strategies via the /itb proxy).
//
// Was pointed at the archived openclaw chat backend (VITE_OPENCLAW_URL,
// port 42617) which no longer runs — that broke the Strats dock tab and
// flooded the console with ERR_CONNECTION_REFUSED. Repointed 2026-07-07.

import { itb } from './itbApi';

export interface StrategyListItem {
  id: number;
  name: string;
  description?: string | null;
  type?: string;
  segment?: string;
  status: string;                 // active | shadow | paused | stopped
  win_rate_pct?: number;
  trade_count?: number;
  wins?: number;
  losses?: number;
  realised_pnl?: number;
  unrealised_pnl?: number;
  open_positions?: number;
  max_drawdown_pct?: number;
}

export async function listMyStrategies(): Promise<StrategyListItem[]> {
  try {
    const r = await itb.get<StrategyListItem[] | { strategies: StrategyListItem[] }>('/api/strategies');
    return Array.isArray(r) ? r : (r?.strategies ?? []);
  } catch {
    return [];
  }
}

export async function deleteMyStrategy(sid: string | number): Promise<boolean> {
  try {
    await itb.del(`/api/strategies/${encodeURIComponent(sid)}`);
    return true;
  } catch {
    return false;
  }
}

export async function setStrategyPaused(sid: string | number, pause: boolean): Promise<boolean> {
  try {
    await itb.post(`/api/strategies/${encodeURIComponent(sid)}/${pause ? 'pause' : 'resume'}`);
    return true;
  } catch {
    return false;
  }
}

export function isLoggedIn(): boolean {
  return !!localStorage.getItem('USER_DATA');
}
