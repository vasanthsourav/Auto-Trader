"""HTTP transport for the Samco Trade API: sessions, rate limits, errors.

Auth (v3.2): POST /session/token {apiKey, apiSecret} -> sessionToken, sent as
`x-session-token` on every other call; valid until 08:00 IST the next day.
Keys come from the user's connected broker (encrypted in user_broker_configs)
or, for a single-user install, SAMCO_TRADEAPI_KEY / SAMCO_TRADEAPI_SECRET.

Many failures arrive as HTTP 200 with status "Failure" — every response's
`status` is checked, not just the HTTP code.
"""
from __future__ import annotations

import asyncio
import os
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import structlog

log = structlog.get_logger("tradeapi")
BASE_URL = os.getenv("SAMCO_TRADEAPI_URL", "https://tradeapi.samco.in").rstrip("/")
IST = timezone(timedelta(hours=5, minutes=30))

# Per-session requests/second, from the docs' rate table (IP limits are higher).
LIMITS: dict[str, int] = {
    "session": 5, "quote": 10, "search": 5, "option_chain": 1, "limits": 2,
    "order": 10, "order_status": 100, "order_book": 100, "trade_book": 5,
    "positions": 5, "holdings": 2, "candles": 5, "square_off": 20, "misc": 5,
}


class TradeApiError(Exception):
    def __init__(self, message: str, *, http: int | None = None,
                 code: str | None = None, path: str = ""):
        super().__init__(message)
        self.http, self.code, self.path = http, code, path


class _Window:
    """At most `n` calls in any 1-second window; callers wait, never dropped."""

    def __init__(self, n: int):
        self.n, self.stamps, self.lock = max(1, n), deque(), asyncio.Lock()

    async def __aenter__(self):
        async with self.lock:
            while True:
                now = time.monotonic()
                while self.stamps and now - self.stamps[0] >= 1.0:
                    self.stamps.popleft()
                if len(self.stamps) < self.n:
                    self.stamps.append(now)
                    return self
                await asyncio.sleep(1.0 - (now - self.stamps[0]) + 0.01)

    async def __aexit__(self, *_):
        return False


_windows: dict[tuple[str, str], _Window] = {}
_client: httpx.AsyncClient | None = None
_stats = {"calls": 0, "failures": 0, "throttled_429": 0}


def stats() -> dict[str, int]:
    return dict(_stats)


def _window(token: str | None, category: str) -> _Window:
    key = ((token or "")[-12:], category)
    if key not in _windows:
        _windows[key] = _Window(LIMITS.get(category, LIMITS["misc"]))
    return _windows[key]


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(base_url=BASE_URL, timeout=15.0)
    return _client


async def request(method: str, path: str, *, token: str | None, category: str,
                  params: dict[str, Any] | None = None,
                  json: Any = None) -> dict[str, Any]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["x-session-token"] = token
    for attempt in (1, 2):
        async with _window(token, category):
            _stats["calls"] += 1
            try:
                r = await _http().request(method, path, params=params, json=json,
                                          headers=headers)
            except httpx.HTTPError as e:
                _stats["failures"] += 1
                raise TradeApiError(f"network error: {e!s}"[:200], path=path) from e
        if r.status_code == 429 and attempt == 1:
            _stats["throttled_429"] += 1
            await asyncio.sleep(1.0)
            continue
        break
    try:
        data = r.json()
    except ValueError:
        data = {}
    status = str((data or {}).get("status") or "").lower()
    if r.status_code >= 400 or status in ("failure", "error"):
        _stats["failures"] += 1
        msg = (data or {}).get("statusMessage") or r.text[:160] or f"HTTP {r.status_code}"
        raise TradeApiError(str(msg), http=r.status_code,
                            code=(data or {}).get("errorCode"), path=path)
    return data or {}


# ── sessions ────────────────────────────────────────────────────────────────
_sessions: dict[str, tuple[str, datetime, dict[str, Any]]] = {}


def _expiry_after(now: datetime) -> datetime:
    """Next 08:00 IST, less a 5-minute margin."""
    n = now.astimezone(IST)
    at8 = n.replace(hour=8, minute=0, second=0, microsecond=0)
    if n >= at8:
        at8 += timedelta(days=1)
    return at8 - timedelta(minutes=5)


async def create_session(api_key: str, api_secret: str) -> dict[str, Any]:
    """POST /session/token. Returns the raw response (sessionToken, accountID,
    accountName, exchangeList, …). Raises TradeApiError on bad keys."""
    data = await request("POST", "/session/token", token=None, category="session",
                         json={"apiKey": api_key, "apiSecret": api_secret})
    if not data.get("sessionToken"):
        raise TradeApiError("no sessionToken in response", path="/session/token")
    return data


async def _creds_for(uid: str) -> tuple[str, str] | None:
    try:
        from app.services.broker import registry
        c = await registry.user_creds(uid) or {}
    except Exception:  # noqa: BLE001 — no DB / no row: fall through to env
        c = {}
    k, s = (c.get("apiKey") or "").strip(), (c.get("apiSecret") or "").strip()
    if k and s:
        return k, s
    k, s = os.getenv("SAMCO_TRADEAPI_KEY", "").strip(), os.getenv("SAMCO_TRADEAPI_SECRET", "").strip()
    return (k, s) if k and s else None


async def session_token(uid: str) -> str | None:
    """A valid session token for `uid`, creating/refreshing it as needed.
    None when the user has not connected Trade API keys."""
    now = datetime.now(timezone.utc)
    hit = _sessions.get(uid)
    if hit and hit[1] > now:
        return hit[0]
    creds = await _creds_for(uid)
    if not creds:
        return None
    try:
        data = await create_session(*creds)
    except TradeApiError as e:
        log.warning("tradeapi_session_failed", uid=uid, err=str(e)[:120], code=e.code)
        return None
    _sessions[uid] = (data["sessionToken"], _expiry_after(now),
                      {"accountID": data.get("accountID"), "accountName": data.get("accountName")})
    log.info("tradeapi_session_created", uid=uid, account=data.get("accountID"))
    return data["sessionToken"]


def session_info(uid: str) -> dict[str, Any] | None:
    hit = _sessions.get(uid)
    return None if not hit else {"expiresAt": hit[1].isoformat(), **hit[2]}


def invalidate(uid: str) -> None:
    _sessions.pop(uid, None)
