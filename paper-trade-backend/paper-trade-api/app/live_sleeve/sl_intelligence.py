"""Smarter stop-loss handling for OPEN live positions (2026-07-16).

Motivation — the day's real data: every SL_HIT fired at a local low and price
bounced 9-17% above the stop within the hour (none actually recovered past
entry, but all reverted). We were converting temporary dips into permanent
losses. This module adds three layers, in ascending order of risk, so the safe
part ships immediately and the risky part is PROVEN before it touches money:

  L1  dwell-confirm  — a base/trail stop fires only after price stays below it
                       for a short window (filters single-tick wicks). A DEEP
                       breach still fires instantly, so max risk stays bounded.
  L2  proximity alert — when a losing position nears its stop AND the underlying's
                       momentum still supports the trade, ping the user; a human
                       decides whether to hold or widen. Never acts on its own.
  L3  confidence hold — when a base stop would fire but the agent is still
                       confident (underlying momentum with us, not a confirmed
                       reversal against us): SHADOW-LOG the would-hold vs the
                       actual outcome by default; only widen a REAL stop when
                       explicitly enabled, once per position, capped at a hard
                       max-loss ceiling, never into a confirmed reversal.

Every path fails OPEN toward the normal exit: any error here ⇒ fire the stop as
before. A bug in "hold" logic must never leave real risk unmanaged.
"""
from __future__ import annotations

import json
import os
from typing import Any

import structlog

from app.database import client as db

log = structlog.get_logger("sl_intelligence")


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


# L1: a marginal breach must persist this long before the stop fires; a breach
# deeper than DEEP_PCT below the stop is a real move, not a wick — fire at once.
# Dwell-confirm OFF by default (user directive 2026-07-17): a stop must fire the
# instant it's hit, not after a 40s wick-filter window — that delayed a real INFY
# stop-out ~60s and it filled ₹0.29 lower. Set ITB_SL_CONFIRM_SECONDS>0 to re-enable.
_CONFIRM_S = _f("ITB_SL_CONFIRM_SECONDS", 0)
_DEEP_PCT = _f("ITB_SL_DEEP_BREACH_PCT", 0.06)
# L2: alert when price is within this fraction ABOVE the stop.
_ALERT_PROXIMITY = _f("ITB_SL_ALERT_PROXIMITY_PCT", 0.05)
_ALERT_THROTTLE_S = _f("ITB_SL_ALERT_THROTTLE_SECONDS", 900)
# L3: mode = "off" | "shadow" (default, measure only) | "real" (widen for real).
_HOLD_MODE = (os.getenv("ITB_SL_CONFIDENCE_HOLD", "shadow") or "shadow").strip().lower()
# Hard ceiling: a widened stop can never sit below entry*(1 - this).
_MAX_SL_PCT = _f("ITB_SL_MAX_PCT", 0.25)

_DDL = """
CREATE TABLE IF NOT EXISTS sl_hold_shadow (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT UNSIGNED NOT NULL,
  day DATE NOT NULL,
  pos_id BIGINT UNSIGNED NULL,
  display VARCHAR(96) NULL,
  side VARCHAR(8) NULL,
  entry_price DECIMAL(18,4) NULL,
  stop_price DECIMAL(18,4) NULL,
  ltp_at_trigger DECIMAL(18,4) NULL,
  confident TINYINT NULL,
  signals_json LONGTEXT NULL,
  decision VARCHAR(16) NULL,
  outcome_px DECIMAL(18,4) NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_user_day (user_id, day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
# Tracking columns on live_positions — added post-hoc (no ADD COLUMN IF NOT
# EXISTS in MySQL, so try each and ignore the duplicate-column error).
_COLS = (
    ("sl_breach_at", "DATETIME NULL"),        # L1: when price first fell below stop
    ("sl_alert_at", "DATETIME NULL"),         # L2: last alert (throttle)
    ("sl_widened", "TINYINT NOT NULL DEFAULT 0"),  # L3: widened once already?
)
_ready = False


async def _ensure() -> None:
    global _ready
    if _ready:
        return
    await db.execute(_DDL)
    for col, spec in _COLS:
        try:
            await db.execute(f"ALTER TABLE live_positions ADD COLUMN {col} {spec}")
        except Exception:  # noqa: BLE001 — already exists
            pass
    _ready = True


async def _age_s(pos_id: int, col: str) -> float | None:
    """Seconds since `col` (a DATETIME) on this row, computed with the DB's OWN
    clock (UTC_TIMESTAMP) at both ends — immune to any Python/DB timezone drift,
    which is the class of bug that silently broke the reversal harness and the
    day-loss cap today. None when the column is NULL."""
    try:
        r = await db.query_one(
            f"SELECT TIMESTAMPDIFF(SECOND, {col}, UTC_TIMESTAMP()) AS age "
            f"FROM live_positions WHERE id=:i AND {col} IS NOT NULL", {"i": pos_id})
        return None if not r or r.get("age") is None else float(r["age"])
    except Exception:  # noqa: BLE001
        return None


def _cand_from_pos(p: dict[str, Any]) -> dict[str, Any]:
    """Build a reversal_shadow candidate from a live position row.

    Side (CE/PE) and underlying come from ScripMaster via the token — NOT the
    `display` string, which the book stores as just the underlying ("IOC",
    "KOTAKBANK") with no CE/PE suffix. Guessing the side from display would flip
    a CE's confidence backwards (a CE wants the underlying UP, a PE DOWN), so the
    hold decision would be exactly wrong. ScripMaster is authoritative.
    """
    sym = (p.get("sym") or "").strip()
    side, tsym, und = "", "", ""
    try:
        from app.live_sleeve.execute import contract_meta
        m = contract_meta(sym) or {}
        side = (m.get("optType") or "").upper()
        tsym = m.get("tsym") or ""
        und = (m.get("sn") or "").upper()
    except Exception:  # noqa: BLE001
        pass
    if not und:
        from app.services.reversal_shadow import _underlying_of
        und = _underlying_of((p.get("display") or sym), None) or ""
    if not side:
        d = (tsym or p.get("display") or "").upper()
        side = "PE" if d.endswith("PE") else "CE" if d.endswith("CE") else ""
    return {"symbol": und, "side": side, "underlying": und,
            "optionSymbol": tsym or p.get("display") or sym}


async def _confidence(uid: str, p: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    """Is the agent still confident in THIS position's direction?

    Confident = the underlying's short-term momentum still supports the option's
    side (a CE wants the underlying green/up, a PE wants it red/down). If both the
    prior-bar and two-bar-momentum signals agree with the side, an option dip is
    likely noise/IV — hold-worthy. If momentum has turned against the side, the
    thesis is broken — let the stop fire. Never raises.
    """
    try:
        from app.services import reversal_shadow as rs
        sig = await rs.live_signal(_cand_from_pos(p), uid)
        prior = sig.get("prior_bar")
        mom = sig.get("two_bar_mom")
        # Confident only when momentum is affirmatively WITH us (both True). None
        # (no data) or either False ⇒ not confident ⇒ do not hold.
        confident = (prior is True and mom is True)
        return confident, sig
    except Exception as e:  # noqa: BLE001
        log.info("sl_confidence_failed", uid=uid, err=str(e)[:90])
        return False, {}


async def clear_breach(pos_id: int) -> None:
    """Price recovered above the stop → reset the L1 dwell timer."""
    try:
        await _ensure()
        await db.execute("UPDATE live_positions SET sl_breach_at=NULL WHERE id=:i AND sl_breach_at IS NOT NULL",
                         {"i": pos_id})
    except Exception:  # noqa: BLE001
        pass


async def maybe_alert(uid: str, p: dict[str, Any], *, ltp: float, stop: float,
                      alert_fn) -> None:
    """L2: nearing the stop while the setup still holds → notify (throttled).

    Only for LOSING base stops (ltp above but within ALERT_PROXIMITY of the
    stop). `alert_fn(title, message)` is the caller's phone/ops alert. Never
    raises, never trades.
    """
    if _ALERT_PROXIMITY <= 0 or stop <= 0 or ltp <= stop:
        return
    if ltp > stop * (1 + _ALERT_PROXIMITY):
        return
    try:
        await _ensure()
        _last_age = await _age_s(p["id"], "sl_alert_at")
        if _last_age is not None and _last_age < _ALERT_THROTTLE_S:
            return
        confident, sig = await _confidence(uid, p)
        if not confident:
            return  # only nudge when there's a real reason to consider holding
        await db.execute("UPDATE live_positions SET sl_alert_at=UTC_TIMESTAMP() WHERE id=:i",
                         {"i": p["id"]})
        disp = p.get("display")
        gap = (ltp - stop) / stop * 100
        msg = (f"{disp} is {gap:.1f}% above its stop ₹{stop:.2f} (now ₹{ltp:.2f}). "
               f"The underlying's momentum still supports the trade — hold, or "
               f"widen the stop if you're confident. Reply in the app.")
        alert_fn("Stop approaching — setup still confirmed", msg)
        log.warning("SL_PROXIMITY_ALERT", uid=uid, display=disp, ltp=ltp, stop=stop,
                    signals=sig)
    except Exception as e:  # noqa: BLE001
        log.info("sl_alert_failed", uid=uid, err=str(e)[:90])


async def _shadow_log(uid: str, p: dict[str, Any], *, ltp: float, stop: float,
                      confident: bool, sig: dict[str, Any], decision: str) -> None:
    try:
        from app.repositories import users as ud
        user_id = await ud.ensure_user(uid)
        await db.execute(
            """INSERT INTO sl_hold_shadow
                 (user_id, day, pos_id, display, side, entry_price, stop_price,
                  ltp_at_trigger, confident, signals_json, decision)
               VALUES (:u, CURDATE(), :pid, :d, :sd, :e, :st, :ltp, :c, :sj, :dec)""",
            {"u": user_id, "pid": p.get("id"), "d": p.get("display"),
             "sd": p.get("side"), "e": p.get("entry_price"), "st": stop, "ltp": ltp,
             "c": 1 if confident else 0, "sj": json.dumps(sig), "dec": decision})
    except Exception as e:  # noqa: BLE001
        log.info("sl_shadow_log_failed", uid=uid, err=str(e)[:90])


async def report(uid: str, day: str | None = None) -> dict[str, Any]:
    """Did holding when confident actually help? Compares each shadow-logged stop
    touch to the CURRENT price of that contract — proof, before we ever enable
    real holds. `would_hold` rows where price later rose = a stop we'd have saved;
    where it fell further = a stop we were right to take.
    """
    from app.repositories import users as ud
    from app.services import samco3, reversal_shadow as rs
    from app.live_sleeve import execute as ex
    user_id = await ud.ensure_user(uid)
    rows = await db.query(
        """SELECT display, side, entry_price, stop_price, ltp_at_trigger, confident,
                  decision, created_at
             FROM sl_hold_shadow WHERE user_id=:u AND day=COALESCE(:d, CURDATE())
            ORDER BY created_at DESC LIMIT 200""",
        {"u": user_id, "d": day})
    ex._load_scrip()
    out, saved, right = [], 0, 0
    for r in rows:
        und = rs._underlying_of((r["display"] or "").upper(), None) or ""
        now_px = None
        # (A `_candles_for` fetch used to sit here. It was inert: the attribute
        # lives on reversal_shadow, never on `ex`, so the hasattr guard was
        # always False — and the result was unused either way.)
        try:
            tok = ex.resolve_tradable_sym({"optionSymbol": r["display"],
                                           "symbol": und, "side": r["side"]})
            if tok:
                now_px = float((await samco3.get_quote(tok)).get("ltp") or 0) or None
        except Exception:  # noqa: BLE001
            now_px = None
        trig = float(r["ltp_at_trigger"] or 0)
        verdict = None
        if now_px and trig:
            up = now_px > trig
            if int(r["confident"] or 0) == 1:      # a would-hold
                verdict = "hold_helped" if up else "hold_hurt"
                if up:
                    saved += 1
            else:
                verdict = "fire_right" if not up else "fire_early"
                if not up:
                    right += 1
        out.append({"display": r["display"], "decision": r["decision"],
                    "confident": bool(r["confident"]), "trigger": trig,
                    "nowPx": now_px, "verdict": verdict, "at": str(r["created_at"])})
    holds = [o for o in out if o["confident"]]
    return {"day": day or "today", "samples": len(out),
            "would_hold": len(holds),
            "hold_helped": sum(1 for o in holds if o["verdict"] == "hold_helped"),
            "hold_hurt": sum(1 for o in holds if o["verdict"] == "hold_hurt"),
            "verdict": ("insufficient data" if len(holds) < 10 else
                        "holding helps" if saved > len(holds) / 2 else "holding hurts"),
            "rows": out[:50]}


async def decide_stop(uid: str, p: dict[str, Any], *, ltp: float, stop: float,
                      entry: float, reason: str) -> dict[str, Any]:
    """Called ONLY when a stop would fire (ltp <= stop). Returns:

        {"action": "fire", "new_stop": None}           → exit now (default/safe)
        {"action": "hold",  "new_stop": float|None}    → skip the exit this tick;
                                                          new_stop set ⇒ persist a
                                                          widened (real) stop.

    L1 (dwell) applies to base + trailing stops. L3 (confidence hold / widen)
    applies ONLY to the base SL of a LOSING position — a trailing stop protects
    locked profit and is never widened or held. Fails toward "fire".
    """
    try:
        await _ensure()
        deep = stop > 0 and ltp <= stop * (1 - _DEEP_PCT)

        # ── L1: dwell-confirm a marginal breach ──────────────────────────────
        if not deep and _CONFIRM_S > 0:
            age = await _age_s(p["id"], "sl_breach_at")
            if age is None:
                await db.execute("UPDATE live_positions SET sl_breach_at=UTC_TIMESTAMP() WHERE id=:i",
                                 {"i": p["id"]})
                return {"action": "hold", "new_stop": None,
                        "why": f"first breach of {stop:.2f} — confirming ({_CONFIRM_S:.0f}s)"}
            if age < _CONFIRM_S:
                return {"action": "hold", "new_stop": None,
                        "why": f"breach {age:.0f}s < {_CONFIRM_S:.0f}s — not yet sustained"}
            # sustained → falls through (real breakdown, not a wick)

        is_trail = reason == "TRAIL_SL"
        # Never hold or widen a profit-protecting trailing stop.
        if is_trail or _HOLD_MODE == "off":
            return {"action": "fire", "new_stop": None}

        # ── L3: confidence hold on a LOSING base stop ────────────────────────
        confident, sig = await _confidence(uid, p)
        widened = int(p.get("sl_widened") or 0) == 1

        if _HOLD_MODE == "shadow":
            # Measure only: what WOULD we have done? Then fire normally.
            await _shadow_log(uid, p, ltp=ltp, stop=stop, confident=confident,
                              sig=sig, decision="would_hold" if confident else "would_fire")
            return {"action": "fire", "new_stop": None}

        # _HOLD_MODE == "real": widen once, within hard rails, only if confident.
        if confident and not widened:
            floor = entry * (1 - _MAX_SL_PCT)          # hard max-loss ceiling
            # The new stop sits a deep-breach margin below the current price so a
            # genuine further leg down still exits. Widen ONLY if that level is at
            # or above the floor AND below the current stop — i.e. there is real
            # room to give without breaching the max-loss ceiling. If the trade is
            # already so close to the floor that a proper stop would breach it,
            # there is no safe room → fire (never micro-widen onto the ceiling).
            proposed = ltp * (1 - _DEEP_PCT)
            if proposed >= floor and proposed < stop - 1e-6:
                await db.execute(
                    "UPDATE live_positions SET stop_price=:s, sl_widened=1, sl_breach_at=NULL WHERE id=:i",
                    {"s": round(proposed, 2), "i": p["id"]})
                await _shadow_log(uid, p, ltp=ltp, stop=stop, confident=True,
                                  sig=sig, decision="widened")
                log.warning("SL_CONFIDENCE_WIDEN", uid=uid, display=p.get("display"),
                            from_stop=stop, to_stop=round(proposed, 2), ltp=ltp)
                return {"action": "hold", "new_stop": round(proposed, 2),
                        "why": f"confident hold — stop widened to {proposed:.2f} (floor {floor:.2f})"}
        await _shadow_log(uid, p, ltp=ltp, stop=stop, confident=confident,
                          sig=sig, decision="fired")
        return {"action": "fire", "new_stop": None}
    except Exception as e:  # noqa: BLE001 — NEVER leave a stop unmanaged on error
        log.warning("sl_decide_failed_firing", uid=uid, err=str(e)[:120])
        return {"action": "fire", "new_stop": None}
