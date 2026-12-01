"""
Push notifications. Phase-1 stub — logs the event payload and persists it
to `push_notification_events` so the dashboard reflects what would have
fired. Real Pushover/WhatsApp/Telegram fan-out lands when the user wires
their channel keys via `/api/push-config`.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data
from .user_context import current_uid

log = structlog.get_logger("push")


async def notify(payload: dict[str, Any]) -> dict[str, Any]:
    # structlog reserves ``event`` for its own message key, so rename the
    # payload's ``event`` field before spreading the rest as logger kwargs.
    log_extras = {("event_key" if k == "event" else k): v
                  for k, v in payload.items() if k != "message"}
    log.info("push_event", **log_extras)
    uid = current_uid()
    if uid:
        try:
            user_id = await users_data.ensure_user(uid)
            now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            await db.execute(
                """INSERT INTO push_notification_events
                     (user_id, event_key, provider, title, message,
                      priority, sent, results_json, created_at)
                   VALUES (:u, :ek, 'log', :t, :m, :p, 1, :r, :ts)""",
                {
                    "u": user_id,
                    "ek": payload.get("event") or "generic",
                    "t": payload.get("title"),
                    "m": payload.get("message"),
                    "p": int(payload.get("priority") or 0),
                    "r": json.dumps(payload),
                    "ts": now,
                },
            )
        except Exception as e:
            log.warning("push_persist_failed", err=str(e))

    # Telegram fan-out (2026-07-03) — the first REAL channel. Fires for
    # priority ≥ 1 events (locks, watchdog, day banked/stopped) when
    # ITB_TELEGRAM_BOT_TOKEN + ITB_TELEGRAM_CHAT_ID are set; silently a
    # no-op otherwise so dev environments without a bot keep working.
    # Best-effort with a short timeout — an alert must never block or
    # crash the risk path that emitted it.
    sent_telegram = False
    token = os.getenv("ITB_TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("ITB_TELEGRAM_CHAT_ID", "").strip()
    if token and chat_id and int(payload.get("priority") or 0) >= 1:
        try:
            import httpx
            text = f"{payload.get('title') or 'Alert'}\n{payload.get('message') or ''}".strip()
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.post(
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    json={"chat_id": chat_id, "text": text[:4000]})
            sent_telegram = resp.status_code == 200
            if not sent_telegram:
                log.warning("push_telegram_failed", status=resp.status_code,
                            body=resp.text[:200])
        except Exception as e:  # noqa: BLE001
            log.warning("push_telegram_failed", err=str(e))
    return {"ok": True, "logged": True, "telegram": sent_telegram}
