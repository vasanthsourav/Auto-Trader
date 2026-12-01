"""Bounded-concurrency batching for symbol fan-outs.

Several scan paths (signals.generate_signals, commodity_signals,
samco3.multi_quote, paper_broker.refresh_ltps) fan out one
``samco3.get_quote`` / ``get_option_chain`` / ``candles`` call per
symbol in a single ``asyncio.gather``. With 200+ F&O underlyings this
floods Samco's gateway and triggers 429 rate-limit errors that nuke
the whole scan.

``batched_gather`` runs the same coroutines in waves of ``batch_size``
(default from config ``trading.scan_batch_size``, ships at 100). One
wave completes fully before the next starts, so peak concurrent
requests is bounded to ``batch_size`` regardless of input size.
``return_exceptions=True`` matches the standard ``asyncio.gather``
contract — a single bad symbol never poisons the wave.

Single source of truth for the batch size: change the config knob,
every fan-out updates next reload.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Iterable, Sequence, TypeVar

from config.config_context import config


T = TypeVar("T")
R = TypeVar("R")


def _default_batch_size() -> int:
    """Read the configured batch size, fall back to 100 if the config
    knob isn't set (older profiles)."""
    return int(getattr(config.trading, "scan_batch_size", 100))


async def batched_gather(
    items: Sequence[T],
    coro_fn: Callable[[T], Awaitable[R]],
    *,
    batch_size: int | None = None,
    pause_between_batches_s: float = 0.0,
    return_exceptions: bool = True,
) -> list[R | BaseException]:
    """Run ``coro_fn(item)`` for every item in ``items``, in waves of
    ``batch_size``. Returns results in input order (same as
    ``asyncio.gather``).

    ``pause_between_batches_s`` adds a small sleep between waves —
    useful when the upstream tracks requests-per-second rather than
    requests-in-flight. 0 = back-to-back waves.

    Implementation note: each wave is built fresh from the slice so
    that exceptions in one wave don't carry forward and block the
    next wave's launch.
    """
    if not items:
        return []
    bs = max(1, batch_size if batch_size is not None else _default_batch_size())
    out: list[Any] = []
    for i in range(0, len(items), bs):
        wave = list(items[i:i + bs])
        results = await asyncio.gather(
            *(coro_fn(it) for it in wave),
            return_exceptions=return_exceptions,
        )
        out.extend(results)
        if pause_between_batches_s > 0 and i + bs < len(items):
            await asyncio.sleep(pause_between_batches_s)
    return out


async def batched_gather_coros(
    coros: Iterable[Awaitable[R]],
    *,
    batch_size: int | None = None,
    pause_between_batches_s: float = 0.0,
    return_exceptions: bool = True,
) -> list[R | BaseException]:
    """Variant for callers that already have the coroutines built (e.g.
    ``[fn(x, y) for x in xs for y in ys]``). Same wave semantics.

    Coroutines from skipped/late waves are NOT scheduled until their
    wave fires, so memory + scheduler pressure stays bounded too.
    """
    coros_list = list(coros)
    if not coros_list:
        return []
    bs = max(1, batch_size if batch_size is not None else _default_batch_size())
    out: list[Any] = []
    for i in range(0, len(coros_list), bs):
        wave = coros_list[i:i + bs]
        results = await asyncio.gather(*wave, return_exceptions=return_exceptions)
        out.extend(results)
        if pause_between_batches_s > 0 and i + bs < len(coros_list):
            await asyncio.sleep(pause_between_batches_s)
    return out
