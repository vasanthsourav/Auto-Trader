"""
Users / profile data access. Python port of `src/core/users.js`.

In Node we used file-based storage at bulletins/users/<UID>/*.json with
MySQL mirroring. The Python rewrite goes MySQL-native — no file fallback
(beta deploys to a fresh DB per the user's directive 2026-05-07).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from app.database import client as db


# ── User row ─────────────────────────────────────────────────────────────

async def list_users() -> list[str]:
    rows = await db.query(
        "SELECT samco_uid FROM users WHERE status='active' ORDER BY samco_uid"
    )
    return [r["samco_uid"] for r in rows]


async def ensure_user(uid: str) -> int:
    """Get or create the users row. Returns numeric user_id."""
    existing = await db.query_one(
        "SELECT id FROM users WHERE samco_uid = :u", {"u": uid}
    )
    if existing:
        return int(existing["id"])
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """INSERT INTO users (samco_uid, status, onboarded, created_at, updated_at)
           VALUES (:u, 'active', 1, :t, :t)""",
        {"u": uid, "t": now},
    )
    row = await db.query_one("SELECT id FROM users WHERE samco_uid = :u", {"u": uid})
    user_id = int(row["id"])
    await ensure_default_strategies(user_id)
    return user_id


# Every user gets these two on signup (RULE, 2026-08-03). The auto-trader
# iterates a user's ACTIVE strategies — with none, nothing can ever fire, in
# paper or live. AB10002 signed up 2026-08-03 14:30, was fully configured
# (session present, funds, live enabled, preflight "clear") and still could not
# trade, because no strategy row was ever created for them. Silent and total.
#
# Mirrors the working accounts: FNO agentic (fixed ₹50k) + MCX agentic
# (10% of corpus). Segment kill switches and per-segment caps still apply on top,
# so this grants candidacy, not spending.
DEFAULT_STRATEGIES = (
    {"name": "Agentic Bounce + News", "type": "agentic", "segment": "FNO",
     "allocation_mode": "fixed_rupee", "allocation_value": 50000.0,
     "description": "News + bounce signals across index and stock options."},
    {"name": "Commodity Momentum", "type": "agentic", "segment": "MCX",
     "allocation_mode": "percent_corpus", "allocation_value": 10.0,
     "description": "MCX commodity momentum (futures + options)."},
)


async def ensure_default_strategies(user_id: int) -> int:
    """Create any missing default strategy for `user_id`. Returns how many were
    created. IDEMPOTENT — matches on name, so it is safe to call on every login
    and safe to re-run as a backfill. Never raises: a provisioning failure must
    not block sign-in."""
    created = 0
    try:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        for spec in DEFAULT_STRATEGIES:
            exists = await db.query_one(
                "SELECT id FROM strategies WHERE user_id = :u AND name = :n",
                {"u": user_id, "n": spec["name"]})
            if exists:
                continue
            await db.execute(
                """INSERT INTO strategies
                     (user_id, name, description, type, segment, status,
                      allocation_mode, allocation_value, created_at, updated_at)
                   VALUES (:u, :n, :d, :t, :s, 'active', :am, :av, :ts, :ts)""",
                {"u": user_id, "n": spec["name"], "d": spec["description"],
                 "t": spec["type"], "s": spec["segment"],
                 "am": spec["allocation_mode"], "av": spec["allocation_value"],
                 "ts": now})
            created += 1
    except Exception:  # noqa: BLE001 — never block sign-in on provisioning
        pass
    return created


async def is_onboarded(uid: str) -> bool:
    row = await db.query_one(
        """SELECT u.id FROM users u
           JOIN user_profiles p ON p.user_id = u.id
           WHERE u.samco_uid = :u""",
        {"u": uid},
    )
    return row is not None


# ── Profile ──────────────────────────────────────────────────────────────

# Segments the conviction window applies to. Kept explicit rather than derived
# so a new segment cannot silently inherit someone else's thresholds.
_CONV_SEGMENTS = ("index", "stock", "mcx")
_CONV_DEFAULT_MIN = 55.0
_CONV_DEFAULT_MAX = 65.0


def _conviction_window(raw: dict) -> dict:
    """Per-segment {min,max} conviction bounds, defaulted and sanity-checked.

    Accepts either the nested shape the UI saves, or flat convictionMinPct /
    convictionMaxPct keys applied to every segment (the simpler thing a user is
    likely to set by hand). A max at or below the min is treated as "no ceiling"
    rather than silently blocking every trade — a mis-typed setting must not
    take the book offline.
    """
    src = raw.get("convictionWindow") if isinstance(raw.get("convictionWindow"), dict) else {}
    flat_min = raw.get("convictionMinPct")
    flat_max = raw.get("convictionMaxPct")
    out: dict = {}
    for seg in _CONV_SEGMENTS:
        cfg = src.get(seg) if isinstance(src.get(seg), dict) else {}
        try:
            lo = float(cfg.get("min", flat_min if flat_min is not None else _CONV_DEFAULT_MIN))
        except (TypeError, ValueError):
            lo = _CONV_DEFAULT_MIN
        try:
            hi = float(cfg.get("max", flat_max if flat_max is not None else _CONV_DEFAULT_MAX))
        except (TypeError, ValueError):
            hi = _CONV_DEFAULT_MAX
        lo = max(0.0, min(100.0, lo))
        hi = max(0.0, min(100.0, hi))
        if hi <= lo:
            hi = 100.0          # unusable ceiling → treat as no ceiling
        out[seg] = {"min": round(lo, 2), "max": round(hi, 2)}
    return out


def _with_defaults(prof: dict) -> dict:
    """Fill settings that have DEFAULTS onto a profile read back from raw_json.

    get_profile returns the stored payload verbatim, so any setting introduced
    after a user last saved is simply absent for them — and a gate reading it
    would silently fall back to "no limit". That is the wrong failure direction
    for a risk control: a conviction ceiling nobody has explicitly saved must
    still apply. Normalising on READ means new controls take effect for every
    account immediately, and an explicit saved value always wins.
    """
    if not isinstance(prof, dict):
        return prof
    prof["convictionWindow"] = _conviction_window(prof)
    prof.setdefault("indexEntryStart", "12:00")
    prof.setdefault("indexEntryEnd", "12:30")
    return prof


async def get_profile(uid: str) -> dict[str, Any] | None:
    """Return the full profile dict (matching the shape `src/core/users.js
    getProfile()` returns to the Node API consumers)."""
    row = await db.query_one(
        """SELECT p.*, u.samco_uid
           FROM user_profiles p JOIN users u ON u.id = p.user_id
           WHERE u.samco_uid = :u""",
        {"u": uid},
    )
    if not row:
        return None
    # Prefer raw_json if present (preserves any extra fields).
    if row.get("raw_json"):
        try:
            return _with_defaults(json.loads(row["raw_json"]))
        except Exception:
            pass
    return {
        "uid": row["samco_uid"],
        "startCorpus": float(row["start_corpus"]),
        "targetCorpus": float(row["target_corpus"]),
        "months": float(row["months"]),
        "maxTradesPerDay": int(row["max_trades_per_day"]),
        "successThreshold": int(row["success_threshold"]),
        "indexThreshold": (
            int(row["index_threshold"])
            if row.get("index_threshold") is not None
            else None
        ),
        # No dedicated column — mcxThreshold lives in raw_json (preferred on
        # read). This typed fallback only fires for legacy rows without
        # raw_json, where it's simply unset (engine uses its MCX default).
        "mcxThreshold": None,
        "slPct": float(row["sl_pct"]),
        "targetPct": float(row["target_pct"]),
        "trailActivatePct": float(row["trail_activate_pct"]),
        "trailBufferPct": float(row["trail_buffer_pct"]),
        "trailFloorPct": float(row["trail_floor_pct"]),
        "trailTargetBufferPct": (
            float(row["trail_target_buffer_pct"])
            if row.get("trail_target_buffer_pct") is not None
            else None
        ),
        "tradingDays": int(row["trading_days"]),
        "totalReturnPct": float(row["total_return_pct"]),
        "dailyTargetPct": float(row["daily_target_pct"]),
        "dailyTargetInr": float(row["daily_target_inr"]),
        "startedAt": (
            row["started_at"].isoformat()
            if hasattr(row.get("started_at"), "isoformat")
            else row.get("started_at")
        ),
        "deadlineDate": (
            row["deadline_date"].isoformat()
            if hasattr(row.get("deadline_date"), "isoformat")
            else row.get("deadline_date")
        ),
    }


async def save_profile(uid: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Onboarding / goal-update endpoint. Computes derived fields, persists,
    returns the full profile. Mirrors `src/core/users.js saveProfile()`."""
    user_id = await ensure_user(uid)

    start = float(raw.get("startCorpus") or 100000)
    target = float(raw.get("targetCorpus") or 1000000)
    months = float(raw.get("months") or 3)
    max_trades = int(raw.get("maxTradesPerDay") or 3)
    success_threshold = int(raw.get("successThreshold") or 75)
    # Index threshold is optional. NULL means "use successThreshold for
    # indices too"; otherwise it's a separate bar applied only to
    # NIFTY / BANKNIFTY / FINNIFTY / SENSEX option signals so the user
    # can fire indices at a lower conviction without weakening stock
    # filtering. User directive 2026-05-21.
    raw_index_threshold = raw.get("indexThreshold")
    index_threshold = (
        int(raw_index_threshold)
        if raw_index_threshold is not None and str(raw_index_threshold).strip() != ""
        else None
    )
    # MCX threshold is optional, same contract as indexThreshold (user
    # directive 2026-07-20 — a conviction bar per segment). NULL/blank →
    # auto_trader falls back to DEFAULT_MCX_THRESHOLD. Commodity momentum
    # scores on its own (lower) scale, so this is normally set below the
    # stock/index bars. Persisted via raw_json — no dedicated column.
    raw_mcx_threshold = raw.get("mcxThreshold")
    mcx_threshold = (
        int(raw_mcx_threshold)
        if raw_mcx_threshold is not None and str(raw_mcx_threshold).strip() != ""
        else None
    )

    # Derived fields (match the Node version's math).
    trading_days = max(1, round(months * 21))
    total_return_pct = ((target / start) - 1) * 100 if start > 0 else 0
    if start > 0 and target > start and trading_days > 0:
        daily_target_pct = (((target / start) ** (1 / trading_days)) - 1) * 100
    else:
        daily_target_pct = 0
    daily_target_inr = start * daily_target_pct / 100

    started_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    deadline_dt = datetime.now(timezone.utc).date()
    # Approx: months * 30.5 days from today.
    deadline_dt = deadline_dt.replace(day=1)  # safe baseline; precise calc below
    from datetime import timedelta
    deadline_dt = (datetime.now(timezone.utc) + timedelta(days=int(months * 30.4))).date()

    profile = {
        "uid": uid,
        "startCorpus": start,
        "targetCorpus": target,
        "months": months,
        "maxTradesPerDay": max_trades,
        "successThreshold": success_threshold,
        "indexThreshold": index_threshold,
        "mcxThreshold": mcx_threshold,
        "slPct": float(raw.get("slPct") or 30),
        "targetPct": float(raw.get("targetPct") or 50),
        "trailActivatePct": float(raw.get("trailActivatePct") or 20),
        "trailBufferPct": float(raw.get("trailBufferPct") or 10),
        "trailFloorPct": float(raw.get("trailFloorPct") or 15),
        "trailTargetBufferPct": (
            float(raw["trailTargetBufferPct"])
            if raw.get("trailTargetBufferPct") is not None
            else None
        ),
        # Daily book locks (2026-07-03, user directive) — per-user Goal
        # settings. Persisted via raw_json (no dedicated columns needed);
        # day_profit_lock/day_loss_lock read these before the analyst-
        # tunable defaults (₹25k bank / ₹15k max loss). None/blank → default.
        "dayProfitTargetInr": (
            float(raw["dayProfitTargetInr"])
            if raw.get("dayProfitTargetInr") not in (None, "", 0) else None
        ),
        "dayMaxLossInr": (
            float(raw["dayMaxLossInr"])
            if raw.get("dayMaxLossInr") not in (None, "", 0) else None
        ),
        # Trading segments (2026-07-03, user directive): each user picks
        # what the auto-trader may touch. Missing key = enabled (existing
        # profiles keep trading everything). auto_trader + spread_engine
        # enforce these every tick.
        "enableMcx": bool(raw.get("enableMcx", True)),
        "enableIndexOptions": bool(raw.get("enableIndexOptions", True)),
        "enableStockOptions": bool(raw.get("enableStockOptions", True)),
        # ── Conviction WINDOW, per segment (2026-08-07, user directive) ──────
        # A floor alone is the wrong control. Measured across 181 trades with
        # conviction recorded, raising the floor made results WORSE at every
        # step (>=55% -> -71,959; >=65% -> -102,841; >=75% -> -159,677) because
        # the losses are concentrated at the TOP of the range, not the bottom:
        # the 85+ band lost 145,755 across 60 trades while carrying triple the
        # average position size. Bounding the window on BOTH sides turned the
        # same trades positive (55-65 -> +31,065; 55-75 -> +87,718).
        #
        # Exposed per segment and user-editable rather than hardcoded, because
        # the right ceiling is an empirical question that will move as the book
        # changes — and the last thing this system needs is another threshold
        # only a code change can adjust.
        "convictionWindow": _conviction_window(raw),
        # ── Index entry WINDOW (2026-08-07, user directive) ──────────────────
        # Index options trade ONLY inside this window. From the same dataset,
        # NFO's 09:30 slot was its single largest loss pool (202 trades,
        # -202,447) and the first hour accounted for -341,600 — over half of
        # NFO's total losses — while 12:00-12:30 was the one clearly positive
        # window (+100,074). Stock options are deliberately NOT bound by this;
        # they keep their own 09:30 start.
        "indexEntryStart": str(raw.get("indexEntryStart") or "12:00")[:5],
        "indexEntryEnd": str(raw.get("indexEntryEnd") or "12:30")[:5],
        "tradingDays": trading_days,
        "totalReturnPct": total_return_pct,
        "dailyTargetPct": daily_target_pct,
        "dailyTargetInr": daily_target_inr,
        "startedAt": started_iso,
        "deadlineDate": deadline_dt.isoformat(),
    }

    await db.execute(
        """INSERT INTO user_profiles
            (user_id, start_corpus, target_corpus, months, max_trades_per_day,
             success_threshold, index_threshold, sl_pct, target_pct,
             trail_activate_pct, trail_buffer_pct, trail_floor_pct,
             trail_target_buffer_pct, trading_days, total_return_pct,
             daily_target_pct, daily_target_inr,
             started_at, deadline_date, raw_json, created_at, updated_at)
           VALUES (:uid, :sc, :tc, :mo, :mt, :st, :it, :sl, :tp, :tap, :tbp, :tfp,
                   :ttbp, :td, :tr, :dtp, :dti, :sa, :dd, :raw, :t, :t)
           ON DUPLICATE KEY UPDATE
             start_corpus=VALUES(start_corpus), target_corpus=VALUES(target_corpus),
             months=VALUES(months), max_trades_per_day=VALUES(max_trades_per_day),
             success_threshold=VALUES(success_threshold),
             index_threshold=VALUES(index_threshold), sl_pct=VALUES(sl_pct),
             target_pct=VALUES(target_pct), trail_activate_pct=VALUES(trail_activate_pct),
             trail_buffer_pct=VALUES(trail_buffer_pct), trail_floor_pct=VALUES(trail_floor_pct),
             trail_target_buffer_pct=VALUES(trail_target_buffer_pct),
             trading_days=VALUES(trading_days), total_return_pct=VALUES(total_return_pct),
             daily_target_pct=VALUES(daily_target_pct), daily_target_inr=VALUES(daily_target_inr),
             started_at=VALUES(started_at), deadline_date=VALUES(deadline_date),
             raw_json=VALUES(raw_json), updated_at=VALUES(updated_at)""",
        {
            "uid": user_id, "sc": start, "tc": target, "mo": months, "mt": max_trades,
            "st": success_threshold, "it": index_threshold,
            "sl": profile["slPct"], "tp": profile["targetPct"],
            "tap": profile["trailActivatePct"], "tbp": profile["trailBufferPct"],
            "tfp": profile["trailFloorPct"], "ttbp": profile["trailTargetBufferPct"],
            "td": trading_days, "tr": total_return_pct,
            "dtp": daily_target_pct, "dti": daily_target_inr,
            "sa": started_iso, "dd": deadline_dt.isoformat(),
            "raw": json.dumps(profile), "t": started_iso,
        },
    )

    # Seed an empty corpus row + milestones if not already there.
    await _ensure_corpus_seeded(user_id, start, target)

    # Propagate the new SL / target envelope to every OPEN monitor so a
    # goal-change in the modal applies to existing positions immediately
    # (user directive 2026-05-21: "the already taken entry is not updated").
    # For BUY (long premium) SL is below entry, target is above.
    # For SELL (short premium) it flips. trail_sl is only reset while the
    # trail hasn't armed yet — once trail_active=1 we keep the running stop.
    await _propagate_envelope_to_open_monitors(
        user_id,
        float(profile["slPct"]) / 100.0,
        float(profile["targetPct"]) / 100.0,
    )
    return profile


async def _propagate_envelope_to_open_monitors(
    user_id: int, sl_frac: float, tgt_frac: float
) -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """UPDATE active_trade_monitors
              SET sl = CASE WHEN UPPER(side) = 'SELL'
                            THEN ROUND(entry_price * (1 + :sl_frac), 4)
                            ELSE ROUND(entry_price * (1 - :sl_frac), 4)
                       END,
                  target = CASE WHEN UPPER(side) = 'SELL'
                                THEN ROUND(entry_price * (1 - :tgt_frac), 4)
                                ELSE ROUND(entry_price * (1 + :tgt_frac), 4)
                           END,
                  trail_sl = CASE
                      WHEN trail_active = 1 THEN trail_sl
                      WHEN UPPER(side) = 'SELL'
                          THEN ROUND(entry_price * (1 + :sl_frac), 4)
                      ELSE ROUND(entry_price * (1 - :sl_frac), 4)
                  END,
                  sl_pct_effective = :sl_pct,
                  updated_at = :now
            WHERE user_id = :u AND status = 'OPEN'""",
        {"sl_frac": sl_frac, "tgt_frac": tgt_frac,
         "sl_pct": sl_frac * 100.0, "now": now, "u": user_id},
    )


async def _ensure_corpus_seeded(user_id: int, start: float, target: float) -> None:
    """Idempotent corpus + milestones seed. Called after first onboarding."""
    existing = await db.query_one(
        "SELECT starting_capital FROM corpus_accounts WHERE user_id = :u", {"u": user_id}
    )
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if not existing:
        await db.execute(
            """INSERT INTO corpus_accounts
                (user_id, starting_capital, current_corpus, peak_corpus,
                 realised_pnl_today, realised_pnl_total, trades_today,
                 consecutive_losses, last_updated)
               VALUES (:u, :s, :s, :s, 0, 0, 0, 0, :t)""",
            {"u": user_id, "s": start, "t": now},
        )
    elif abs(float(existing.get("starting_capital") or 0) - start) > 0.5:
        # Starting corpus changed in Goal settings → re-base the paper account to
        # it (2026-07-21) so Funds Available + Goal progress reflect the edit. A
        # clean reset to the new starting money (paper practice capital); the
        # goal band reads corpus.starting_capital, so this is what makes it move.
        await db.execute(
            """UPDATE corpus_accounts SET starting_capital = :s, current_corpus = :s,
                 peak_corpus = :s, realised_pnl_today = 0, realised_pnl_total = 0,
                 consecutive_losses = 0, last_updated = :t WHERE user_id = :u""",
            {"u": user_id, "s": start, "t": now},
        )
        await db.execute("DELETE FROM corpus_milestones WHERE user_id = :u", {"u": user_id})
    # 5 milestones, 20%/40%/60%/80%/100% of (target-start) on top of start —
    # kept in sync with the current start/target on every save.
    for i in range(1, 6):
        pct = i / 5
        m_target = round(start + (target - start) * pct)
        label = f"{int(pct * 100)}% of goal"
        await db.execute(
            """INSERT INTO corpus_milestones
                (user_id, milestone_order, target, label, achieved)
               VALUES (:u, :o, :t, :l, 0)
               ON DUPLICATE KEY UPDATE target = VALUES(target), label = VALUES(label)""",
            {"u": user_id, "o": i, "t": m_target, "l": label},
        )

    # Seed default auto_mode (disabled by default — user arms via onboarding).
    await db.execute(
        """INSERT IGNORE INTO auto_modes (user_id, enabled, armed_at, reason, updated_at)
           VALUES (:u, 1, :t, :r, :t)""",
        {"u": user_id, "t": now,
         "r": "auto-armed on onboarding (full-auto policy)"},
    )
