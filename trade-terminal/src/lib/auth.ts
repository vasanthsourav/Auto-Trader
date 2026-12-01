// Sign-in for the self-hosted terminal: a local email + password account.
// The backend sets a signed, httpOnly session cookie; USER_DATA in localStorage
// only remembers WHO is signed in (it is not a credential). The broker is
// connected separately with a Trade API key, server-side.

export function getSession() {
  const stored = localStorage.getItem('USER_DATA');
  if (!stored) return null;
  try { return JSON.parse(stored); } catch { return null; }
}

export function clearSession() {
  localStorage.removeItem('USER_DATA');
}

async function productAuth(path: string, body: Record<string, unknown>) {
  const res = await fetch(`/itb${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    credentials: 'include',
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data?.success) {
    return { ok: false, msg: data?.error?.message || 'Sign-in failed' };
  }
  const session = { acctId: data.userId, provider: 'email' };
  localStorage.setItem('USER_DATA', JSON.stringify(session));
  return { ok: true };
}

export async function emailRegister(email: string, password: string, name?: string) {
  return productAuth('/api/auth/register', { email, password, name });
}

export async function emailLogin(email: string, password: string) {
  return productAuth('/api/auth/email-login', { email, password });
}
