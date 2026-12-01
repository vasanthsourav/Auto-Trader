"""Per-user Samco Trade-API access token — 'connect your broker to place orders'.

The user pastes their Samco Trade-API access token; we store it encrypted
(AES-GCM via db.encrypt) and use it as the auth for real order placement.
Having a token stored is what UNLOCKS the live toggle: no token → no live.

Tokens are never logged and never returned by any API — only a 'connected'
flag and a masked hint.
"""
from __future__ import annotations

from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data
from . import config

log = structlog.get_logger("broker_token")

_DDL = """
CREATE TABLE IF NOT EXISTS live_broker_tokens (
  user_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
  token_enc TEXT NOT NULL,
  hint VARCHAR(16) NULL,
  connected_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        # api creds (encrypted) enable daily auto-refresh — add for old tables
        for col in ("api_key_enc TEXT NULL", "api_secret_enc TEXT NULL"):
            try:
                await db.execute(f"ALTER TABLE live_broker_tokens ADD COLUMN {col}")
            except Exception:  # noqa: BLE001 — already exists
                pass
        _ready = True


def _hint(token: str) -> str:
    t = token.strip()
    return f"…{t[-4:]}" if len(t) >= 4 else "…"


async def set_token(uid: str, token: str) -> dict[str, Any]:
    await _ensure()
    token = (token or "").strip()
    if len(token) < 8:
        return {"ok": False, "reason": "That doesn't look like a valid access token."}
    uidn = await users_data.ensure_user(uid)
    enc = await db.encrypt(token)
    await db.execute(
        "INSERT INTO live_broker_tokens (user_id, token_enc, hint) VALUES (:u, :t, :h) "
        "ON DUPLICATE KEY UPDATE token_enc = :t, hint = :h, updated_at = NOW()",
        {"u": uidn, "t": enc, "h": _hint(token)})
    log.warning("broker_token_connected", uid=uid, hint=_hint(token))
    return {"ok": True, "hint": _hint(token)}


async def generate_from_api_key(uid: str, api_key: str, api_secret: str) -> dict[str, Any]:
    """V3.2 flow: POST {apiKey, apiSecret} to /session/token, store the returned
    sessionToken. The apiKey/apiSecret come from the Samco Web Dashboard (already
    AES-encrypted) and the calling server's IP must be registered there."""
    import httpx
    api_key = (api_key or "").strip()
    api_secret = (api_secret or "").strip()
    if not api_key or not api_secret:
        return {"ok": False, "reason": "API key and secret are required."}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(
                config.SESSION_TOKEN_URL,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                json={"apiKey": api_key, "apiSecret": api_secret})
        data = r.json()
    except Exception as e:  # noqa: BLE001
        log.warning("session_token_request_failed", uid=uid, err=str(e)[:150])
        return {"ok": False, "reason": f"Could not reach Samco: {str(e)[:120]}"}

    if str(data.get("status")) != "Success" or not data.get("sessionToken"):
        return {"ok": False,
                "reason": data.get("statusMessage") or "Samco rejected the API key/secret "
                          "(check the key, secret, and that this server's IP is registered)."}
    res = await set_token(uid, data["sessionToken"])
    # stash the (encrypted) key+secret so the daily job can re-mint the token
    try:
        uidn = await users_data.ensure_user(uid)
        await db.execute(
            "UPDATE live_broker_tokens SET api_key_enc = :k, api_secret_enc = :s WHERE user_id = :u",
            {"k": await db.encrypt(api_key), "s": await db.encrypt(api_secret), "u": uidn})
    except Exception as e:  # noqa: BLE001 — refresh is a bonus; connect still succeeded
        log.info("broker_creds_store_failed", uid=uid, err=str(e)[:80])
    return res


async def refresh_all() -> dict[str, int]:
    """Re-mint the session token for every user who connected via API key/secret.
    Samco tokens die ~08:00 IST daily; this runs pre-open so live users stay
    connected without re-pasting. Users who only pasted a token (no stored
    creds) are skipped — nothing to refresh from."""
    await _ensure()
    rows = await db.query(
        "SELECT u.samco_uid AS uid, t.api_key_enc, t.api_secret_enc FROM live_broker_tokens t "
        "JOIN users u ON u.id = t.user_id "
        "WHERE t.api_key_enc IS NOT NULL AND t.api_secret_enc IS NOT NULL")
    ok = fail = 0
    for row in rows:
        uid = row.get("uid")
        api_key = await db.decrypt(row["api_key_enc"])
        api_secret = await db.decrypt(row["api_secret_enc"])
        if not api_key or not api_secret or not uid:
            continue
        r = await generate_from_api_key(uid, api_key, api_secret)
        if r.get("ok"):
            ok += 1
        else:
            fail += 1
            log.warning("token_refresh_failed", uid=uid, reason=r.get("reason"))
    if ok or fail:
        log.warning("broker_tokens_refreshed", ok=ok, fail=fail)
    return {"refreshed": ok, "failed": fail}


async def get_token(uid: str) -> str | None:
    """Decrypted token for order placement. Internal use only — never expose."""
    await _ensure()
    uidn = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT token_enc FROM live_broker_tokens WHERE user_id = :u", {"u": uidn})
    if not row:
        return None
    return await db.decrypt(row["token_enc"])


async def is_connected(uid: str) -> bool:
    await _ensure()
    uidn = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT 1 AS x FROM live_broker_tokens WHERE user_id = :u", {"u": uidn})
    return bool(row)


async def hint(uid: str) -> str | None:
    await _ensure()
    uidn = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT hint FROM live_broker_tokens WHERE user_id = :u", {"u": uidn})
    return (row or {}).get("hint")


async def clear(uid: str) -> None:
    await _ensure()
    uidn = await users_data.ensure_user(uid)
    await db.execute("DELETE FROM live_broker_tokens WHERE user_id = :u", {"u": uidn})
    log.warning("broker_token_disconnected", uid=uid)
