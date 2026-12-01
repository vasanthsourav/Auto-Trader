"""Samco adapter — the public Samco Trade API (https://tradeapi.samco.in)."""
from __future__ import annotations

from typing import Any

from .. import samco3, samco_auth
from ..tradeapi import client as _api
from ..tradeapi import mapping as _map


class SamcoAdapter:
    name = "samco"
    # Real orders stay behind the live opt-in (settings + caps + IP check); the
    # paper broker simulates fills and never calls place_order here.
    paper_only = True

    async def validate_credentials(self, creds: dict[str, Any]) -> dict[str, Any]:
        """Prove the key works before it is stored: open a session, read limits."""
        key, secret = (creds.get("apiKey") or "").strip(), (creds.get("apiSecret") or "").strip()
        if not key or not secret:
            return {"ok": False, "reason": "API key and API secret are both required"}
        try:
            sess = await _api.create_session(key, secret)
            await _api.request("GET", "/limit/getLimits", token=sess["sessionToken"],
                               category="limits")
        except _api.TradeApiError as e:
            hint = {"EOAUTH001": "the API key is wrong or the app is not active",
                    "EOAUTH008": "the API secret is wrong"}.get(e.code or "", "")
            return {"ok": False, "reason": f"Samco rejected the key: {e}" + (f" ({hint})" if hint else "")}
        return {"ok": True, "accountName": sess.get("accountName") or sess.get("accountID")}

    async def ensure_session(self, uid: str) -> bool:
        tok = await samco_auth.get_token_for(uid)
        if not tok:
            return False
        samco3.set_session(uid, tok)
        return True

    async def get_quote(self, symbol_or_token: str) -> dict[str, Any]:
        return await samco3.get_quote(symbol_or_token)

    async def multi_quote(self, symbols: list[str]) -> list[dict[str, Any]]:
        return await samco3.multi_quote(symbols)

    async def get_option_chain(self, underlying: str, expiry: str,
                               exchange: str) -> dict[str, Any]:
        return await samco3.get_option_chain(underlying, expiry, exchange)

    async def place_order(self, **kwargs: Any) -> dict[str, Any]:
        raise NotImplementedError("Live orders go through the live opt-in path, never the adapter.")


__all__ = ["SamcoAdapter", "_map"]
