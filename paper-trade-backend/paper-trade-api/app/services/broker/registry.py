"""Adapter registry + encrypted per-user broker credentials.

user_broker_configs holds WHICH broker a user connected and their API
credentials (AES-256-GCM encrypted, same envelope as samco_sessions).
adapter_for(uid) resolves the right adapter; today that's Samco for
everyone, but the resolution point exists so new brokers slot in without
touching the engine.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data
from .base import BrokerAdapter
from .samco_adapter import SamcoAdapter

log = structlog.get_logger("broker-registry")

_ADAPTERS: dict[str, BrokerAdapter] = {
    "samco": SamcoAdapter(),
}

# What each broker's connect form asks for — served to the settings UI so
# a new broker is one adapter file + one entry here, zero frontend edits.
# `secret: True` fields render as password inputs and are never echoed back.
BROKER_FIELDS: dict[str, dict[str, Any]] = {
    "samco": {
        "label": "Samco Trade API",
        "connectVia": "keys",
        "help": "Create an app at tradeapi.samco.in (API keys page) and paste its "
                "API key and secret. Real orders also need a static IP registered there.",
        "fields": [
            {"key": "apiKey", "label": "API key", "secret": True},
            {"key": "apiSecret", "label": "API secret", "secret": True},
        ],
    },
}

_DDL = """
CREATE TABLE IF NOT EXISTS user_broker_configs (
  user_id BIGINT UNSIGNED NOT NULL,
  broker VARCHAR(32) NOT NULL DEFAULT 'samco',
  creds_encrypted TEXT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'connected',
  live_opt_in TINYINT(1) NOT NULL DEFAULT 0,
  account_name VARCHAR(128) NULL,
  updated_at DATETIME NOT NULL,
  PRIMARY KEY (user_id))"""


async def _ensure() -> None:
    await db.execute(_DDL, {})
    try:  # MySQL 8 has no ADD COLUMN IF NOT EXISTS
        await db.execute(
            "ALTER TABLE user_broker_configs ADD COLUMN account_name VARCHAR(128) NULL", {})
    except Exception:
        pass


async def adapter_for(uid: str) -> BrokerAdapter:
    """The user's connected broker adapter; Samco is the default (it is
    also the auth provider today, so every existing user resolves here)."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT broker FROM user_broker_configs WHERE user_id=:u AND status='connected'",
        {"u": user_id})
    name = (row or {}).get("broker") or "samco"
    return _ADAPTERS.get(name, _ADAPTERS["samco"])


async def get_broker_config(uid: str) -> dict[str, Any]:
    """Settings-UI view — credentials are never returned, only presence."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    catalog = [{"id": k, **{kk: v for kk, v in BROKER_FIELDS.get(k, {}).items()}}
               for k in sorted(_ADAPTERS.keys())]
    row = await db.query_one(
        "SELECT broker, status, live_opt_in, account_name, "
        "creds_encrypted IS NOT NULL AS has_creds, updated_at "
        "FROM user_broker_configs WHERE user_id=:u", {"u": user_id})
    if not row:
        # No explicit config: Samco-login users are implicitly connected
        # (their login IS the broker session); email-account users are not
        # until they connect one (2026-07-03 — product accounts).
        from .. import samco_auth
        has_samco = bool(await samco_auth.get_token_for(uid))
        return {"broker": "samco" if has_samco else None,
                "connected": has_samco, "viaLogin": has_samco,
                "accountName": uid if has_samco else None,
                "liveOptIn": False,
                "supported": sorted(_ADAPTERS.keys()), "catalog": catalog}
    return {"broker": row["broker"], "connected": row["status"] == "connected",
            "viaLogin": not bool(row["has_creds"]),
            "accountName": row.get("account_name"),
            "liveOptIn": bool(row["live_opt_in"]),
            "supported": sorted(_ADAPTERS.keys()), "catalog": catalog}


async def set_broker_config(uid: str, *, broker: str,
                            creds: dict[str, Any] | None = None) -> dict[str, Any]:
    """Connect a broker. Keyed brokers are VALIDATED against the broker's
    own API before anything is stored (2026-07-03) — an illegitimate or
    expired key is rejected, never saved."""
    await _ensure()
    if broker not in _ADAPTERS:
        return {"ok": False,
                "reason": f"broker '{broker}' not supported yet "
                          f"(available: {sorted(_ADAPTERS.keys())})"}
    spec = BROKER_FIELDS.get(broker, {})
    account_name = None
    if spec.get("connectVia") == "keys":
        missing = [f["label"] for f in spec.get("fields", [])
                   if not str((creds or {}).get(f["key"]) or "").strip()]
        if missing:
            return {"ok": False, "reason": f"missing: {', '.join(missing)}"}
        verdict = await _ADAPTERS[broker].validate_credentials(creds or {})
        if not verdict.get("ok"):
            log.info("broker_validation_rejected", uid=uid, broker=broker,
                     reason=verdict.get("reason"))  # creds never logged
            return {"ok": False, "reason": verdict.get("reason") or "validation failed"}
        account_name = verdict.get("accountName")
    user_id = await users_data.ensure_user(uid)
    enc = await db.encrypt(json.dumps(creds)) if creds else None
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """INSERT INTO user_broker_configs
             (user_id, broker, creds_encrypted, status, account_name, updated_at)
           VALUES (:u, :b, :c, 'connected', :n, :t)
           ON DUPLICATE KEY UPDATE broker=:b,
             creds_encrypted=COALESCE(:c, creds_encrypted), status='connected',
             account_name=COALESCE(:n, account_name), updated_at=:t""",
        {"u": user_id, "b": broker, "c": enc, "n": account_name, "t": now})
    log.info("broker_config_saved", uid=uid, broker=broker,
             validated=bool(account_name))  # creds never logged
    return {"ok": True, "broker": broker, "accountName": account_name}


async def user_creds(uid: str) -> dict[str, Any] | None:
    """Decrypted broker credentials for the live execution path. Never
    exposed via any API — internal use by adapters only."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT creds_encrypted FROM user_broker_configs "
        "WHERE user_id=:u AND status='connected'", {"u": user_id})
    if not row or not row.get("creds_encrypted"):
        return None
    raw = await db.decrypt(row["creds_encrypted"])
    try:
        return json.loads(raw) if raw else None
    except Exception:
        return None


async def remove_broker_config(uid: str) -> dict[str, Any]:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    await db.execute("DELETE FROM user_broker_configs WHERE user_id=:u", {"u": user_id})
    return {"ok": True}
