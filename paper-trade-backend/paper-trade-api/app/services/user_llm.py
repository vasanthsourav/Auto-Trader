"""
Per-user LLM config — bring-your-own model. (2026-07-03, Phase 1)

Subscribers plug in their OWN LLM (OpenAI-compatible base URL + key +
model). Their key is AES-256-GCM encrypted at rest (same envelope as
samco_sessions), never logged, and their spend is tracked against their
own daily budget — the product's funded key is only the fallback for
users who haven't connected one.

llm.llm() resolves the active user's config via user_context; no call
site changes anywhere else in the codebase.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("user-llm")

IST = timezone(timedelta(hours=5, minutes=30))

# Managed AI add-on (2026-07-03, +₹99/month): subscribers who don't want
# to manage their own AI account run through the PRODUCT's managed key —
# metered per user against MANAGED_DAILY_BUDGET so one user can't burn
# the pool. Cost basis ~₹30–50/user/month on the default mini model.
MANAGED_BASE_URL = os.getenv("ITB_MANAGED_LLM_BASE_URL", "https://api.openai.com/v1")
MANAGED_MODEL = os.getenv("ITB_MANAGED_LLM_MODEL", "gpt-4o-mini")
MANAGED_KEY = os.getenv("ITB_MANAGED_LLM_KEY", "")
MANAGED_DAILY_BUDGET_INR = float(os.getenv("ITB_MANAGED_LLM_DAILY_BUDGET_INR", "60"))
_MANAGED_SENTINEL = "managed"

_DDL = """
CREATE TABLE IF NOT EXISTS user_llm_configs (
  user_id BIGINT UNSIGNED NOT NULL,
  base_url VARCHAR(255) NOT NULL,
  model VARCHAR(128) NOT NULL,
  api_key_encrypted TEXT NOT NULL,
  daily_budget_inr DECIMAL(10,2) NOT NULL DEFAULT 50,
  spent_today DECIMAL(10,4) NOT NULL DEFAULT 0,
  spent_date DATE NULL,
  updated_at DATETIME NOT NULL,
  PRIMARY KEY (user_id))"""


async def _ensure() -> None:
    await db.execute(_DDL, {})


async def get_config(uid: str) -> dict[str, Any] | None:
    """Decrypted config for the LLM caller, or None (→ product fallback)."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT * FROM user_llm_configs WHERE user_id = :u", {"u": user_id})
    if not row:
        return None
    key = await db.decrypt(row["api_key_encrypted"])
    if not key:
        return None
    return {"base_url": row["base_url"].rstrip("/"), "model": row["model"],
            "api_key": key, "daily_budget_inr": float(row["daily_budget_inr"]),
            "user_id": user_id}


async def get_effective(uid: str) -> dict[str, Any] | None:
    """Resolution order for llm(): the user's OWN key wins; else, if they
    hold the managed_ai add-on and the product's managed key is set, they
    ride the managed pool with per-user metering; else None (product
    fallback / require-key policy applies)."""
    own = await get_config(uid)
    if own and own.get("api_key") != _MANAGED_SENTINEL:
        return own
    from app.services import entitlements
    if MANAGED_KEY and await entitlements.has_addon(uid, "managed_ai"):
        user_id = await users_data.ensure_user(uid)
        # Ensure a metering row exists (check_and_bump_budget writes to it).
        row = await db.query_one(
            "SELECT 1 x FROM user_llm_configs WHERE user_id=:u", {"u": user_id})
        if not row:
            await set_config(uid, base_url=MANAGED_BASE_URL, model=MANAGED_MODEL,
                             api_key=_MANAGED_SENTINEL,
                             daily_budget_inr=MANAGED_DAILY_BUDGET_INR)
        return {"base_url": MANAGED_BASE_URL, "model": MANAGED_MODEL,
                "api_key": MANAGED_KEY,
                "daily_budget_inr": MANAGED_DAILY_BUDGET_INR,
                "user_id": user_id, "managed": True}
    return None


async def get_public(uid: str) -> dict[str, Any] | None:
    """Config for the settings UI — key masked, never returned."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT base_url, model, daily_budget_inr, spent_today, spent_date, "
        "api_key_encrypted, updated_at "
        "FROM user_llm_configs WHERE user_id = :u", {"u": user_id})
    if not row:
        return None
    key = await db.decrypt(row["api_key_encrypted"])
    managed = key == _MANAGED_SENTINEL
    today = datetime.now(IST).date()
    spent = float(row["spent_today"]) if row.get("spent_date") == today else 0.0
    return {"baseUrl": row["base_url"], "model": row["model"],
            "dailyBudgetInr": float(row["daily_budget_inr"]),
            "spentTodayInr": round(spent, 2),
            "connected": not managed, "managed": managed}


async def set_config(uid: str, *, base_url: str, model: str, api_key: str,
                     daily_budget_inr: float = 50) -> dict[str, Any]:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    enc = await db.encrypt(api_key.strip())
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """INSERT INTO user_llm_configs
             (user_id, base_url, model, api_key_encrypted, daily_budget_inr, updated_at)
           VALUES (:u, :b, :m, :k, :bd, :t)
           ON DUPLICATE KEY UPDATE base_url=:b, model=:m, api_key_encrypted=:k,
             daily_budget_inr=:bd, updated_at=:t""",
        {"u": user_id, "b": base_url.strip().rstrip("/"), "m": model.strip(),
         "k": enc, "bd": float(daily_budget_inr), "t": now})
    log.info("user_llm_config_saved", uid=uid, model=model)  # key never logged
    return {"ok": True}


async def remove(uid: str) -> dict[str, Any]:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    await db.execute("DELETE FROM user_llm_configs WHERE user_id = :u", {"u": user_id})
    return {"ok": True}


async def check_and_bump_budget(user_id: int, est_inr: float,
                                budget: float) -> bool:
    """Per-user daily budget: True if this spend fits, and records it.
    Day rolls on IST date — no reset cron."""
    today = datetime.now(IST).date().isoformat()
    row = await db.query_one(
        "SELECT spent_today, spent_date FROM user_llm_configs WHERE user_id=:u",
        {"u": user_id})
    if not row:
        return True
    spent = (float(row["spent_today"])
             if str(row.get("spent_date")) == today else 0.0)
    if spent + est_inr > budget:
        return False
    await db.execute(
        "UPDATE user_llm_configs SET spent_today = :s, spent_date = :d WHERE user_id = :u",
        {"s": round(spent + est_inr, 4), "d": today, "u": user_id})
    return True
