"""Replica client — not available in this build. Callers catch and fall back."""
from __future__ import annotations

from typing import Any


class _Unavailable(RuntimeError):
    pass


async def _ensure_stub() -> Any:
    raise _Unavailable("market-data replica not available in this build")


async def get_quote(*_a: Any, **_k: Any) -> Any:
    raise _Unavailable("market-data replica not available in this build")


get_multi_quote = get_option_chain = get_market_data = get_quote
