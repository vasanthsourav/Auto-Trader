"""
Pre-market scanner. Phase-1 stub — runs once at 09:14 IST and refreshes
the F&O universe so signal generation has fresh strikes by 09:15.
"""

from __future__ import annotations

from typing import Any

import structlog

from . import instruments
from . import samco_auth
from app.repositories import users as users_data
from .user_context import using_uid

log = structlog.get_logger("scanner")


async def pre_market_scan() -> dict[str, Any]:
    """Refresh the F&O universe under the first authenticated user."""
    log.info("pre_market_scan_start")
    for uid in await users_data.list_users():
        if not await samco_auth.get_token_for(uid):
            continue
        try:
            with using_uid(uid):
                u = await instruments.refresh_universe()
                instruments.invalidate_matcher()
                log.info("pre_market_scan_done", count=len(u["underlyings"]))
                return {"ok": True, "count": len(u["underlyings"])}
        except Exception as e:
            log.error("pre_market_scan_failed", uid=uid, err=str(e))
    return {"ok": False, "reason": "no authenticated user"}
