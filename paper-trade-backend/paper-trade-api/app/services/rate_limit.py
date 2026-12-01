"""In-process sliding-window rate limiter (2026-07-06 hardening).

Caps abuse-prone auth/billing mutations — brute force, OTP-bombing,
credential stuffing — without an external dependency. The strict bucket
is tight (auth mutations); a generous global bucket is a runaway-client
safety net that normal app polling never trips.

Single-worker in-memory: each worker keeps its own window, so on a
multi-worker/multi-host deploy the effective limit scales with worker
count. When that matters, swap `_hits` for a Redis-backed store — the
`check()` contract stays identical.
"""
from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Deque

from starlette.requests import Request
from starlette.responses import JSONResponse

# (limit, window_seconds) per bucket
_STRICT = (15, 60)      # auth mutations — 15 / min / IP (OTP + login brute force)
_DEFAULT = (600, 60)    # per-(IP, PATH) — a polling SPA hits many endpoints, so
                        # this MUST be per-endpoint, not one shared counter, or a
                        # normal dashboard 429s itself. 600/min/endpoint/IP is
                        # generous for polling yet still catches a runaway loop.

# exact paths that get the strict bucket
_STRICT_PATHS = {
    "/api/auth/generate-otp",
    "/api/auth/submit-otp",
    "/api/auth/login",
    "/api/auth/email-login",
    "/api/auth/register",
    "/api/auth/set-secret",
}
# never rate-limited — server-to-server callbacks and liveness probes
_EXEMPT_PREFIXES = (
    "/api/billing/razorpay/webhook",
    "/api/health",
    "/api/readiness",
)

_hits: dict[str, Deque[float]] = defaultdict(deque)
_req_count = 0


def _client_ip(req: Request) -> str:
    # behind the vite dev proxy / nginx, the real client is the first XFF hop
    xff = req.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return req.client.host if req.client else "unknown"


def _bucket(path: str):
    """(bucket_name, limit, window) — or None when the path is exempt."""
    for ex in _EXEMPT_PREFIXES:
        if path.startswith(ex):
            return None
    if path in _STRICT_PATHS:
        return ("strict", *_STRICT)
    return ("default", *_DEFAULT)


def _sweep(now: float) -> None:
    """Drop windows with no recent hits so memory can't grow unbounded."""
    stale = [k for k, dq in _hits.items() if not dq or now - dq[-1] > 3600]
    for k in stale:
        _hits.pop(k, None)


def check(req: Request) -> tuple[bool, int]:
    """(allowed, retry_after_seconds). Slides a per-(ip, bucket) window."""
    global _req_count
    b = _bucket(req.url.path)
    if b is None:
        return True, 0
    name, limit, window = b
    now = time.time()

    _req_count += 1
    if _req_count % 10000 == 0:
        _sweep(now)

    ip = _client_ip(req)
    # strict = shared across auth paths (brute-force spans login/otp); default =
    # per-endpoint so one polled endpoint can't starve the whole SPA's budget.
    key = f"strict:{ip}" if name == "strict" else f"default:{req.url.path}:{ip}"
    dq = _hits[key]
    cutoff = now - window
    while dq and dq[0] < cutoff:
        dq.popleft()
    if len(dq) >= limit:
        retry = int(window - (now - dq[0])) + 1
        return False, max(1, retry)
    dq.append(now)
    return True, 0


async def middleware(request: Request, call_next):
    allowed, retry = check(request)
    if not allowed:
        return JSONResponse(
            {"error": "rate_limited",
             "message": "Too many requests — please slow down and retry shortly."},
            status_code=429,
            headers={"Retry-After": str(retry)},
        )
    return await call_next(request)
