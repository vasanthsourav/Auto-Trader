"""Shadow / counterfactual logging — learn from the trades you DIDN'T take.

The auto-trader evaluates many candidates each tick and takes ~1; the gates
reject the rest. Normally that learning is thrown away. This records EVERY
evaluated candidate (taken and rejected) with its setup factors + would-be
SL/target, then samples the option's price path to resolve what each WOULD have
done (hit target / hit SL / closed flat at EOD). The analyst blends these
counterfactual outcomes into its edge map — multiplying the learning data
several-fold WITHOUT taking a single extra (possibly bad) trade.

This is the honest "train faster" lever: more data, same tight gates.

  record_batch(uid, candidates, strategy_id) — log the considered candidates
  resolve_open(uid, eod=False)               — sample prices, resolve outcomes
  shadow_edge(days)                          — conditional win-rate over shadows
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from . import samco3
from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("shadow")
IST = timezone(timedelta(hours=5, minutes=30))
SL_PCT, TARGET_PCT = 0.30, 0.50   # mirror the monitor defaults
MAX_RESOLVE = 300                 # cap option quotes per resolution pass
                                  # (one day records ~200; quotes are one
                                  # batched multi_quote call, not N singles)

_DDL = """
CREATE TABLE IF NOT EXISTS shadow_trades (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, user_id BIGINT UNSIGNED, strategy_id BIGINT UNSIGNED NULL,
  day DATE, underlying VARCHAR(40), option_sym VARCHAR(64), side VARCHAR(4),
  conviction DECIMAL(6,2), regime VARCHAR(16), nifty_chg DECIMAL(8,3), entry_hour INT, taken TINYINT DEFAULT 0,
  entry_premium DECIMAL(12,2), sl_price DECIMAL(12,2), target_price DECIMAL(12,2),
  low_seen DECIMAL(12,2), high_seen DECIMAL(12,2),
  status VARCHAR(10) DEFAULT 'open', exit_premium DECIMAL(12,2) NULL, exit_reason VARCHAR(12) NULL,
  win TINYINT NULL, pnl_pct DECIMAL(8,2) NULL, created_at DATETIME, resolved_at DATETIME NULL,
  PRIMARY KEY (id), UNIQUE KEY uq_day_sym (user_id, day, option_sym), KEY ix_status (user_id, status))"""


async def _ensure() -> None:
    await db.execute(_DDL, {})
    # `gate` (2026-07-02): which entry gate rejected the candidate, NULL for
    # ones that reached the firing decision. Lets the analyst measure each
    # gate's filter quality (did it block losers or winners?). MySQL 8 has
    # no ADD COLUMN IF NOT EXISTS — swallow the duplicate-column error.
    try:
        await db.execute("ALTER TABLE shadow_trades ADD COLUMN gate VARCHAR(32) NULL", {})
    except Exception:
        pass
    # `news_sources` (2026-09-25): how many DISTINCT publications named this
    # stock when the candidate was formed. Recorded so corroboration can be
    # MEASURED — one outlet is a rumour, four independent outlets is an event —
    # and nothing gates on it yet.
    #
    # Baselines before 2026-09-25 are worthless: only 5 of 12 configured sources
    # actually reached the DB until a redirect bug in the logging wrapper was
    # fixed that day, so every earlier count is understated. Compare P&L by this
    # column using rows from 2026-09-26 onward.
    try:
        await db.execute(
            "ALTER TABLE shadow_trades ADD COLUMN news_sources TINYINT NULL", {})
    except Exception:
        pass


async def record_batch(uid: str, candidates: list[dict[str, Any]], strategy_id: int | None,
                       regime: str | None = None, taken_sym: str | None = None,
                       gate_by_sym: dict[str, str] | None = None) -> int:
    """Log every considered candidate (deduped per option_sym/day).
    ``gate_by_sym`` tags rejected candidates with the gate that refused
    them, so resolved outcomes measure each gate's filter quality."""
    if not candidates:
        return 0
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    day = datetime.now(IST).date().isoformat()
    hour = datetime.now(IST).hour
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    try:
        nchg = float((await samco3.get_quote("-21")).get("changePct") or 0)
    except Exception:
        nchg = 0.0
    n = 0
    for c in candidates:
        opt = c.get("optionSymbol")
        prem = float(c.get("entry") or c.get("estPremium") or 0)
        if not opt or prem <= 0:
            continue
        await db.execute(
            """INSERT IGNORE INTO shadow_trades
               (user_id,strategy_id,day,underlying,option_sym,side,conviction,regime,nifty_chg,
                entry_hour,taken,entry_premium,sl_price,target_price,low_seen,high_seen,status,created_at,gate,
                news_sources)
               VALUES (:u,:sid,:d,:un,:os,:sd,:cv,:rg,:nc,:h,:tk,:p,:sl,:tg,:p,:p,'open',:t,:g,
                :ns)""",
            {"u": user_id, "sid": strategy_id, "d": day, "un": c.get("symbol"),
             "os": opt, "sd": c.get("side"), "cv": c.get("convictionPct"),
             "rg": regime, "nc": nchg, "h": hour, "tk": 1 if opt == taken_sym else 0,
             "p": round(prem, 2), "sl": round(prem * (1 - SL_PCT), 2),
             "tg": round(prem * (1 + TARGET_PCT), 2), "t": now,
             "g": (gate_by_sym or {}).get(opt),
             # Clamped to TINYINT range; None when the signal predates the field
             # so "not recorded" stays distinguishable from "one source".
             "ns": (min(127, int(c["newsSourceCount"]))
                    if c.get("newsSourceCount") is not None else None)})
        n += 1
    if n:
        log.info("shadow_recorded", n=n, regime=regime)
    return n


async def resolve_open(uid: str, eod: bool = False) -> int:
    """Sample each open shadow's option price; resolve on SL/target/EOD."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        "SELECT * FROM shadow_trades WHERE user_id=:u AND status='open' AND day=CURDATE() "
        "ORDER BY id LIMIT :n", {"u": user_id, "n": MAX_RESOLVE})
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    # Option symbols need the chain-based resolver — a plain symbolSearch
    # returns EMPTY for strings like NIFTY07JUL2624150CE, which is why 200+
    # shadows sat 'open' forever (2026-07-02 root-cause). Resolve tokens
    # first (cached per contract), then ONE batched quote for all of them.
    tok_by_id: dict[int, str] = {}
    for r in rows:
        sym = r["option_sym"] or ""
        try:
            tok = (await samco3.resolve_option_token(sym)
                   if sym.endswith(("CE", "PE")) else await samco3._ensure_token(sym))
        except Exception:
            tok = None
        if tok:
            tok_by_id[r["id"]] = tok
    quote_by_tok: dict[str, dict] = {}
    if tok_by_id:
        try:
            quote_by_tok = {(q.get("token") or ""): q
                            for q in await samco3.multi_quote(sorted(set(tok_by_id.values())))}
        except Exception as e:
            log.warning("shadow_batch_quote_failed", err=str(e))
    resolved = 0
    for r in rows:
        q = quote_by_tok.get(tok_by_id.get(r["id"], ""))
        p = float(q.get("ltp") or 0) if q else 0.0
        if p <= 0:
            continue
        low = min(float(r["low_seen"]), p)
        high = max(float(r["high_seen"]), p)
        entry = float(r["entry_premium"])
        win = exit_reason = exit_p = None
        if high >= float(r["target_price"]):
            win, exit_reason, exit_p = 1, "TARGET", float(r["target_price"])
        elif low <= float(r["sl_price"]):
            win, exit_reason, exit_p = 0, "SL", float(r["sl_price"])
        elif eod:
            win, exit_reason, exit_p = (1 if p > entry else 0), "EOD", p
        if win is not None:
            await db.execute(
                """UPDATE shadow_trades SET status='closed', win=:w, exit_reason=:r,
                   exit_premium=:xp, pnl_pct=:pp, low_seen=:lo, high_seen=:hi, resolved_at=:t WHERE id=:id""",
                {"w": win, "r": exit_reason, "xp": round(exit_p, 2),
                 "pp": round((exit_p - entry) / entry * 100, 2), "lo": low, "hi": high,
                 "t": now, "id": r["id"]})
            resolved += 1
        else:
            await db.execute("UPDATE shadow_trades SET low_seen=:lo, high_seen=:hi WHERE id=:id",
                             {"lo": low, "hi": high, "id": r["id"]})
    if resolved:
        log.info("shadow_resolved", n=resolved, eod=eod)
    return resolved


async def resolve_stale(uid: str) -> int:
    """Shadows from PREVIOUS days that never got an EOD resolution (backend
    down at close, or the pre-fix token-resolution bug). Their price path
    can't be sampled any more — settle from the extremes we DID see, and
    void the rest so they leave the open pool instead of polluting it
    forever. Voided rows carry win=NULL and are excluded by shadow_stats."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        "SELECT * FROM shadow_trades WHERE user_id=:u AND status='open' AND day<CURDATE() "
        "ORDER BY id LIMIT 500", {"u": user_id})
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    settled = voided = 0
    for r in rows:
        entry = float(r["entry_premium"] or 0)
        high = float(r["high_seen"] or 0)
        low = float(r["low_seen"] or 0)
        if entry > 0 and high >= float(r["target_price"] or 0) > 0:
            win, reason, exit_p = 1, "TARGET", float(r["target_price"])
        elif entry > 0 and 0 < low <= float(r["sl_price"] or 0):
            win, reason, exit_p = 0, "SL", float(r["sl_price"])
        else:
            # Never breached either level in the samples we have (or was
            # never sampled at all) — no honest outcome to assign.
            await db.execute(
                "UPDATE shadow_trades SET status='void', exit_reason='STALE', "
                "resolved_at=:t WHERE id=:id", {"t": now, "id": r["id"]})
            voided += 1
            continue
        await db.execute(
            """UPDATE shadow_trades SET status='closed', win=:w, exit_reason=:r,
               exit_premium=:xp, pnl_pct=:pp, resolved_at=:t WHERE id=:id""",
            {"w": win, "r": reason, "xp": round(exit_p, 2),
             "pp": round((exit_p - entry) / entry * 100, 2), "t": now, "id": r["id"]})
        settled += 1
    if settled or voided:
        log.info("shadow_stale_swept", settled=settled, voided=voided)
    return settled + voided


async def gate_report(days: int = 30) -> list[dict[str, Any]]:
    """Per-gate counterfactual quality: of the candidates each gate refused,
    how many WOULD have won? A gate whose refused set wins >50% is blocking
    winners (loosen it); one whose refused set wins <40% is earning its keep."""
    await _ensure()
    cutoff = (datetime.now(IST).date() - timedelta(days=days)).isoformat()
    rows = await db.query(
        """SELECT gate, COUNT(*) n, SUM(win = 1) would_have_won,
                  ROUND(AVG(pnl_pct), 1) avg_pnl_pct
           FROM shadow_trades
           WHERE gate IS NOT NULL AND status = 'closed' AND win IS NOT NULL
             AND day >= :c
           GROUP BY gate ORDER BY n DESC""", {"c": cutoff})
    return [{"gate": r["gate"], "n": int(r["n"]),
             "would_have_won": int(r["would_have_won"] or 0),
             # float() — MySQL SUM() yields Decimal, which json.dumps rejects
             "refused_win_rate": round(float(r["would_have_won"] or 0) / float(r["n"]) * 100, 1),
             "avg_pnl_pct": float(r["avg_pnl_pct"] or 0)} for r in rows if r["n"]]


async def shadow_stats(days: int = 30) -> dict[str, Any]:
    """Counterfactual win-rate from resolved shadows — taken vs skipped."""
    await _ensure()
    cutoff = (datetime.now(IST).date() - timedelta(days=days)).isoformat()
    rows = await db.query(
        "SELECT taken, win FROM shadow_trades WHERE status='closed' AND win IS NOT NULL AND day>=:c",
        {"c": cutoff})
    def wr(sel):
        s = [r for r in rows if sel(r)]
        return (round(sum(r["win"] for r in s) / len(s) * 100, 1), len(s)) if s else (0.0, 0)
    taken_wr, taken_n = wr(lambda r: r["taken"])
    skip_wr, skip_n = wr(lambda r: not r["taken"])
    return {"total": len(rows), "taken_win_rate": taken_wr, "taken_n": taken_n,
            "skipped_win_rate": skip_wr, "skipped_n": skip_n,
            "gate_value": round(taken_wr - skip_wr, 1)}  # how much the gates' picks beat what they refused


async def strategy_record(strategy_id: int, days: int = 30) -> dict[str, Any]:
    """Out-of-sample track record for one (agentic) strategy, built from its
    resolved shadow book. Agentic strategies have no fixed rule-set to replay
    over historical candles — but the auto-trader has ALREADY shadow-logged
    every signal the agent saw on live prices and resolved each to win/loss.
    That IS the honest backtest: real decisions, real prices, no curve-fit.

    Returns headline stats, a day-by-day cumulative-return equity curve
    (each closed shadow contributes its pnl_pct, 1 unit per trade), a taken-vs
    -shadow split (proves the live gates pick better than what they refused),
    and the per-gate counterfactual. Empty-safe."""
    await _ensure()
    cutoff = (datetime.now(IST).date() - timedelta(days=days)).isoformat()
    rows = await db.query(
        """SELECT day, taken, win, pnl_pct, gate
           FROM shadow_trades
           WHERE strategy_id = :s AND status = 'closed' AND win IS NOT NULL
             AND day >= :c
           ORDER BY day, id""",
        {"s": strategy_id, "c": cutoff})

    resolved = len(rows)
    if not resolved:
        return {"strategyId": strategy_id, "days": days, "resolved": 0,
                "hasData": False,
                "note": "No resolved shadow trades yet for this strategy — the "
                        "agent needs a few live sessions to build a record."}

    def _pct(r) -> float:
        try: return float(r["pnl_pct"] or 0.0)
        except (TypeError, ValueError): return 0.0

    wins = [r for r in rows if r["win"]]
    losses = [r for r in rows if not r["win"]]
    win_pcts = [_pct(r) for r in wins]
    loss_pcts = [_pct(r) for r in losses]
    win_rate = round(len(wins) / resolved * 100, 1)
    avg_win = round(sum(win_pcts) / len(win_pcts), 1) if win_pcts else 0.0
    avg_loss = round(sum(loss_pcts) / len(loss_pcts), 1) if loss_pcts else 0.0
    # Expectancy per trade, in % of premium — the single honest edge number.
    p = len(wins) / resolved
    expectancy = round(p * avg_win + (1 - p) * avg_loss, 2)

    taken = [r for r in rows if r["taken"]]
    shadow = [r for r in rows if not r["taken"]]
    def _wr(sub): return round(sum(1 for r in sub if r["win"]) / len(sub) * 100, 1) if sub else 0.0

    # Day-by-day equity curve — cumulative sum of pnl_pct (1 unit/trade). Not a
    # capital figure; a normalized "sum of outcomes" line the UI plots as growth.
    by_day: dict[str, float] = {}
    for r in rows:
        by_day[str(r["day"])] = by_day.get(str(r["day"]), 0.0) + _pct(r)
    cum = 0.0
    equity_curve = []
    for d in sorted(by_day):
        cum += by_day[d]
        equity_curve.append({"date": d, "dailyPct": round(by_day[d], 1),
                             "cumulativePct": round(cum, 1)})

    # Per-gate counterfactual for THIS strategy's refused shadows.
    gates: dict[str, list] = {}
    for r in shadow:
        g = r["gate"] or "unclassified"
        gates.setdefault(g, []).append(r)
    by_gate = sorted(
        ({"gate": g, "n": len(v),
          "refusedWinRate": _wr(v),
          "avgPnlPct": round(sum(_pct(r) for r in v) / len(v), 1)}
         for g, v in gates.items()),
        key=lambda x: -x["n"])

    return {
        "strategyId": strategy_id, "days": days, "hasData": True,
        "dayFrom": str(rows[0]["day"]), "dayTo": str(rows[-1]["day"]),
        "resolved": resolved, "wins": len(wins), "losses": len(losses),
        "winRate": win_rate, "avgWinPct": avg_win, "avgLossPct": avg_loss,
        "expectancyPct": expectancy,
        "takenWinRate": _wr(taken), "takenN": len(taken),
        "shadowWinRate": _wr(shadow), "shadowN": len(shadow),
        "gateValue": round(_wr(taken) - _wr(shadow), 1),
        "equityCurve": equity_curve,
        "byGate": by_gate,
    }
