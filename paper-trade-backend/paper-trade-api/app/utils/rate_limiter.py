"""Async sliding-window rate limiter for external API clients.

Why this exists
---------------
On 2026-06-01 we got an escalation from Samco infra: a single user generated
122k requests in 12 hours. The mitigations applied that day — cron jitter,
60s caches on get_option_chain and candles, 15s LTP cache, F&O universe
tiering — reduced volume but only by reshaping our own polling patterns.
None of them put a *hard ceiling* on the outbound rate.

This module is the hard ceiling. Every call routed through ``acquire()``
is held back until a slot is free in the sliding window. The server-side
limit is never exceeded because we never *send* faster than the cap, no
matter how many concurrent tasks ask to.

Contract (from rate-limiter-skill.md, applied here)
---------------------------------------------------
1. Every outbound Samco call goes through one shared limiter — see
   ``samco3._graphql`` for the integration point.
2. Throttle by waiting, never by dropping. ``acquire()`` blocks until a
   slot opens; it never raises and never silently discards.
3. The cap is a config value (``samco3.max_requests_per_second``), not a
   magic number inline at a call site.
4. Concurrency-safe via ``asyncio.Lock``; the lock is released while we
   sleep so other coroutines can make progress.
5. Monotonic clock — wall-clock jumps would corrupt the window state.

Scope
-----
This is an **in-process** limiter. paper-trade-api currently runs as a
single replica per environment; one shared module-level instance is the
correct level. If we ever scale to multiple replicas sharing one Samco
key, swap the bookkeeping for a Redis Lua sliding-window script keyed by
the API key — the public ``acquire()`` shape stays the same, so call
sites don't change. See rate-limiter-skill.md "Scaling beyond one
process" for the upgrade path.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from contextlib import asynccontextmanager
from typing import AsyncIterator

import structlog

log = structlog.get_logger(__name__)


class AsyncRateLimiter:
    """Sliding-window rate limiter for ``asyncio`` callers.

    Guarantees that at most ``max_requests`` calls START within any
    rolling ``per_seconds`` window. A request that would breach the cap
    waits until the oldest in-window timestamp falls out.

    Parameters
    ----------
    max_requests:
        The cap. Default 10 — conservative; raise via config if Samco
        documents a higher allowance.
    per_seconds:
        Window size in seconds. Default 1.0.
    name:
        Identifier used in throttle logs (e.g. ``"samco3"``). Lets us
        distinguish multiple limiters in dashboards.
    slow_log_threshold_s:
        Emit one ``rate_limiter_throttled`` log line per acquire that
        had to wait longer than this. Default 0.1s — quiet on the happy
        path, loud when the cap is biting.
    """

    def __init__(self, max_requests: int, per_seconds: float = 1.0,
                 *, name: str = "default",
                 slow_log_threshold_s: float = 0.1) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1")
        if per_seconds <= 0:
            raise ValueError("per_seconds must be > 0")
        self._max = max_requests
        self._window = per_seconds
        self._name = name
        self._slow_log_threshold = slow_log_threshold_s
        self._lock = asyncio.Lock()
        self._stamps: deque[float] = deque()

        # Cheap counters for ops to read via ``stats()``. Not Prometheus
        # gauges — just enough so a developer can poll them from a REPL
        # or a /healthz handler. If we ever wire metrics, expose these.
        self._acquired = 0
        self._throttled = 0
        self._total_wait_s = 0.0

        # 60-second ring buffer for the dashboard sparkline. Indexed by
        # monotonic second; each slot holds (second_id, count). We only
        # ever overwrite stale slots so reads are lock-free.
        self._timeline: list[tuple[int, int]] = [(-1, 0)] * 60
        self._started_at = time.monotonic()

    async def acquire(self) -> None:
        """Block until a request slot is available, then claim it.

        Implementation notes (these matter for correctness):
        - We use ``time.monotonic()`` so wall-clock jumps (NTP, DST)
          never poison the window.
        - The loop sleeps with the lock RELEASED, so other coroutines
          can drain the queue or claim freed slots while we wait.
        - We re-check after sleeping because another coroutine may have
          claimed the slot we were waiting for.
        """
        start = time.monotonic()
        while True:
            wait_for = 0.0
            async with self._lock:
                now = time.monotonic()
                # Evict timestamps that have aged out of the window.
                while self._stamps and now - self._stamps[0] >= self._window:
                    self._stamps.popleft()
                if len(self._stamps) < self._max:
                    self._stamps.append(now)
                    self._acquired += 1
                    waited = now - start
                    self._total_wait_s += waited
                    # Stamp the per-second timeline. We overwrite the
                    # slot if it's from an older second so the ring
                    # naturally rolls without housekeeping.
                    sec_id = int(now)
                    slot = sec_id % 60
                    prev_id, prev_count = self._timeline[slot]
                    self._timeline[slot] = (
                        sec_id,
                        prev_count + 1 if prev_id == sec_id else 1,
                    )
                    if waited >= self._slow_log_threshold:
                        self._throttled += 1
                        log.info("rate_limiter_throttled",
                                 limiter=self._name,
                                 waited_ms=int(waited * 1000),
                                 in_window=len(self._stamps),
                                 cap=self._max)
                    return
                # Cap is full. Compute how long until the oldest
                # timestamp falls out of the window.
                wait_for = self._window - (now - self._stamps[0])
            # Release lock while sleeping; re-test on wake.
            await asyncio.sleep(max(wait_for, 0.001))

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[None]:
        """Allow ``async with limiter():`` as syntactic sugar."""
        await self.acquire()
        yield

    async def __aenter__(self) -> "AsyncRateLimiter":
        await self.acquire()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        # Nothing to release — the timestamp lives in the window until
        # it ages out. This is by design: we cap rate of START, not
        # concurrency. If we ever want a concurrency cap, layer an
        # asyncio.Semaphore on top.
        return None

    def stats(self) -> dict[str, float | int | list[int]]:
        """Snapshot counters + 60-second timeline for diagnostics.

        Returned shape (designed to drop straight into the dashboard
        card without further massaging):

            {
              "name": "samco3",
              "cap_per_window": 10,
              "window_s": 1.0,
              "acquired_total": 4_218,        # lifetime hits since boot
              "throttled_total": 7,           # times we had to wait > 100ms
              "avg_wait_ms": 3,               # avg time blocked in queue
              "in_window": 4,                 # hits in the last 1s (live rate)
              "uptime_s": 6_134,              # so the UI can compute hits/min, etc.
              "timeline": [0, 0, 1, 3, ...],  # 60 ints, oldest→newest (now-1s last)
            }
        """
        return {
            "name": self._name,
            "cap_per_window": self._max,
            "window_s": self._window,
            "acquired_total": self._acquired,
            "throttled_total": self._throttled,
            "avg_wait_ms": (
                int((self._total_wait_s / self._acquired) * 1000)
                if self._acquired else 0
            ),
            "in_window": len(self._stamps),
            "uptime_s": int(time.monotonic() - self._started_at),
            "timeline": self._read_timeline(),
        }

    def _read_timeline(self) -> list[int]:
        """Materialise the 60-second ring buffer in chronological order
        (oldest second first). Stale slots from > 60 s ago read as 0."""
        now_sec = int(time.monotonic())
        out: list[int] = []
        for offset in range(59, -1, -1):    # 59s ago → now
            target_sec = now_sec - offset
            slot = target_sec % 60
            sec_id, count = self._timeline[slot]
            out.append(count if sec_id == target_sec else 0)
        return out
