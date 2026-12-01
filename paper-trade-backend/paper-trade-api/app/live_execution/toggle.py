"""Per-user live-trade toggle — the UI switch that arms real orders.

Runtime state (DB) so the user flips it in the app instead of editing env.
It is ONE key in the chain and expresses INTENT only. A real order still
needs, independently: the env master switch, authorisation (allowlist or a
proven record), a configured order API, and dry-run OFF. The toggle can turn
green while orders still can't fire — status() spells out exactly why.
"""
from __future__ import annotations

from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data
from . import config

log = structlog.get_logger("live_toggle")

_DDL = """
CREATE TABLE IF NOT EXISTS live_trade_toggle (
  user_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
  enabled TINYINT NOT NULL DEFAULT 0,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


async def is_on(uid: str) -> bool:
    await _ensure()
    uidn = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT enabled FROM live_trade_toggle WHERE user_id = :u", {"u": uidn})
    return bool(row and row["enabled"])


async def set_on(uid: str, on: bool) -> None:
    await _ensure()
    uidn = await users_data.ensure_user(uid)
    await db.execute(
        "INSERT INTO live_trade_toggle (user_id, enabled) VALUES (:u, :e) "
        "ON DUPLICATE KEY UPDATE enabled = :e, updated_at = NOW()",
        {"u": uidn, "e": 1 if on else 0})
    log.warning("live_toggle_set", uid=uid, enabled=on)


async def authorised(uid: str) -> bool:
    """May this user trade real money at all? Connecting your OWN Samco API
    key/secret proves you control that account, so a connected broker is the
    authorisation for the self-service model. The allowlist is an additional
    path (e.g. accounts not using the connect flow)."""
    if config.in_allowlist(uid):
        return True
    from . import broker_token
    if await broker_token.is_connected(uid):
        return True
    try:
        from app.services.execution import live_ready
        return bool((await live_ready(uid)).get("live"))
    except Exception:  # noqa: BLE001
        return False


async def status(uid: str) -> dict[str, Any]:
    """The whole live-trade picture for the UI — what's on, and what (if
    anything) is still blocking a real order."""
    from . import broker_token
    toggle_on = await is_on(uid)
    master = config.master_enabled()
    auth = await authorised(uid)
    connected = await broker_token.is_connected(uid)
    broker_hint = await broker_token.hint(uid) if connected else None
    dry = config.DRY_RUN

    # A real order fires only when ALL hold. The pasted broker token is the
    # per-user key that "unlocks" live — no token, no live.
    effective = master and connected and toggle_on and auth and not dry
    if effective:
        reason = "LIVE — real orders will be placed on your Samco account."
    elif not master:
        reason = "Live execution is disabled on this server."
    elif not auth:
        reason = "Your account isn't authorised for live trading yet."
    elif not connected:
        reason = "Connect your Samco Trade-API token to enable live orders."
    elif not toggle_on:
        reason = "Broker connected — flip the toggle to go live."
    elif dry:
        reason = "Dry-run is ON — orders are logged, not sent."
    else:
        reason = "Paper."

    return {
        "toggleOn": toggle_on,
        "masterEnabled": master,
        "authorised": auth,
        "brokerConnected": connected,
        "brokerHint": broker_hint,
        "dryRun": dry,
        "effectiveLive": effective,
        "reason": reason,
        # the toggle is only meaningful once the broker is connected
        "canToggle": master and auth and connected,
    }
