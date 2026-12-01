"""Trade post-mortem — "explain the loss" (2026-07-06, idea #3).

For any CLOSED trade, an outcome-aware coaching breakdown: the SETUP, what
actually HAPPENED, and the LESSON. Rule-based always (works for everyone,
per-user); a warm AI narrative for Managed-AI subscribers. This is the
"coach" made tangible — practice/education framing, NEVER real-money advice.
"""
from __future__ import annotations

from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data
from app.services import entitlements, llm

log = structlog.get_logger("postmortem")

_REASON_TEXT = {
    "SL_HIT": "hit your stop-loss",
    "BREAKEVEN_HIT": "exited flat on the breakeven stop after running in profit",
    "TARGET_HIT": "reached your target",
    "TRAIL_HIT": "exited on the trailing stop",
    "KILL_ALL": "was force-closed by a day guard",
    "MANUAL_EXIT": "you closed it manually",
    "EOD": "was squared off at day end",
    "DAY_LOCK": "was closed by your day profit/loss lock",
}

_UPSELL = ("See the full AI coaching breakdown on every trade — add Managed AI "
           "for ₹99/month.")


def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _rule_lesson(win: bool, reason: str, thesis: str, favour_note: str) -> str:
    if reason == "TARGET_HIT":
        base = "Textbook — you let a working trade reach its target. Keep taking setups that look like this one."
    elif reason == "SL_HIT":
        base = ("The stop did its job — the trade moved against you and capped the loss. "
                "Ask whether the entry fought the trend, or the stop was too tight for this symbol's range.")
    elif reason == "BREAKEVEN_HIT":
        base = ("The trade ran up, then gave the move back — the breakeven stop banked it "
                "flat instead of letting it round-trip into a full stop-out. Protection "
                "working as designed; the open question is whether the target was reachable "
                "or the move was always going to fade.")
    elif reason == "TRAIL_HIT":
        base = ("The trailing stop " + ("locked in profit after the move — good discipline."
                if win else "gave back open profit; on fast movers a tighter trail keeps more."))
    elif reason in ("KILL_ALL", "DAY_LOCK"):
        base = "A day guard closed this — your risk limits kicked in. That's the system protecting your capital, working as intended."
    elif reason == "MANUAL_EXIT":
        base = "You closed this yourself — was that your plan, or emotion? Journalling the reason is how the discipline compounds."
    else:
        base = ("A winner worth repeating." if win
                else "A loss to learn from — check the setup against your edge map before repeating it.")
    if favour_note:
        base = favour_note + " " + base
    return base


_SPREAD_TYPE = {"bull_put": "Bull Put credit spread", "bear_call": "Bear Call credit spread",
                "iron_condor": "Iron Condor"}


async def _spread_postmortem(uid: str, user_id: int, key: str) -> dict[str, Any] | None:
    """Post-mortem for a closed defined-risk SPREAD (spread_positions book)."""
    srow = await db.query_one(
        "SELECT * FROM spread_positions WHERE user_id = :u AND (spread_key = :k OR id = :idv) LIMIT 1",
        {"u": user_id, "k": key, "idv": int(key) if key.isdigit() else -1})
    if not srow:
        return None
    pnl = _num(srow.get("pnl"))
    win = pnl > 0
    typ = _SPREAD_TYPE.get(srow.get("type"), str(srow.get("type") or "spread"))
    underlying = srow.get("underlying") or ""
    reason = (srow.get("exit_reason") or "").upper()
    reason_txt = _REASON_TEXT.get(reason, (reason.lower().replace("_", " ") or "closed"))

    setup = (f"{typ} on {underlying} — ₹{_num(srow.get('credit')):.0f} credit, defined risk "
             f"(max profit ₹{_num(srow.get('max_profit')):.0f} / max loss ₹{_num(srow.get('max_loss')):.0f})")
    outcome = f"Exited — {reason_txt}. {'Won' if win else 'Lost'} ₹{abs(pnl):.0f}."
    lesson = ("A defined-risk spread that worked — you banked the credit. Repeatable." if win else
              "It went against you, but your loss was capped by design — that's the whole point of a "
              "defined-risk spread. Review the underlying view, not the structure.")

    ai = await entitlements.has_addon(uid, "managed_ai")
    if ai:
        try:
            prompt = (
                "You are a warm options COACH reviewing a closed PAPER credit spread with a student "
                "(no real money). In STRICT JSON {\"lesson\":\"<=45 words\"}, name what the spread "
                "expressed and the one takeaway. Kind, specific, practice not advice.\n\n"
                f"SETUP: {setup}\nOUTCOME: {outcome}\n\nJSON:")
            out = await llm.llm_json(prompt, timeout_s=12)
            if isinstance(out, dict) and out.get("lesson"):
                lesson = str(out["lesson"])[:600]
        except Exception as e:  # noqa: BLE001
            log.info("spread_postmortem_llm_fallback", err=str(e)[:80])

    return {"ai": ai, "win": win, "setup": setup, "outcome": outcome,
            "lesson": lesson, "upsell": None if ai else _UPSELL}


async def _live_postmortem(uid: str, user_id: int, key: str) -> dict[str, Any] | None:
    """Post-mortem for a closed REAL-MONEY position (live_positions book) — parity
    with paper so every live loss gets the same 'why it happened' explanation."""
    row = await db.query_one(
        "SELECT * FROM live_positions WHERE user_id = :u AND status = 'CLOSED' "
        "AND (ord_num = :k OR display = :k OR id = :idv) ORDER BY closed_at DESC LIMIT 1",
        {"u": user_id, "k": key, "idv": int(key) if key.isdigit() else -1})
    if not row:
        return None
    pnl = _num(row.get("pnl"))
    win = pnl > 0
    side = (row.get("side") or "").upper()
    symbol = row.get("display") or row.get("sym") or ""
    entry = _num(row.get("entry_price"))
    exit_ = _num(row.get("exit_price"))
    reason = (row.get("exit_reason") or "").upper()
    reason_txt = _REASON_TEXT.get(reason, (reason.lower().replace("_", " ") or "closed"))
    thesis = row.get("why") or ""
    setup = f"{side} {symbol} at {entry:g}" + (f" — {thesis}" if thesis else "")
    outcome = (f"Exited at {exit_:g} — {reason_txt}. "
               f"{'Won' if win else 'Lost'} ₹{abs(pnl):.0f} — REAL money.")
    lesson = _rule_lesson(win, reason, thesis, "")

    ai = await entitlements.has_addon(uid, "managed_ai")
    if ai:
        try:
            prompt = (
                "You are a disciplined trading COACH reviewing a closed REAL-MONEY trade. "
                "In STRICT JSON {\"lesson\":\"<=45 words\"}, name the setup and the single "
                "takeaway to protect capital. Kind, specific, not generic advice.\n\n"
                f"SETUP: {setup}\nOUTCOME: {outcome}\n\nJSON:")
            out = await llm.llm_json(prompt, timeout_s=12)
            if isinstance(out, dict) and out.get("lesson"):
                lesson = str(out["lesson"])[:600]
        except Exception as e:  # noqa: BLE001
            log.info("live_postmortem_llm_fallback", err=str(e)[:80])

    return {"ai": ai, "win": win, "live": True, "setup": setup,
            "outcome": outcome, "lesson": lesson, "upsell": None if ai else _UPSELL}


async def postmortem(uid: str, trade_id: str | int) -> dict[str, Any] | None:
    """Structured setup/outcome/lesson for one closed trade — or None.

    The Closed-positions rows carry ``trade_key`` (a string) as their id, so
    look up by trade_key first; fall back to the numeric primary key."""
    user_id = await users_data.ensure_user(uid)
    key = str(trade_id)
    rows = await db.query(
        "SELECT * FROM paper_trades WHERE trade_key = :k AND user_id = :u "
        "ORDER BY exit_time DESC LIMIT 1",
        {"k": key, "u": user_id})
    if not rows and key.isdigit():
        rows = await db.query(
            "SELECT * FROM paper_trades WHERE id = :id AND user_id = :u",
            {"id": int(key), "u": user_id})
    if not rows:
        # not a single-leg paper trade — try the live real-money book, then a
        # closed defined-risk SPREAD (both separate books).
        live_pm = await _live_postmortem(uid, user_id, key)
        if live_pm:
            return live_pm
        return await _spread_postmortem(uid, user_id, key)
    t = rows[0]

    pnl = _num(t.get("pnl"))
    win = pnl > 0
    side = (t.get("side") or "").upper()
    symbol = t.get("symbol") or ""
    entry = _num(t.get("entry_price"))
    exit_ = _num(t.get("exit_price"))
    reason = (t.get("exit_reason") or "").upper()
    reason_txt = _REASON_TEXT.get(reason, (reason.lower().replace("_", " ") or "closed"))
    thesis = t.get("thesis") or ""
    peak = _num(t.get("peak_ltp")) if t.get("peak_ltp") is not None else 0.0

    setup = f"{side} {symbol} at {entry:g}" + (f" — {thesis}" if thesis else "")
    outcome = (f"Exited at {exit_:g} — {reason_txt}. "
               f"{'Won' if win else 'Lost'} ₹{abs(pnl):.0f}.")

    # "went in your favour first" insight from the peak LTP seen during the trade
    favour_note = ""
    if peak > 0 and entry > 0:
        if side == "BUY" and peak > entry and not win:
            favour_note = f"It ran up to {peak:g} in your favour before reversing into the stop."
        elif side == "SELL" and 0 < peak < entry and not win:
            favour_note = f"It dipped to {peak:g} in your favour before reversing into the stop."

    lesson = _rule_lesson(win, reason, thesis, favour_note)

    ai = await entitlements.has_addon(uid, "managed_ai")
    if ai:
        try:
            prompt = (
                "You are a warm, sharp trading COACH reviewing ONE closed PAPER trade with a "
                "student (no real money). Using ONLY the facts below, return STRICT JSON "
                "{\"lesson\":\"<=55 words\"}: name what the setup was, what happened, and the ONE "
                "thing to practise next. Be specific and kind. Practice/education — NEVER advise "
                "buying or selling with real money.\n\n"
                f"SETUP: {setup}\nOUTCOME: {outcome}\n"
                f"{('NOTE: ' + favour_note) if favour_note else ''}\n\nJSON:")
            out = await llm.llm_json(prompt, timeout_s=12)
            if isinstance(out, dict) and out.get("lesson"):
                lesson = str(out["lesson"])[:600]
        except Exception as e:  # noqa: BLE001 — never break; fall back to the rule lesson
            log.info("postmortem_llm_fallback", err=str(e)[:80])

    return {
        "ai": ai,
        "win": win,
        "setup": setup,
        "outcome": outcome,
        "lesson": lesson,
        "upsell": None if ai else _UPSELL,
    }
