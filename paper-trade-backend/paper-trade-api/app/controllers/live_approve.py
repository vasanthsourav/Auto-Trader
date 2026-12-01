"""/api/live-approve — token-authenticated approve/skip of a live trade from a
phone (tapped from the Telegram message). The token IS the authorization, so no
login/cookie is needed; tokens are single-use and expire."""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.live_sleeve import approvals, trader

router = APIRouter(tags=["live-approve"])


def _page(title: str, body: str, color: str) -> HTMLResponse:
    html = f"""<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
<body style="font-family:system-ui;background:#0b0f17;color:#e5e7eb;display:flex;
align-items:center;justify-content:center;height:100vh;margin:0">
<div style="text-align:center;padding:24px;max-width:420px">
<div style="font-size:44px">{title}</div>
<div style="font-size:16px;margin-top:12px;color:{color}">{body}</div>
<div style="font-size:12px;margin-top:20px;color:#6b7280">Green Book · live approval</div>
</div></body>"""
    return HTMLResponse(html)


@router.get("/api/live-approve")
async def live_approve(token: str, action: str = "approve") -> HTMLResponse:
    res = await approvals.resolve(token, "approve" if action == "approve" else "skip")
    if not res.get("ok"):
        return _page("⚠️", f"Could not action this trade: {res.get('reason')}.", "#f59e0b")
    if res["status"] == "skipped":
        return _page("✋ Skipped", "No order was placed.", "#9ca3af")

    # Approved → place the real order.
    placed = await trader.place_approved(res["uid"], res["candidate"], res.get("strategy"))
    if placed.get("ok"):
        return _page("✅ Placed", f"Live order sent (#{placed.get('ordNum') or '—'}).", "#10b981")
    return _page("⚠️ Approved, not placed",
                 f"{placed.get('reason') or 'order failed'} — nothing was risked.", "#f59e0b")
