"""Unified ops alerting (2026-07-13) — push the events that matter to the
operator's phone, so a real-money fire, a critical failure, or a bad-data event
isn't buried in a log nobody's watching.

Channel: ntfy.sh (zero-setup, private topic — set ITB_NTFY_TOPIC in ops/local.env
and subscribe to that topic in the free ntfy app). Always logs; the push is
best-effort and never raises into the caller. Complements the heartbeat (system
down) and the boot self-check (misconfig).
"""

from __future__ import annotations

import os

import httpx
import structlog

log = structlog.get_logger("ops_alert")

# ntfy priority: 1=min .. 5=urgent.
_PRIO = {"low": "2", "default": "3", "high": "4", "urgent": "5"}


async def alert(event: str, title: str, message: str,
                priority: str = "default", tags: str | None = None) -> None:
    """Log + best-effort phone push. `event` is a stable key for the logs."""
    # `event=` collides with structlog's positional message arg ("OPS_ALERT") →
    # "got multiple values for argument 'event'", which threw on EVERY alert and
    # silently killed phone/ops delivery. Use a non-reserved key.
    log.warning("OPS_ALERT", event_key=event, title=title, detail=message, priority=priority)
    topic = os.getenv("ITB_NTFY_TOPIC")
    if topic:
        try:
            headers = {"Title": title[:200], "Priority": _PRIO.get(priority, "3")}
            if tags:
                headers["Tags"] = tags
            async with httpx.AsyncClient(timeout=6) as c:
                await c.post(f"https://ntfy.sh/{topic}", content=message.encode("utf-8"),
                             headers=headers)
        except Exception as e:  # noqa: BLE001 — alerting must never break the caller
            log.info("ops_alert_push_failed", event_key=event, err=str(e)[:80])
    # Telegram (2026-11-17, operator's choice of phone channel). Same token/chat
    # pair as push.py and ops/supervisor.py. Independent of ntfy: either alone
    # reaches the phone.
    token = os.getenv("ITB_TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.getenv("ITB_TELEGRAM_CHAT_ID", "").strip()
    if token and chat:
        try:
            async with httpx.AsyncClient(timeout=6) as c:
                await c.post(f"https://api.telegram.org/bot{token}/sendMessage",
                             json={"chat_id": chat, "text": f"{title}\n{message}"[:4000]})
        except Exception as e:  # noqa: BLE001
            log.info("ops_alert_telegram_failed", event_key=event, err=str(e)[:80])


# macOS Notification Centre (2026-08-06, user request: "notification on my mac
# whenever a buy/sell is happening for real trade"). The system runs on the
# operator's own Mac, so a local banner is the fastest possible path — no phone,
# no network, nothing to subscribe to, and it still works when ntfy or the
# network is down (which it was at 08:54 today).
MAC_NOTIFY = os.getenv("ITB_MAC_NOTIFY", "1") == "1"


def _osa_quote(s: str) -> str:
    """Escape for embedding inside an AppleScript double-quoted string."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


def mac_notify(title: str, message: str, subtitle: str = "",
               sound: str = "Glass") -> None:
    """Best-effort macOS banner. Never raises, never blocks the trade path.

    Uses `display notification` via osascript — available on every Mac with no
    install. Launched detached (Popen, no wait): notification delivery must not
    add latency to an order that is being placed with real money.
    """
    if not MAC_NOTIFY:
        return
    try:
        import subprocess
        script = (f'display notification "{_osa_quote(message[:300])}" '
                  f'with title "{_osa_quote(title[:120])}"')
        if subtitle:
            script += f' subtitle "{_osa_quote(subtitle[:120])}"'
        if sound:
            script += f' sound name "{_osa_quote(sound)}"'
        subprocess.Popen(["osascript", "-e", script],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:  # noqa: BLE001 — a banner must never break an order
        log.info("mac_notify_failed", err=str(e)[:80])


def notify_real_trade(*, side: str, symbol: str, qty: int, price: float,
                      uid: str = "", reason: str = "", order_num: str = "") -> None:
    """Banner for a REAL-MONEY fill. Paper fills deliberately do not call this —
    the whole point is that this banner means money actually moved."""
    action = "BOUGHT" if str(side).upper() in ("BUY", "B") else "SOLD"
    try:
        value = f"\u20b9{qty * float(price):,.0f}"
    except Exception:  # noqa: BLE001
        value = ""
    title = f"LIVE {action}: {symbol}"
    subtitle = f"{qty} @ {price}  ({value})" if value else f"{qty} @ {price}"
    body = " · ".join(x for x in (uid, reason[:90], order_num) if x) or "real order filled"
    mac_notify(title, body, subtitle=subtitle, sound="Glass")
    log.warning("REAL_TRADE_NOTIFY", side=side, symbol=symbol, qty=qty,
                price=price, uid=uid, order_num=order_num)


def alert_bg(event: str, title: str, message: str,
             priority: str = "default", tags: str | None = None) -> None:
    """Fire-and-forget from sync or async code — schedules the push without
    blocking the trade path. Falls back to a plain log if no loop is running."""
    import asyncio
    try:
        asyncio.get_running_loop().create_task(
            alert(event, title, message, priority, tags))
    except RuntimeError:
        log.warning("OPS_ALERT", event_key=event, title=title, detail=message, priority=priority)
