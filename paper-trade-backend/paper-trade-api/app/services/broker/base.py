"""BrokerAdapter — the five methods the engine needs from any broker."""

from __future__ import annotations

from typing import Any, Protocol


class BrokerAdapter(Protocol):
    """Implementations wrap one broker's API. All quote/token semantics
    follow the engine's conventions (symbols like NIFTY07JUL2624300CE,
    tokens like 41734_NFO, index tokens negative)."""

    name: str
    paper_only: bool

    async def ensure_session(self, uid: str) -> bool:
        """Bind/refresh the user's session for this request context."""
        ...

    async def get_quote(self, symbol_or_token: str) -> dict[str, Any]:
        """{symbol, token, ltp, change, changePct, ...} or {}."""
        ...

    async def multi_quote(self, symbols: list[str]) -> list[dict[str, Any]]:
        ...

    async def get_option_chain(self, underlying: str, expiry: str,
                               exchange: str) -> dict[str, Any]:
        ...

    async def place_order(self, **kwargs: Any) -> dict[str, Any]:
        """LIVE order placement. Paper-mode adapters raise — the paper
        broker simulates fills without ever reaching here."""
        ...

    async def validate_credentials(self, creds: dict[str, Any]) -> dict[str, Any]:
        """The legitimacy gate (2026-07-03): call the broker's API with the
        user's keys and prove they work BEFORE anything is stored. Returns
        {ok: bool, accountName?: str, reason?: str}. A key that can't fetch
        the user's own profile/funds is never saved."""
        ...
