"""Shareable track-record cards (2026-07-06).

A user can share an honest, verifiable snapshot of their PAPER track record
via an opaque, signed token — no login needed to view it. The token is
domain-separated from the login cookie (HMAC message is prefixed "share:")
so a share link can NEVER be replayed as an auth cookie.

The public payload is deliberately trimmed: headline honesty metrics only
(win rate, drawdown, days, period) — never trade-level or account detail.
"""
from __future__ import annotations

import hashlib
import hmac
from typing import Any

from app.database import client as db
from app.services import track_record as track_record_mod


def _secret() -> str:
    return db.get_cached_session_secret()


def share_token(uid: str) -> str:
    """Opaque, stable token for this uid's public card."""
    msg = f"share:{uid}"
    sig = hmac.new(_secret().encode(), msg.encode(), hashlib.sha256).hexdigest()[:20]
    return f"{uid}.{sig}"


def resolve_token(token: str | None) -> str | None:
    """Return the uid for a valid share token, else None."""
    if not token or not isinstance(token, str) or token.count(".") != 1:
        return None
    uid, sig = token.split(".")
    expected = hmac.new(_secret().encode(), f"share:{uid}".encode(),
                        hashlib.sha256).hexdigest()[:20]
    if not hmac.compare_digest(sig, expected):
        return None
    return uid.upper()


async def public_card(token: str) -> dict[str, Any] | None:
    """Trimmed, honest snapshot for a share token — or None if invalid."""
    uid = resolve_token(token)
    if not uid:
        return None
    tr = await track_record_mod.build(uid)
    trades = tr.get("trades", {})
    risk = tr.get("risk", {})
    returns = tr.get("returns", {})
    period = tr.get("period", {})
    return {
        "mode": tr.get("mode", "paper"),           # honesty: stated up front
        "winRatePct": trades.get("winRatePct", 0.0),
        "trades": trades.get("total", 0),
        "maxDrawdownPct": risk.get("maxDrawdownPct", 0.0),
        "returnPct": returns.get("pct", 0.0),
        "greenDays": risk.get("greenDays", 0),
        "redDays": risk.get("redDays", 0),
        "tradingDays": period.get("tradingDays", 0),
        "start": period.get("start"),
        "end": period.get("end"),
    }
