"""Live execution transport — turn a disciplined candidate into a REAL the broker order API
order, sized to the sleeve's per-trade risk cap, and log it.

Isolated: places via samco3.place_order (the broker order API) directly, never through
paper_broker/execution. Product names are Samco 3.0's own (from the account's
preferences): equity cash = Delivery, options/futures = Overnight (MIS/CNC/NRML
return HTTP 500). A single real order per call; multi-leg spreads compose this.
"""
from __future__ import annotations

import os
import re
import time
from typing import Any

import structlog

from app.services import samco3
from app.live_execution import config as live_config
from . import book

log = structlog.get_logger("live_execute")


# ── Real lot size from Samco's ScripMaster (authoritative) ──────────────────
# Hardcoded index lots drift when SEBI revises them (NIFTY 75→65 broke a real
# order 2026-07-08). For LIVE orders we look up the CURRENT lot straight from
# ScripMaster and round qty to a valid multiple, so a stale constant elsewhere
# can never send "not a multiple of regular lot" again.
_scrip_lots: dict[str, int] | None = None            # underlying(OPTIDX) → lot
_scrip_tok_lots: dict[str, int] | None = None        # token (e.g. 570177_MFO) → lot
_scrip_tok_meta: dict[str, dict[str, Any]] | None = None  # token → contract details
_scrip_rev: dict[str, str | None] | None = None      # (name,strike,opt,expISO) → token
_scrip_cash: dict[str, str] | None = None            # underlying name → NSE cash token

# ScripMaster instrument → OSB "inst" label.
_INST_LABEL = {"OPTIDX": "Index Option", "OPTSTK": "Stock Option",
               "OPTCOM": "Commodity Option", "OPTFUT": "Options on Futures"}

_MONTHS = {1: "JAN", 2: "FEB", 3: "MAR", 4: "APR", 5: "MAY", 6: "JUN",
           7: "JUL", 8: "AUG", 9: "SEP", 10: "OCT", 11: "NOV", 12: "DEC"}


def _sm_exp_to_iso(sm_exp: str) -> str:
    """ScripMaster expiry 'DD/MM/YY' → 'YYYY-MM-DD'. '' on failure."""
    try:
        d, m, y = sm_exp.strip().split("/")
        return f"20{int(y):02d}-{int(m):02d}-{int(d):02d}"
    except (ValueError, AttributeError):
        return ""


def _rev_key(name: str, strike: str, opt: str, exp_iso: str) -> str | None:
    """Normalised reverse-index key. None when any part is unusable."""
    try:
        s = int(round(float(strike)))
    except (ValueError, TypeError):
        return None
    n = (name or "").strip().upper()
    o = (opt or "").strip().upper()
    if not (n and o in ("CE", "PE") and exp_iso):
        return None
    return f"{n}|{s}|{o}|{exp_iso}"


def _scrip_path() -> str:
    env = os.getenv("ITB_SCRIPMASTER_PATH")
    if env:
        return env
    here = os.path.dirname(__file__)
    return os.path.abspath(os.path.join(here, "..", "..", "..", "..", "ScripMaster.csv"))


def _load_scrip() -> None:
    """Parse ScripMaster once → (a) OPTIDX underlying→lot for index spreads, and
    (b) token→lot for EVERY contract (indices, MCX OPTCOM, …) so any leg's real
    lot is available by its <token>_<exchange> id."""
    global _scrip_lots, _scrip_tok_lots, _scrip_tok_meta, _scrip_rev, _scrip_cash
    if _scrip_tok_lots is not None:
        return
    counts: dict[str, dict[int, int]] = {}
    tok: dict[str, int] = {}
    meta: dict[str, dict[str, Any]] = {}
    rev: dict[str, str | None] = {}
    cash: dict[str, str] = {}
    try:
        with open(_scrip_path()) as fh:
            for line in fh:
                f = line.split(",")
                if len(f) <= 7:
                    continue
                try:
                    lot = int(float(f[7]))
                except (ValueError, IndexError):
                    continue
                token = f[2].strip()
                inst = f[6]
                if token and lot > 0:
                    tok[token] = lot
                    tsym = f[3].strip() if len(f) > 3 else ""
                    opt = "CE" if tsym.endswith("CE") else "PE" if tsym.endswith("PE") else ""
                    strp = (f[8].strip() if len(f) > 8 else "")
                    exp = (f[9].strip() if len(f) > 9 else "")
                    name = (f[4].strip() if len(f) > 4 else "")
                    meta[token] = {
                        "tsym": tsym, "sn": name,
                        "inst": _INST_LABEL.get(inst, inst),
                        "lotSiz": lot, "optType": opt,
                        "strPrc": strp, "exp": exp,
                        "exc": ("NFO" if token.endswith("_NFO") else
                                "MFO" if token.endswith("_MFO") else
                                "BFO" if token.endswith("_BFO") else ""),
                    }
                    # Reverse index: (name, strike, CE/PE, expiryISO) → token, so an
                    # entry whose candidate carries the human contract details (but a
                    # stale/unmapped token) can be resolved to the AUTHORITATIVE Samco
                    # token before a real order is sent. Ambiguous keys → None (skip).
                    if opt and strp and exp:
                        k = _rev_key(name, strp, opt, _sm_exp_to_iso(exp))
                        if k:
                            rev[k] = token if k not in rev else (
                                token if rev[k] == token else None)
                # Cash index: F&O underlying name → NSE EQUITY token. The F&O
                # underlying and its cash scrip can differ (L&T trades as `LT` in
                # NFO but `LT-EQ` in NSE cash), and a candle read by the F&O name
                # silently returns 0 rows. ScripMaster is the authority — resolve
                # here instead of hardcoding per-symbol aliases.
                if inst == "EQ" and f[0].strip().upper() == "NSE":
                    nm = (f[4].strip() if len(f) > 4 else "").upper()
                    if nm and token:
                        cash.setdefault(nm, token)
                if inst == "OPTIDX":
                    und = f[4].upper()
                    counts.setdefault(und, {}).setdefault(lot, 0)
                    counts[und][lot] += 1
    except OSError:
        pass
    _scrip_lots = {u: max(d, key=d.get) for u, d in counts.items() if d}
    _scrip_tok_lots = tok
    _scrip_tok_meta = meta
    _scrip_rev = rev
    _scrip_cash = cash


def spread_legs_readable(legs_json: Any) -> dict[str, Any]:
    """Resolve a spread's legs (json string or list of {sym, side, action}) to
    human-readable strikes via ScripMaster — e.g. "SELL 23800 PE / BUY 23700 PE".
    Powers the UI so a spread isn't just "NIFTY Bull Put" with hidden legs."""
    import json as _json
    legs = legs_json
    if isinstance(legs, str):
        try:
            legs = _json.loads(legs or "[]")
        except Exception:  # noqa: BLE001
            legs = []
    out = []
    for lg in (legs or []):
        m = contract_meta(lg.get("sym") or "")
        strike = m.get("strPrc") or ""
        try:
            strike = str(int(float(strike)))          # 23800.0000 → 23800
        except (ValueError, TypeError):
            pass
        out.append({"action": lg.get("action") or "",
                    "strike": strike,
                    "side": lg.get("side") or m.get("optType") or ""})
    text = " / ".join(f"{l['action']} {l['strike']} {l['side']}"
                      for l in out if l["strike"])
    return {"legs": out, "legsText": text}


def resolve_cash_sym(underlying: str) -> str | None:
    """F&O underlying name → its NSE CASH token (e.g. `LT` → `11483_NSE`).

    The two namespaces diverge (L&T is `LT` in NFO but `LT-EQ` in NSE cash), and
    a candle/quote read by the F&O name comes back EMPTY rather than erroring —
    which silently blinded the reversal harness on every L&T entry. Returns None
    when unknown; callers should fall back to the raw name.
    """
    _load_scrip()
    if not underlying:
        return None
    return (_scrip_cash or {}).get(underlying.strip().upper())


def contract_meta(sym: str) -> dict[str, Any]:
    """Full contract details (tsym, sn, strPrc, exp, optType, lotSiz, inst, exc)
    for a <token>_<exchange> id — from ScripMaster. Empty dict if unknown."""
    _load_scrip()
    return dict((_scrip_tok_meta or {}).get((sym or "").strip()) or {})


def real_index_lot(underlying: str) -> int | None:
    _load_scrip()
    return (_scrip_lots or {}).get((underlying or "").upper())


def units_for(sym: str, qty: int | float, exchange: str | None) -> int:
    """Tradable UNITS for a position — the number every rupee figure multiplies by.

    The single source of truth for one rule that used to be hand-written in six
    places (2026-07-30): on MCX the broker reports ``qty`` in LOTS, so the real
    unit count is ``qty x ScripMaster lot``; on NFO/BFO ``qty`` is already units.

    Those six copies had drifted — some tested ``exchange == "MCX"`` and others
    ``in ("MCX","MFO")``, so a position stored as ``MFO`` silently skipped the
    multiplier in half of them. A seventh copy in the live P&L overlay showed
    CRUDEOILM (lot 10) at -Rs 115 against a real -Rs 1,154. Call this instead of
    writing the conditional again.
    """
    q = int(qty or 0)
    if (exchange or "").upper() not in ("MCX", "MFO"):
        return q
    return q * (real_lot_for_sym(sym) or 1)


def real_lot_for_sym(sym: str) -> int | None:
    """The current lot size of a contract by its <token>_<exchange> id."""
    _load_scrip()
    return (_scrip_tok_lots or {}).get((sym or "").strip())


def _cand_exp_iso(raw: str) -> str:
    """A candidate's expiry → 'YYYY-MM-DD'. Accepts what the engines actually
    emit: ISO ('2026-07-24') and Samco's list form ('24JUL2026'). Returns '' when
    it can't be parsed — callers must treat that as 'unknown', never as a match."""
    s = (raw or "").strip()
    if not s:
        return ""
    try:
        from datetime import datetime as _dt
        if len(s) >= 10 and s[4] == "-" and s[7] == "-":
            return s[:10]
        return _dt.strptime(s.upper(), "%d%b%Y").date().isoformat()
    except (ValueError, IndexError):
        return ""


def _same_contract(meta: dict[str, Any], strike: Any, opt: str, exp_raw: str) -> bool:
    """Is this ScripMaster contract the one the candidate describes?

    Identity = strike + side + expiry, compared as numbers and dates — so a
    difference in how the NAME or DATE is spelled can't cause a false miss (which
    is what silently killed every MCX order), while a genuinely different
    strike/expiry still fails closed.
    """
    try:
        if (meta.get("optType") or "").upper() != (opt or "").upper():
            return False
        if abs(float(meta.get("strPrc") or 0) - float(strike)) > 1e-6:
            return False
    except (TypeError, ValueError):
        return False
    want = _cand_exp_iso(exp_raw)
    got = _sm_exp_to_iso(meta.get("exp", "") or "")
    return bool(want) and bool(got) and want == got


def resolve_tradable_sym(candidate: dict[str, Any]) -> str | None:
    """Return a Samco-tradable <token>_<exchange> for this candidate, or None.

    The order path must never send a symbol the broker can't map (the cause of
    'Trading Symbol Doesn't exist' / 'Unable to process' rejects — a stale or
    unresolved token). Resolution order:
      1. If the candidate's own symbol is a token present in ScripMaster → use it.
      2. Else reverse-resolve from the human contract details it carries
         (underlying + strike + CE/PE + expiryISO) to the AUTHORITATIVE token.
      3. Else None → caller skips the order (no doomed send).
    Options only; equity/index/future candidates with no strike return their
    existing symbol if ScripMaster-known, else None."""
    _load_scrip()
    raw = (candidate.get("optionSymbol") or candidate.get("futureSymbol")
           or candidate.get("symbolToken") or candidate.get("samcoToken") or "").strip()
    name = (candidate.get("underlying") or candidate.get("symbol") or "").strip().upper()
    side = (candidate.get("side") or "").strip().upper()
    opt = side if side in ("CE", "PE") else ""
    strike = candidate.get("strike")
    exp_iso = (candidate.get("expiryISO") or "").strip()[:10]

    # 1. Option with full contract details → reverse-resolve to the AUTHORITATIVE
    # ScripMaster token. This wins over the candidate's own token, which may be
    # stale or mismatched (NAUKRI carried 127720 = the 1190CE, not its own strike).
    if name and opt and strike is not None and exp_iso:
        k = _rev_key(name, str(strike), opt, exp_iso)
        hit = (_scrip_rev or {}).get(k) if k else None
        if hit:                       # exact, unambiguous contract match
            return hit
        # We EXPECTED to resolve (we have the details) but the exact contract is
        # not in ScripMaster → do NOT fall back to a possibly-stale raw token.
        # Only trust the raw token if it exists AND its contract IS the one the
        # candidate describes (guards against a mismatched token: NAUKRI carried
        # 127720 = the 1190CE, not its own strike).
        #
        # Compare MEANING, not formatted strings (2026-07-16): comparing rev_keys
        # required the candidate's name/expiry to be spelled exactly like
        # ScripMaster's, and MCX candidates carry `symbol="NATURALGAS 280 PE"`
        # (spaced) + `expiryISO="24JUL2026"` (Samco form) — so a VALID token whose
        # contract matched perfectly was rejected, and every MCX live order was
        # silently skipped. Strike/side/expiry identity is the real safety
        # property; the name's spelling is not.
        m = (_scrip_tok_meta or {}).get(raw) if raw else None
        if m and _same_contract(m, strike, opt, exp_iso):
            return raw
        return None

    # 2. No structured option fields (index/equity/futures) → trust the raw token
    # only if ScripMaster knows it.
    if raw and raw in (_scrip_tok_meta or {}):
        return raw
    return None


_MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
           "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def _osb_expiry(scrip_exp: str) -> str:
    """ScripMaster 'DD/MM/YY' → OSB 'DDMONYYYY' (e.g. 16/07/26 → 16JUL2026)."""
    try:
        d, m, y = scrip_exp.split("/")
        return f"{int(d):02d}{_MONTHS[int(m) - 1]}20{int(y):02d}"
    except (ValueError, IndexError):
        return scrip_exp


_LEG_TYPE = {("BUY", "CE"): "LONG CALL", ("SELL", "CE"): "SHORT CALL",
             ("BUY", "PE"): "LONG PUT", ("SELL", "PE"): "SHORT PUT"}


async def build_osb_leg(sym: str, side: str, lots: int, lot_size: int) -> dict[str, Any]:
    """Build ONE fully-fielded OSB strategy-basket leg for `sym` from ScripMaster
    metadata + the live LTP. Rich fields are what create_strategy_basket needs
    (the simple shape was rejected)."""
    m = contract_meta(sym)
    ltp = 0.0
    try:
        q = await samco3.get_quote(sym)
        ltp = float(q.get("ltp") or 0)
    except Exception:  # noqa: BLE001
        pass
    qty = lot_size * lots
    leg_type = _LEG_TYPE.get(((side or "").upper(), (m.get("optType") or "").upper()), "")
    return {
        # order fields
        "bId": "1", "qty": str(qty), "prc": "0", "ordTyp": "MKT",
        "tranTyp": (side or "").upper(), "prdTyp": "Overnight", "trgPrc": "0",
        "amo": "NO", "discQ": "0", "vldt": "DAY", "tgtPrc": "0", "slPrc": "0",
        "trailSl": "N", "trailSlPrc": "0", "uTg": "MOB", "sym": sym,
        "isquoteBskt": "NO",
        # rich strategy fields
        "sn": m.get("sn", ""), "exp": _osb_expiry(m.get("exp", "")),
        "exc": m.get("exc", "NFO"), "optType": m.get("optType", ""),
        "tsym": m.get("tsym", ""), "ltp": str(ltp),
        "inst": m.get("inst", "Index Option"), "lotSiz": str(lot_size),
        "strPrc": str(m.get("strPrc", "")).split(".")[0],
        "strtgyLgTyp": leg_type, "strtgyExpTyp": "Current Expiry",
        "noOfLot": str(lots), "modfNoOfLot": str(lots),
    }


# DERIVATIVE ENTRIES GO IN AS INTRADAY (2026-08-19 operator directive:
# "since we are nearing expiry, buy the contracts on INTRADAY so the margin
# will be reduced").
#
# Intraday (MIS) carries a lower margin requirement than Overnight (NRML), and
# into expiry that is the difference between an entry filling and being refused
# for margin — the failure that trapped AUBANK and NAUKRI on 17-Aug, when a
# resting order reserved the account's whole derivative balance and every
# square-off was rejected.
#
# THE COST, stated because it is real: an Intraday position is auto-squared-off
# by the BROKER at session end, not carried. That suits this book — it already
# runs a 14:10 entry cutoff and its own EOD flatten — but it means a position
# cannot be held overnight while this is set.
#
# Exits are unaffected and must stay that way: they read the product from the
# broker's own position row, so an Intraday open is closed as Intraday and any
# still-open Overnight position keeps being closed as Overnight.
ENTRY_PRODUCT_DERIVATIVES = os.getenv("ITB_ENTRY_PRODUCT", "Intraday")


def _product_for(exchange: str, instrument_type: str) -> str:
    """Samco 3.0 product string. Cash equity carries as Delivery; options and
    futures (incl. MCX) use ENTRY_PRODUCT_DERIVATIVES (Intraday by default —
    see the note above). These match the account's prdTypSltd and are the only
    values that don't 500 on the broker order API.

    NOTE: Overnight maps to NRML, Intraday to MIS. On stock-option expiry day
    (and for some account prefs) Samco rejects NRML with "NRML orders are not
    allowed for cash market". Callers that place real orders should use
    ``place_order_with_product_fallback`` so the alternate product is tried
    automatically whichever way round the preference is set.
    """
    exc = (exchange or "").upper()
    is_cash_equity = exc in ("NSE", "BSE") and (instrument_type or "").lower() not in ("option", "future")
    return "Delivery" if is_cash_equity else ENTRY_PRODUCT_DERIVATIVES


# Samco 3.0 prdTyp names (mobile-app vocabulary). Older CNC/MIS/NRML aliases
# still appear on the positions book — normalise before sending placeOrder.
_PRODUCT_ALIASES = {
    "MIS": "Intraday", "INTRADAY": "Intraday",
    "NRML": "Overnight", "OVERNIGHT": "Overnight", "CF": "Overnight",
    "CNC": "Delivery", "DELIVERY": "Delivery", "CASH": "Delivery",
}


def normalize_product(product: str | None, default: str = "Overnight") -> str:
    """Map broker prdTyp (MIS/NRML/CNC/…) to the Samco 3.0 placeOrder string."""
    raw = (product or "").strip()
    if not raw:
        return default
    return _PRODUCT_ALIASES.get(raw.upper(), raw)


def _is_product_reject(reason: str | None) -> bool:
    """True when Samco rejected because the product type doesn't fit the
    instrument/segment (retry with the alternate product is safe)."""
    r = (reason or "").lower()
    return any(m in r for m in (
        "cashmarket", "cash market",
        "nrml orders are not allowed",
        "mis orders are not allowed",
        "not allowed for cash",
        "not allowed for nrml",
        "not allowed for mis",
        "invalid product",
        "prdtyp",
    ))


def product_fallback_chain(preferred: str | None = None) -> list[str]:
    """Ordered products to try for a derivative order. Prefer the broker's
    actual product (so an Intraday open is closed as Intraday); then Overnight
    (NRML carry); then Intraday (MIS — required on stock-option expiry day)."""
    first = normalize_product(preferred, ENTRY_PRODUCT_DERIVATIVES)
    if first == "Delivery":
        return ["Delivery"]
    chain = [first]
    for alt in ("Overnight", "Intraday"):
        if alt not in chain:
            chain.append(alt)
    return chain


async def place_order_with_product_fallback(
        *, sym: str, qty: int, side: str, order_type: str = "MKT",
        product: str | None = None, price: float | None = None,
) -> dict[str, Any]:
    """Place a real order, retrying with an alternate product on product-type
    rejects.

    Root cause of 2026-07-28 SL/target "not firing": exit_monitor always sent
    ``Overnight`` (NRML). Stock options opened as Intraday (or on expiry day)
    came back ``NFOorder not allowed for cashmarket`` / ``NRML orders are not
    allowed for cash market`` — the stop detected the hit but the square-off
    never filled, so the book kept retrying every tick (~200 fails that day).

    Samco still returns an ``ordNum`` on these rejects, so we key off ``ok``
    (not ordNum) when deciding whether to try the next product.
    """
    last: dict[str, Any] = {}
    tried: list[str] = []
    for prod in product_fallback_chain(product):
        tried.append(prod)
        res = await samco3.place_order(
            sym=sym, qty=qty, side=side, order_type=order_type,
            product=prod, price=price)
        last = res or {}
        last["productUsed"] = prod
        # Learn from a refusal (and forget on a fill) — see note_margin_reject.
        if not last.get("ok"):
            note_margin_reject(last.get("reason") or last.get("status"))
        if last.get("ok"):
            if len(tried) > 1:
                log.warning("LIVE_ORDER_PRODUCT_FALLBACK_OK", sym=sym, side=side,
                            product=prod, tried=tried, ord_num=last.get("ordNum"))
            return last
        reason = last.get("reason") or last.get("status") or ""
        if not _is_product_reject(reason):
            return last
        log.warning("LIVE_ORDER_PRODUCT_RETRY", sym=sym, side=side,
                    failed_product=prod, reason=str(reason)[:80],
                    msg="product rejected — trying next")
    return last


def _order_side(candidate: dict[str, Any]) -> str:
    """Translate a candidate's direction into a BUY/SELL order side. CE/PE are
    LONG option buys (the sleeve never naked-sells here); explicit BUY/SELL
    (futures/equity/spread legs) pass through."""
    side = (candidate.get("orderSide") or candidate.get("side") or "").upper()
    if side in ("BUY", "SELL"):
        return side
    if side in ("CE", "PE"):
        return "BUY"
    return "BUY"


def size_for_risk(candidate: dict[str, Any], per_trade_risk_inr: float,
                  avl_funds: float, fixed_lots: int = 0) -> dict[str, Any]:
    """Lots/qty for this candidate under the per-trade risk cap AND real funds.
    Risk model: a long option's worst case is its full premium; a futures/equity
    order's risk is bounded by (entry - SL) if given, else a conservative slice.
    ``fixed_lots`` >= 1 OVERRIDES risk-based sizing and buys exactly that many
    lots (still capped by affordable funds) — the per-user ``fixedLots`` setting
    (default 1). fixed_lots=0 restores risk-based sizing.
    Returns {qty, lots, estRiskInr, estCostInr, unitPrice} or {qty:0, reason}."""
    lot = int(candidate.get("lotSize") or 1) or 1
    price = float(candidate.get("entry") or candidate.get("premium")
                  or candidate.get("estPremium") or candidate.get("underlyingLtp") or 0)
    if price <= 0:
        return {"qty": 0, "reason": "no price on candidate"}
    itype = (candidate.get("instrumentType") or "option").lower()

    # RISK is governed by the STOP, not the full premium — a long option we exit
    # at its SL only loses (entry − SL), not the whole premium. (Same principle
    # as spreads.) Cost/funds still needs the full premium (you pay it upfront).
    sl = float(candidate.get("sl") or 0)
    if sl and 0 < sl < price:
        per_unit_risk = price - sl
    elif itype == "option":
        per_unit_risk = price               # no SL → full premium at risk
    else:
        per_unit_risk = price * 0.10        # futures/equity fallback slice
    risk_per_lot = per_unit_risk * lot
    if risk_per_lot <= 0:
        return {"qty": 0, "reason": "non-positive risk per lot"}

    max_lots_risk = int(per_trade_risk_inr // risk_per_lot)
    cost_per_lot = price * lot
    max_lots_funds = int(avl_funds // cost_per_lot) if cost_per_lot > 0 else 0
    if fixed_lots and int(fixed_lots) >= 1:
        # Fixed lot count (user 2026-07-14): buy EXACTLY `fixed_lots`, capped only
        # by affordable funds (the margin check below still guards). Overrides the
        # risk-based sizing. This is why GODREJCP-style 3-lot fills become 1 lot.
        lots = max(1, min(int(fixed_lots), max_lots_funds))
    else:
        # Risk cap NEVER blocks (user 2026-07-09): the SL is the risk control, so the
        # per-trade rupee cap only sizes UP — below it we still trade the minimum 1 lot.
        lots = max(1, min(max_lots_risk, max_lots_funds))
    # BUT do an INTERNAL margin pre-check (user 2026-07-09): if even 1 lot's cost
    # exceeds the available margin, Samco WILL reject ("Required margin exceeds
    # available margin") — so skip HERE instead of firing a doomed order at the
    # production API. This is a real affordability guard, not a risk-preference cap.
    est_cost = cost_per_lot * lots
    if est_cost > avl_funds:
        return {"qty": 0, "reason": (
            f"needs ₹{est_cost:,.0f} margin > ₹{avl_funds:,.0f} available — skipped "
            f"internally (avoids a broker margin reject)")}
    return {"qty": lot * lots, "lots": lots,
            "estRiskInr": round(risk_per_lot * lots),
            "estCostInr": round(est_cost),
            "unitPrice": price}


# ── Margin discipline — HARD RULE (user directive 2026-07-16) ───────────────
# NEVER hit the production ORDER API without proving the margin ourselves first.
# What went wrong: 3 orders fired inside ONE second, each sized against the SAME
# cached preflight funds snapshot (₹36,240) with no in-flight accounting — each
# looked affordable alone, together they blew the margin, and all 3 came back
# "Required margin exceeds available margin". Doomed calls on a production
# endpoint are pure waste (and the same class rejected ADANIGREEN the day before).
#
# The gate below: (a) re-reads funds FRESH (bypasses the account TTL cache), and
# (b) subtracts margin already committed by orders we fired seconds ago — the
# broker's own number lags — then refuses locally if it doesn't fit.
_inflight_margin: dict[str, list[tuple[float, float]]] = {}   # uid → [(ts, ₹), …]
_INFLIGHT_TTL_S = 90.0


def _reserve_margin(uid: str, amount: float) -> None:
    """Commit margin for an order we just sent (broker funds lag by seconds)."""
    _inflight_margin.setdefault(uid, []).append((time.time(), float(amount)))


# THE BROKER'S RMS IS THE ONLY AUTHORITY ON WHAT IT WILL ACCEPT (2026-08-20).
#
# The funds API and RMS do not agree, and RMS wins. AB10001 today:
#
#   funds  EQUITY cashBal 20,413.96 | DERIVATIVES netCash 0.00
#   RMS    "Required:8647.50, Available:8013.46 ... across exchange across
#           segment across product"
#
# `available_margin_status` reads cashBal for ONE configured segment, so it
# believed 20,414 and sized accordingly, while RMS enforces a pooled 8,013 that
# is neither segment's number. Three real orders were fired and rejected.
#
# The rejection itself carries the true figure, so it is read back rather than
# thrown away — a wasted round-trip becomes the one number RMS will honour. It
# also names the account ("for entity account-AB10001"), which means this works
# from every call site without threading a uid through five of them.
#
# Short TTL on purpose: `Available` is point-in-time and rises again as
# positions close, so a stale ceiling would under-size real trades. A filled
# order clears it outright.
_RMS_MARGIN_RE = re.compile(
    r"Margin\s+Exceeds\s*,?\s*Required:\s*([0-9][0-9,.]*)\s*,?\s*"
    r"Available:\s*([0-9][0-9,.]*)", re.I)
_RMS_ACCOUNT_RE = re.compile(r"account-([A-Za-z0-9]+)", re.I)
_rms_avail: dict[str, tuple[float, float]] = {}   # uid -> (available, ts)
_RMS_TTL_S = 120.0


def note_margin_reject(reason: str | None, uid: str | None = None) -> float | None:
    """Record the ``Available`` figure RMS quoted when it refused an order."""
    if not reason:
        return None
    m = _RMS_MARGIN_RE.search(str(reason))
    if not m:
        return None
    try:
        required = float(m.group(1).replace(",", ""))
        available = float(m.group(2).replace(",", ""))
    except ValueError:
        return None
    who = uid
    if not who:
        a = _RMS_ACCOUNT_RE.search(str(reason))
        who = a.group(1).upper() if a else None
    if not who:
        return None
    _rms_avail[who] = (available, time.time())
    log.warning("RMS_MARGIN_CEILING_LEARNED", uid=who,
                required=round(required), available=round(available),
                detail="broker refused on margin — sizing now clamps to the "
                       "figure RMS itself quoted, not the funds API's")
    return available


def rms_available(uid: str) -> float | None:
    """The broker-quoted ceiling for `uid`, if recent enough to still hold."""
    got = _rms_avail.get(uid)
    if not got or time.time() - got[1] > _RMS_TTL_S:
        return None
    return got[0]


def clear_margin_ceiling(uid: str) -> None:
    """A fill proves the ceiling moved — stop clamping to the old refusal."""
    _rms_avail.pop(uid, None)


def _reserved_margin(uid: str) -> float:
    now = time.time()
    keep = [(t, a) for (t, a) in _inflight_margin.get(uid, []) if now - t < _INFLIGHT_TTL_S]
    _inflight_margin[uid] = keep
    return sum(a for _, a in keep)


# uid -> monotonic time until which we stop asking Samco for this account's
# funds, because it answered 401. Only an operator re-login changes that answer,
# so asking again sooner is pure cost — and the cost is not just noise: AB10003
# presented a stale credential 614 times in one morning, which is how a Samco
# account gets blocked.
_funds_auth_block: dict[str, float] = {}
_FUNDS_AUTH_COOLDOWN_S = float(os.getenv("ITB_FUNDS_AUTH_COOLDOWN_S", "300"))


def note_funds_auth_ok(uid: str) -> None:
    """Clear the 401 cooldown — call after a successful re-login for `uid`."""
    _funds_auth_block.pop(uid, None)


def _DETERMINISTIC_FUNDS_FAIL(err: str) -> bool:
    """True when re-asking Samco the same question cannot produce a different
    answer. Auth rejection and an unbound session are properties of OUR state,
    not of a flaky wire — they change when the operator fixes the session, not
    0.4 seconds later."""
    e = (err or "").lower()
    return ("http 401" in e or "unauthorized" in e
            or "session not bound" in e or "http 403" in e)


async def available_margin_status(uid: str, *, fresh: bool = True) -> tuple[float, bool]:
    """(spendable ₹, ok). ``ok`` is False when the funds read genuinely FAILED —
    which is DIFFERENT from a real ₹0 balance. Callers that gate real money must
    fail closed on ``not ok``; callers that only DISPLAY funds must not render a
    failed read as "₹0 / no funds" (2026-07-21: a flaky read showed ₹0 on the
    panel AND made the live mirror reject real orders while the account held
    ₹12k+, so paper fired but the real mirror didn't).

    avlToTrade counts collateral, but a long-option premium is a pure cash debit,
    so the honest ceiling is the lower of avlToTrade and cashBal. fundsws returns
    these as strings, and intermittently returns an EMPTY body on HTTP 200 — we
    treat that blank payload as a FAILED read and retry, only reporting not-ok
    after the reads are genuinely exhausted.
    """
    import asyncio as _aio
    from app.live_sleeve import settings as _ls  # local: avoids an import cycle

    # NO SESSION ⇒ NO CALL (2026-09-29). This function was issuing 1,111 futile
    # Samco reads a day: 614 for AB10003 (session present but REJECTED — the
    # Keychain password is stale, so fundsws answers 401 every time) and 497 for
    # U1 (no session ever bound, so the adapter raised before the socket opened).
    # Each failure ran the full 3-attempt loop below, tripling it at the wire.
    #
    # This is not just noise. Repeatedly presenting rejected credentials is
    # exactly what gets a Samco account BLOCKED — the same failure mode the
    # morning-prep hard-fail latch exists to prevent — and it was running all
    # day, every day, from a display path.
    #
    # An unbound session is a deterministic, locally-knowable fact, so answering
    # it locally costs nothing and is strictly more honest: ok=False already
    # means "unknown", which is the correct answer here, and every real-money
    # caller fails closed on it.
    if not samco3.has_session():
        return 0.0, False

    # A session that Samco REJECTS is not better than no session. Back off for
    # a cooldown rather than re-presenting a credential we know is refused.
    _blocked_until = _funds_auth_block.get(uid, 0.0)
    if time.monotonic() < _blocked_until:
        return 0.0, False

    try:
        seg = (await _ls.get(uid)).get("fundSegment") or "EQUITY"
    except Exception:  # noqa: BLE001 — segment is a hint, not the money
        seg = "EQUITY"
    last_err = "no funds data"
    for attempt in range(3):
        try:
            if fresh:
                samco3.invalidate_account_cache()
            f = await samco3.account_summary(seg)
            avl_raw = f.get("avlToTrade")
            cash_raw = f.get("cashBal") if f.get("cashBal") not in (None, "") else f.get("netCash")
            blank = avl_raw in (None, "") and cash_raw in (None, "")
            if blank:
                last_err = "funds payload blank (Samco 200-empty)"
                raise ValueError(last_err)
            avl = float(avl_raw or 0)
            cash = float(cash_raw or 0)
            # EITHER FIGURE CAN GO NEGATIVE, AND A NEGATIVE ONE IS AN
            # ACCOUNTING ARTEFACT — NOT EVIDENCE OF ZERO CAPACITY.
            #
            # This has now zeroed out a funded account twice, in mirror images:
            #
            #   2026-07-24  avlToTrade -47,297  cashBal +12,683
            #               min() -> 0. "no funds Rs 0" with 12.7k idle.
            #               Fixed by using cashBal alone.
            #   2026-08-24  avlToTrade +11,143  cashBal   -244
            #               cashBal alone -> 0. AB10001 could not place a
            #               single real order all morning while holding 11.1k;
            #               every candidate died in sizing before any gate
            #               could even report why.
            #
            # avlToTrade is margin-available and goes negative when pledged
            # collateral is over-utilised; cashBal goes negative on a pending
            # charge or unsettled debit. Neither means "you have nothing". The
            # honest estimate is the LARGER of the two, floored at 0 — that
            # reading is correct for BOTH incidents above, where min() and
            # cashBal-alone were each right once and wrong once.
            #
            # Being optimistic here is cheap and self-correcting: RMS is the
            # real authority, the clamp below applies its quoted ceiling the
            # moment it refuses one order, and size_for_risk still caps lots.
            # Being pessimistic costs the whole trading day, silently.
            val = max(0.0, max(cash, avl) - _reserved_margin(uid))
            if cash <= 0 or avl <= 0:
                log.warning("margin_figure_negative_using_larger", uid=uid,
                            avl_to_trade=round(avl), cash_bal=round(cash),
                            using=round(max(cash, avl)),
                            detail="one of the broker's two funds figures is "
                                   "negative; taking the larger rather than "
                                   "reporting no capacity")
            # RMS OUTRANKS THE FUNDS API (see _RMS_MARGIN_RE above). When the
            # broker has recently told us what it will actually allow, that is
            # the ceiling — sizing against a larger number just buys another
            # rejection.
            _rms = rms_available(uid)
            if _rms is not None and _rms < val:
                log.info("margin_clamped_to_rms", uid=uid,
                         funds_api=round(val), rms=round(_rms))
                val = max(0.0, _rms - _reserved_margin(uid))
            _last_good_margin[uid] = (val, time.time())   # remember for stale-fallback
            _funds_auth_block.pop(uid, None)   # a good read clears the 401 backoff
            return val, True
        except Exception as e:  # noqa: BLE001 — unknown margin ⇒ retry, then report not-ok
            last_err = str(e)[:120]
            # RETRY ONLY WHAT A RETRY CAN FIX. The loop exists for Samco's
            # intermittent 200-with-blank-body, which genuinely does succeed on
            # a second ask. A 401 is the broker rejecting these credentials —
            # asking twice more, 0.4s apart, cannot change that answer and just
            # triples the rate of rejected logins against the account.
            if _DETERMINISTIC_FUNDS_FAIL(last_err):
                if uid not in _funds_auth_block:
                    log.warning("funds_auth_backoff", uid=uid,
                                cooldown_s=_FUNDS_AUTH_COOLDOWN_S,
                                err=last_err,
                                detail="Samco refused this session for funds; "
                                       "pausing the read until a re-login")
                _funds_auth_block[uid] = time.monotonic() + _FUNDS_AUTH_COOLDOWN_S
                break
            if attempt < 2:
                await _aio.sleep(0.4)
    # All reads failed (Samco's funds API blanks intermittently — 2026-07-24 user
    # kept seeing "no funds ₹0" with ₹22k available). Fall back to the LAST-KNOWN
    # -GOOD value if recent so the DISPLAY never renders ₹0 from a transient blank.
    # ok=False marks it stale/uncertain → the real-money GATE (available_margin)
    # still fails closed and ignores this cached value.
    good = _last_good_margin.get(uid)
    if good and (time.time() - good[1]) < _MARGIN_CACHE_TTL_S:
        log.info("margin_read_stale_fallback", uid=uid, cached=round(good[0]),
                 age_s=round(time.time() - good[1]), err=last_err)
        return good[0], False
    log.warning("margin_read_failed", uid=uid, err=last_err)
    return 0.0, False


# Last-known-good spendable margin per uid → (value, ts). Used ONLY to keep the
# DISPLAY resilient to Samco's intermittent blank funds responses; the real-money
# gate never trusts it (fails closed on a stale read).
# How far the replica feed may sit from the broker before an entry is REFUSED.
#
# Note what happens BELOW the threshold: the candidate is re-priced to the
# broker's number, so every gate after this — the premium floor included — and
# the SL/target derived later all reason about broker truth. A moderate gap is
# therefore safe to trade on the corrected price; the threshold is not about
# accuracy, it is about whether the SIGNAL was real. A setup detected on 9.18
# when the contract is 0.67 was never detected at all, and no amount of
# re-pricing makes it a trade.
#
# Measured 2026-08-20 with the feed in its current state:
#   SENSEX 855268_BFO   broker 68.15   arya 60.05     12% — a real contract,
#                                                     tradable once re-priced
#   IEX    113666_NFO   broker  0.67   arya  9.18   1270% — a fantasy
#
# 25% separates those cleanly. Tighten it with ITB_PRICE_CORROBORATION_TOL when
# the feed is healthy again.
PRICE_CORROBORATION_TOLERANCE = float(
    os.getenv("ITB_PRICE_CORROBORATION_TOL", "0.25"))

_last_good_margin: dict[str, tuple[float, float]] = {}
_MARGIN_CACHE_TTL_S = 300.0


async def available_margin(uid: str, *, fresh: bool = True) -> float:
    """REAL spendable money right now, minus in-flight commitments. FAIL-CLOSED:
    returns 0.0 whenever the read isn't fresh-ok (never trusts the stale cache),
    so a real order is blocked rather than fired on guessed funds. Real-money
    gates use THIS. Display code uses ``available_margin_status`` (which returns
    the last-known-good value on a transient blank so it never shows ₹0)."""
    value, ok = await available_margin_status(uid, fresh=fresh)
    return value if ok else 0.0


async def fill_price_for(ord_num: str, *, tries: int = 3) -> float | None:
    """The ACTUAL fill price of one order, from the broker's order book (`flPrc`).

    The cost basis MUST come from the fill, never from the signal's estimate:
    entry_price drives the SL, the target and the booked P&L. On 2026-07-16 a
    SENSEX order estimated at 97.55 actually filled at 95.00 — the stop was
    computed at 82.92 instead of 80.75 (2.7% early) and the loss was booked
    ₹49 worse than reality. `reconcile` snaps this too, but only every 5 min and
    from the broker's DAY-AVERAGE avgPrice, which is wrong for the current leg
    once a symbol has been round-tripped (that same contract averaged to 114.92).
    Per-order `flPrc` has neither flaw.

    Returns None if the order isn't executed yet (caller keeps the estimate and
    lets reconcile catch it) — never guesses.
    """
    import asyncio as _aio
    for i in range(max(1, tries)):
        try:
            ob = await samco3.order_book("ALL")
            rows = ((ob.get("res") or {}).get("orderBookList")) or []
            for r in rows:
                if str(r.get("ordNum") or "") == str(ord_num):
                    px = float(r.get("flPrc") or 0)
                    if px > 0:
                        return px
                    break          # found, not filled yet → wait and retry
        except Exception as e:  # noqa: BLE001 — never break a fire
            log.info("fill_price_lookup_failed", ord_num=ord_num, err=str(e)[:90])
            return None
        if i < tries - 1:
            await _aio.sleep(0.7)
    return None


_EXC_SEG = {"NFO": "nse_fo", "BFO": "bse_fo", "MCX": "mcx_fo",
            "MFO": "mcx_fo", "NSE": "nse_cm", "BSE": "bse_cm"}


async def external_fill_price(*, qty: int, side: str, exchange: str) -> float | None:
    """Best-effort fill price of a close WE didn't place (manual / GTT / app).

    The order book carries NO symbol (`symOrdId` is blank), and `positions()`
    drops a position the moment it's flat — so an external close can only be
    matched on the fields the order book does expose: Executed + side + exact qty
    + exchange segment. Ambiguous (0 or 2+ matches) → None, and the caller books
    the live LTP instead. Never guess: booking exit=entry/pnl=0 (the old
    behaviour) is a FICTION that silently swallowed a real +₹487.50 on
    2026-07-16 and fed the day-loss cap, the analyst grade and the track record a
    number that never happened.
    """
    seg = _EXC_SEG.get((exchange or "").upper())
    try:
        ob = await samco3.order_book("ALL")
        rows = ((ob.get("res") or {}).get("orderBookList") or [])
    except Exception as e:  # noqa: BLE001
        log.info("external_fill_lookup_failed", err=str(e)[:90])
        return None
    hits = []
    for r in rows:
        try:
            if (str(r.get("ordSts") or "").strip().lower() == "executed"
                    and str(r.get("tranTyp") or "").upper() == (side or "").upper()
                    and int(float(r.get("tQty") or 0)) == int(qty)
                    and (seg is None or str(r.get("excSeg") or "") == seg)
                    and float(r.get("flPrc") or 0) > 0):
                hits.append(float(r["flPrc"]))
        except (TypeError, ValueError):
            continue
    if len(hits) != 1:
        log.info("external_fill_ambiguous", qty=qty, side=side, exchange=exchange,
                 matches=len(hits))
        return None
    return hits[0]


async def _place_order_safe(*, sym: str, qty: int, side: str, order_type: str,
                            product: str, price: float | None, max_retries: int = 2):
    """samco3.place_order with product-fallback + a BOUNDED transient retry.

    1. Product-aware: on "NRML/cashmarket" rejects, try the alternate product
       (Intraday ↔ Overnight) — see place_order_with_product_fallback.
    2. Transient-only retry: "Unable to process…" etc. ONLY when the broker
       clearly rejected BEFORE accepting (no ordNum). The moment an order
       number comes back we stop — a blind retry would double-fire real money.
    """
    import asyncio
    transient_markers = ("unable to process", "timeout", "timed out", "try again",
                         "temporarily", "please retry", "502", "503", "gateway", "connection")
    last: dict[str, Any] = {}
    for attempt in range(max_retries + 1):
        # First attempt (and post-transient retries) use the full product chain
        # so stock-option expiry / Intraday opens don't die on Overnight alone.
        res = await place_order_with_product_fallback(
            sym=sym, qty=qty, side=side, order_type=order_type,
            product=product, price=price)
        last = res or {}
        if last.get("ok"):
            if attempt:
                log.warning("LIVE_ORDER_RETRY_OK", sym=sym, attempt=attempt,
                            ordNum=last.get("ordNum"),
                            product=last.get("productUsed"))
            return last
        # Product fallback already exhausted alternates. Only re-loop for
        # pure transport/transient failures with NO order number.
        if last.get("ordNum"):
            return last
        reason = (last.get("reason") or last.get("status") or "").lower()
        if attempt >= max_retries or not any(m in reason for m in transient_markers):
            return last
        log.warning("LIVE_ORDER_RETRY", sym=sym, attempt=attempt + 1,
                    reason=reason[:50], msg="transient rejection — retrying (no order number returned)")
        await asyncio.sleep(0.6 * (attempt + 1))
    return last


# Index underlyings — a candidate on one of these is the INDEX segment; a
# commodity carries segment/exchange MCX; everything else is a single-stock.
_LIVE_INDEX = {"NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX", "MIDCPNIFTY", "BANKEX"}


def _live_segment_of(candidate: dict[str, Any]) -> str:
    """The LIVE segment a candidate belongs to: MCX / INDEX / STOCK."""
    if (candidate.get("segment") or "").upper() in ("MCX", "MFO"):
        return "MCX"
    if (candidate.get("exchange") or "").upper() in ("MCX", "MFO"):
        return "MCX"
    sym = (candidate.get("symbol") or "").upper()
    return "INDEX" if sym in _LIVE_INDEX else "STOCK"


def _segment_enabled_live(s: dict[str, Any], seg: str) -> bool:
    """Whether real money is allowed to trade `seg`, per the LIVE segment switches."""
    if seg == "MCX":
        return bool(s.get("enableMcx"))
    if seg == "INDEX":
        return bool(s.get("enableIndexOptions"))
    return s.get("enableStockOptions", True) is not False


async def _persist_refusal(uid: str, sym: str, gate: str, reason: str) -> None:
    """Refusals were LOG-ONLY, so "why did nothing fire?" always meant grepping
    ANSI logs (it took hours, four separate times, on 10-11 Aug). Persisted
    here so the admin Activity feed can answer it in one glance. Best-effort:
    a refusal record must never block or delay the refusal itself."""
    try:
        from app.database import client as db
        await db.execute(
            """CREATE TABLE IF NOT EXISTS live_refusals (
                 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
                 ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                 uid VARCHAR(24) NOT NULL, sym VARCHAR(64) NULL,
                 gate VARCHAR(48) NOT NULL, reason VARCHAR(300) NULL,
                 INDEX idx_ts (ts)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
        await db.execute(
            "INSERT INTO live_refusals (uid, sym, gate, reason) VALUES (:u,:s,:g,:r)",
            {"u": uid[:24], "s": (str(sym) if sym else None) and str(sym)[:64],
             "g": gate[:48], "r": (reason or "")[:300]})
    except Exception as e:  # noqa: BLE001
        log.debug("refusal_persist_failed", err=str(e)[:80])


async def place_live(uid: str, candidate: dict[str, Any], *,
                     per_trade_risk_inr: float, avl_funds: float,
                     strategy: str | None = None,
                     approved: bool = False,
                     lots: int | None = None,
                     slot_budget_inr: float | None = None) -> dict[str, Any]:
    """Place ONE real order for `candidate`, sized to the risk cap. Returns the
    samco3 result augmented with sizing, and logs to the live book. Honors the
    env dry-run: when on, it LOGS the intended order and sends nothing.

    If the user has `requireApproval` on and this isn't an already-approved
    re-entry, NOTHING is placed — a pending approval is created and pushed to the
    user's phone (Telegram approve/skip links); the order fires only on approve.

    ``lots`` (2026-07-29) overrides the sleeve's configured lot sizing for THIS
    order — the manual BUY button on the Signals page passes the quantity the
    user typed. It replaces only the lot COUNT: sizing still runs through
    size_for_risk, so the funds cap, the authoritative ScripMaster lot and every
    gate below apply exactly as they do to an auto-fire. None = size as
    configured."""
    # SEGMENT KILL SWITCH (2026-07-23) — the SINGLE chokepoint every real-order
    # path funnels through (mirror / independent / approved). Real money MUST
    # honour the LIVE segment switches. The mirror fires whatever PAPER fired, and
    # paper has all segments ON, so a real MCX CRUDEOILM fired at 09:35 while
    # enableMcx=False. Gate here so NO path can ever fire a disabled segment.
    from . import settings as _lset
    _seg = _live_segment_of(candidate)
    if not _segment_enabled_live(await _lset.get(uid), _seg):
        log.warning("live_segment_disabled_skip", uid=uid,
                    symbol=candidate.get("symbol"), segment=_seg,
                    strategy=strategy)
        return {"ok": False, "skipped": True, "reason":
                f"{_seg} options disabled for live (segment kill switch) — not sent"}
    if not approved:
        from . import settings as _ls, approvals
        if (await _ls.get(uid)).get("requireApproval"):
            appr = await approvals.create(uid, candidate, strategy)
            await _notify_approval(uid, candidate, appr["token"])
            return {"ok": False, "pending": True, "token": appr["token"],
                    "reason": "awaiting phone approval"}
    # Resolve to a Samco-tradable token via ScripMaster BEFORE sending. A stale /
    # unmapped token (e.g. NAUKRI 127720_NFO) or an unresolved human symbol (e.g.
    # TITANJUL264600CE) is what triggers the broker "Trading Symbol Doesn't exist"
    # / "Unable to process" rejects. resolve_tradable_sym() trusts a valid current
    # token, else reverse-resolves the human contract to the authoritative token,
    # else returns None → we SKIP rather than fire a doomed real order.
    sym = resolve_tradable_sym(candidate)
    exchange = (candidate.get("exchange") or "").upper()
    itype = (candidate.get("instrumentType") or "option").lower()
    if not sym:
        _raw = (candidate.get("optionSymbol") or candidate.get("futureSymbol")
                or candidate.get("symbolToken") or "")
        log.warning("live_entry_unresolved_skip", uid=uid, symbol=candidate.get("symbol"),
                    raw=_raw, strike=candidate.get("strike"),
                    expiry=candidate.get("expiryISO"), side=candidate.get("side"))
        return {"ok": False, "skipped": True, "reason":
                "contract not tradable in ScripMaster (stale/unlisted token) — not sent"}
    # PER-SEGMENT daily cap (2026-08-03). Checked here, at place_live — the single
    # chokepoint every real path funnels through (mirror / independent / approved)
    # — so one check covers them all, exactly like the no-re-entry rule below.
    #
    # This is IN ADDITION to the pooled maxOrdersPerDay, never instead of it: the
    # pooled number stays the hard ceiling and this only carves it up. A NULL cap
    # means "no per-segment limit", which is the pre-existing behaviour — so this
    # is inert until the user actually sets a value.
    # `_seg` above is already this candidate's segment via _live_segment_of() —
    # reuse it rather than re-deriving, so the cap can never disagree with the
    # segment kill switch about what a contract IS.
    try:
        _sset = await _lset.get(uid)
        _cap = {"INDEX": _sset.get("maxIndexTradesPerDay"),
                "STOCK": _sset.get("maxStockTradesPerDay"),
                "MCX": _sset.get("maxMcxTradesPerDay")}.get(_seg)
        if _cap is not None and int(_cap) >= 0:
            _used = (await book.segment_orders_today(uid)).get(_seg, 0)
            if _used >= int(_cap):
                log.warning("segment_cap_blocked", uid=uid, segment=_seg,
                            used=_used, cap=int(_cap))
                return {"ok": False, "skipped": True, "reason": (
                    f"{_seg} daily cap reached ({_used}/{int(_cap)}) — "
                    f"other segments still have capacity — not sent")}
    except Exception as _e:  # noqa: BLE001 — a cap read must never wedge trading
        log.warning("segment_cap_check_failed", uid=uid, err=str(_e)[:120])

    # STRICT no-re-entry (2026-07-24): never fire a REAL order for a contract
    # already open live. ONE position per contract — no duplicate/averaged real
    # exposure. place_live is the single chokepoint every real path funnels
    # through (mirror / independent / approved), so this one gate covers them all.
    # Match on the resolved broker token `sym` — the exact id the live book keys
    # on — so CRUDEOIL vs CRUDEOILM and each strike/expiry are distinct contracts.
    try:
        _open_live_syms = {p.get("sym") for p in await book.open_live_positions(uid)}
    except Exception as _e:  # noqa: BLE001 — a lookup hiccup must not wedge trading
        _open_live_syms = set()
        log.warning("live_dedup_lookup_failed", uid=uid, sym=sym, err=str(_e))
    if sym in _open_live_syms:
        log.warning("duplicate_live_contract_blocked", uid=uid, sym=sym,
                    symbol=candidate.get("symbol"), strategy=strategy)
        return {"ok": False, "skipped": True, "reason": (
            f"already holding an open live position in "
            f"{candidate.get('symbol') or sym} — re-entry of the same contract is "
            f"blocked (strict one-position-per-contract rule) — not sent")}

    # HARD trading-window gate (2026-07-10): only send an ENTRY when the market is
    # open AND past 09:20 (skip opening-auction volatility). Covers mirror +
    # approved + independent. Exits are gated separately (allowed from open).
    from . import market_hours
    if not market_hours.entry_allowed(exchange):
        _co = market_hours.entry_cutoff(exchange)
        return {"ok": False, "reason": (
            f"outside entry window ({market_hours.session_label(exchange)}); "
            f"new real entries {market_hours._ENTRY_START.strftime('%H:%M')}–"
            f"{_co.strftime('%H:%M')} IST only — not sent")}

    # SCHEDULED-EVENT BLACKOUT ON REAL MONEY (2026-08-05).
    #
    # This gate exists separately because the live sleeve has its OWN entry-window
    # check. `signal_queue` calls entry._check_entry_window (which carries the
    # blackout), but orders placed through THIS path used only
    # market_hours.entry_allowed — so real orders could be sent straight into an
    # RBI policy announcement or an EIA crude print while the paper book was
    # correctly held. Paper protected, real money not, is the worst possible way
    # round, and matches the known split-gate hazard in this codebase.
    #
    # Fails OPEN: an unreadable calendar never blocks a real order.
    try:
        from app.services import event_calendar as _ec
        _held, _why = _ec.blackout(exchange)
        if _held:
            log.warning("live_entry_event_blackout", exchange=exchange, reason=_why)
            return {"ok": False, "reason": f"event blackout — {_why}"}
    except Exception as e:  # noqa: BLE001 — never wedge a live entry on this
        log.warning("live_event_blackout_check_failed", err=str(e)[:110])

    # ── THE SAME SPLIT-GATE HAZARD, AGAIN (2026-08-10) ───────────────────────
    #
    # Three gates shipped on 07-08 Aug — the index entry window, the per-segment
    # conviction window, and the premium floor — all live in entry.place_entry,
    # which is the PAPER path. This function had none of them, so on 10-Aug the
    # paper book correctly refused 522 index attempts outside 12:00-12:30 while
    # real money opened NIFTY options at 09:36 and 10:15. The user's rules were
    # protecting the book that does not matter.
    #
    # That is exactly the failure documented twenty lines above for the event
    # blackout. Adding a gate to entry.py and not here is now a known, repeated
    # trap in this codebase: any NEW entry rule must be added in BOTH places or
    # it does not govern real money.
    #
    # Fails OPEN, like every gate here: an unreadable profile must never wedge a
    # live order. These checks only ever REFUSE a new entry — they cannot close
    # or modify an existing position.
    # REAL-MONEY FREEZE (2026-08-21) — the admin portal's lock. Stronger than
    # the fleet halt below: while it is on the engine places no real order of
    # any kind, entries or exits. Paper is deliberately untouched. Checked here
    # because place_live is the one door every real entry walks through.
    try:
        from app.live_sleeve import freeze as _frz
        _fz, _fz_note = _frz.state()
        if _fz:
            log.warning("live_entry_refused", uid=uid, sym=sym, gate="real_frozen",
                        reason=_fz_note or "admin portal locked")
            await _persist_refusal(uid, sym, "real_frozen",
                                   _fz_note or "admin portal locked")
            return {"ok": False, "gate": "real_frozen",
                    "reason": ("REAL MONEY FROZEN — the admin portal is locked. "
                               "Unlock it to resume; paper is unaffected.")}
    except Exception as e:  # noqa: BLE001 — a broken freeze check must not wedge entries
        log.warning("real_freeze_entry_check_failed", err=str(e)[:90])

    # FLEET HALT (2026-08-11). One admin action stops NEW real entries on EVERY
    # account and EVERY path — positions stay managed, exits still work. A
    # marker FILE, not memory: the API restarts several times a day (deploys,
    # supervisor respawns) and a panic flag that silently lifts on restart is
    # worse than none. Checked here because place_live is the one door every
    # real order walks through — the same chokepoint lesson as the gates and
    # the day-loss cap.
    try:
        import pathlib as _pl
        _halt = _pl.Path(__file__).resolve().parents[3].parent / "ops" / "HALT_ALL"
        if _halt.exists():
            _note = ""
            try:
                _note = _halt.read_text()[:120].strip()
            except Exception:  # noqa: BLE001
                pass
            log.warning("live_entry_refused", uid=uid, sym=sym, gate="fleet_halt",
                        reason=_note or "HALT_ALL marker present")
            await _persist_refusal(uid, sym, "fleet_halt", _note or "HALT_ALL")
            return {"ok": False, "gate": "fleet_halt",
                    "reason": f"FLEET HALTED by admin — no new real entries ({_note or 'ops/HALT_ALL present'})"}
    except Exception as e:  # noqa: BLE001 — a broken halt check must not wedge entries
        log.warning("fleet_halt_check_failed", err=str(e)[:90])

    # DAY-LOSS CAP AT THE CHOKEPOINT (2026-08-11, user report: "when the daily
    # loss budget is acquired all the trades has not stopped — the trade has
    # been running the whole day"). The cap lived ONLY in trader.preflight, but
    # the paper-mirror path and orchestration/executor.py call place_live
    # directly and never run preflight — so on 10-Aug AB10001 blew through its
    # cap (−₹14,052 vs −₹10,000) and kept opening real positions until 13:13.
    # Same defect family as every gate this week: enforced in one caller
    # instead of at the chokepoint every caller must pass. Fails OPEN on read
    # errors (an unreadable cap must not wedge the book) but logs loudly.
    try:
        from app.live_sleeve import settings as _lset_cap
        from app.live_sleeve import trader as _trader_cap
        _lsc = await _lset_cap.get(uid) or {}
        _cap = float(_lsc.get("dayLossCapInr") or 0)
        if _cap > 0:
            _dp = await _trader_cap._real_day_pnl(uid)
            if _dp is not None and _dp <= -abs(_cap):
                log.warning("live_entry_refused", uid=uid, sym=sym,
                            gate="day_loss_cap",
                            reason=f"day P&L {_dp:,.0f} <= cap -{_cap:,.0f}")
                await _persist_refusal(uid, sym, "day_loss_cap",
                                       f"day P&L {_dp:,.0f} <= cap -{_cap:,.0f}")
                return {"ok": False, "gate": "day_loss_cap",
                        "reason": (f"day loss cap hit (₹{_dp:,.0f} ≤ −₹{_cap:,.0f}) — "
                                   f"no new real entries for the rest of the day")}
    except Exception as e:  # noqa: BLE001 — fail open, loudly
        log.warning("live_day_loss_cap_check_failed", uid=uid, err=str(e)[:120])

    # THE BROKER MUST AGREE ON THE PRICE BEFORE REAL MONEY MOVES (2026-08-20).
    #
    # Every gate below this line — the premium floor most of all — reasons about
    # a price that came from the arya replica, whose upstream currently drops
    # the connection every 2-3 seconds. A token that misses a tick keeps its
    # last value, and a WRONG price does not fail safely, it fails expensively:
    #
    #   IEX26AUG122.5CE   arya 11.65   broker 1.87
    #
    # 11.65 cleared the Rs 20/Rs 10 premium floor that 1.87 exists to fail. The
    # sleeve bought 4350 of it, wrote 11.65 as the entry, derived an SL and a
    # target above 10 on a Rs 1.76 option, and closed straight back out. Both
    # legs paid brokerage and the book recorded a +Rs 42,468 profit that never
    # happened. Repeat that and the account bleeds fees on nothing.
    #
    # `broker_quote` deliberately bypasses arya AND the quote cache — a second
    # opinion from the same source is not a second opinion. One extra call per
    # entry attempt, on a 30s cadence, is cheap next to a wrong round trip.
    #
    # Fails CLOSED: if the broker will not give a price, no real order goes out.
    try:
        # READ THE FIELD THE CANDIDATES ACTUALLY CARRY (2026-08-20, same day,
        # second pass). The first version of this gate looked at price/ltp/
        # premium. Signals carry `estPremium` and leave `premium` NULL, so
        # _cand_px was 0, the `> 0` test was False, and the gate silently did
        # NOTHING on the one path it exists for. It reported zero refusals and
        # I read that as "prices agree" — it meant "never ran".
        #
        # SENSEX20AUG2677400CE went through it: signal 387.23, broker 172.65,
        # actual fill 173.75. A 124% error walked straight past a 25% gate.
        # `size_for_risk` reads estPremium too, which is exactly why it sized
        # off 387.23.
        _cand_px = float(candidate.get("price") or candidate.get("ltp")
                         or candidate.get("premium")
                         or candidate.get("estPremium") or 0)
        if _cand_px <= 0:
            # A candidate with no price at all cannot be corroborated, and a
            # gate that cannot run must not wave the order through.
            log.error("LIVE_ENTRY_NO_CANDIDATE_PRICE", uid=uid, sym=sym,
                      keys=sorted(candidate.keys())[:14],
                      detail="no price field on this candidate — refusing "
                             "rather than placing an uncorroborated order")
            await _persist_refusal(uid, sym, "price_uncorroborated",
                                   "candidate carried no price to check")
            return {"ok": False, "gate": "price_uncorroborated",
                    "reason": "candidate carried no price to corroborate — "
                              "no real order placed"}
        if _cand_px > 0:
            _bq = await samco3.broker_quote(sym)
            _bpx = float((_bq or {}).get("ltp") or 0)
            if _bpx <= 0:
                log.warning("live_entry_refused", uid=uid, sym=sym,
                            gate="price_uncorroborated",
                            reason="broker returned no price — refusing to "
                                   "size real money off the replica feed alone")
                await _persist_refusal(uid, sym, "price_uncorroborated",
                                       "broker returned no price")
                return {"ok": False, "gate": "price_uncorroborated",
                        "reason": ("broker gave no price for this contract — "
                                   "no real order placed")}
            _dev = abs(_bpx - _cand_px) / _bpx
            if _dev > PRICE_CORROBORATION_TOLERANCE:
                log.error("LIVE_ENTRY_PRICE_DISAGREES", uid=uid, sym=sym,
                          candidate_px=round(_cand_px, 2), broker_px=round(_bpx, 2),
                          deviation_pct=round(_dev * 100, 1),
                          detail="the feed and the broker disagree on this "
                                 "contract's price — refusing the entry rather "
                                 "than buying on the wrong one")
                await _persist_refusal(
                    uid, sym, "price_uncorroborated",
                    f"feed {_cand_px:.2f} vs broker {_bpx:.2f} "
                    f"({_dev * 100:.0f}% apart)")
                return {"ok": False, "gate": "price_uncorroborated",
                        "reason": (f"price disagreement: feed ₹{_cand_px:.2f} vs "
                                   f"broker ₹{_bpx:.2f} ({_dev * 100:.0f}% apart) "
                                   f"— no real order placed")}
            # The broker's price is the one every gate below should reason
            # about, and the one sizing must use. `estPremium` is included
            # deliberately: that is the field size_for_risk reads, so leaving
            # it stale would size the order off the number we just rejected.
            candidate = {**candidate, "price": _bpx, "ltp": _bpx,
                         "estPremium": _bpx}
            log.info("live_entry_price_corroborated", uid=uid, sym=sym,
                     candidate_px=round(_cand_px, 2), broker_px=round(_bpx, 2),
                     deviation_pct=round(_dev * 100, 1))
    except Exception as e:  # noqa: BLE001 — corroboration is a GATE: fail closed
        log.warning("live_price_corroboration_failed", uid=uid, sym=sym,
                    err=str(e)[:140])
        return {"ok": False, "gate": "price_uncorroborated",
                "reason": f"could not corroborate price with the broker: {str(e)[:90]}"}

    # ONE shared stack, live-scoped — see entry.run_live_gates for what is in it
    # and, just as importantly, what is deliberately left out. Placed at THIS
    # chokepoint so it covers every caller of place_live, including
    # orchestration/executor.py, which bypasses trader.py's own checks entirely.
    try:
        from app.services import entry as _entry
        # operator_approved: a human pressed Buy or approved on the phone, so the
        # 2026-09-21 advisory gates (which judge the ENGINE's picks) step aside.
        _g = await _entry.run_live_gates(uid, candidate, operator_approved=approved)
        if not _g["ok"]:
            log.warning("live_entry_refused", uid=uid, sym=sym,
                        gate=_g.get("gate"), reason=_g.get("reason"))
            await _persist_refusal(uid, sym, str(_g.get("gate") or "gate"),
                                   str(_g.get("reason") or ""))
            return {"ok": False, "reason": _g["reason"],
                    "gate": _g.get("gate")}
    except Exception as e:  # noqa: BLE001 — a gate read must never wedge real money
        log.warning("live_entry_gate_check_failed", uid=uid, err=str(e)[:120])

    # Correct the lot size from ScripMaster (the candidate's lotSize is often 1
    # / stale — e.g. CRUDEOIL option real lot 100). Samco rejects a qty that
    # isn't a multiple of the real lot ("16328: not a multiple of regular lot").
    real_lot = real_lot_for_sym(sym)
    if real_lot:
        candidate = {**candidate, "lotSize": real_lot}

    from . import settings as _ls_size
    _fixed = int((await _ls_size.get(uid)).get("fixedLots") or 0)
    # Per-segment lot preference (2026-07-16) — the user picks the lot size for
    # each trade type (MCX / index option / stock option); it wins over the
    # sleeve's global fixedLots. Same preference the paper book uses.
    try:
        from app.services import segment_prefs as _segp
        _seg = _segp.classify(symbol=sym, exchange=exchange,
                              segment=candidate.get("segment") or "",
                              underlying=candidate.get("symbol") or "")
        _seg_lots = int((await _segp.resolve(uid, _seg)).get("lots") or 0)
        if _seg_lots > 0:
            _fixed = _seg_lots
    except Exception as e:  # noqa: BLE001 — never break a fire on a prefs read
        log.debug("segment_lots_skipped", err=str(e))
    # An explicit manual quantity wins over both the segment preference and the
    # sleeve's fixedLots — the user typed this number on the Signals page.
    if lots and int(lots) > 0:
        _fixed = int(lots)
    sizing = size_for_risk(candidate, per_trade_risk_inr, avl_funds, fixed_lots=_fixed)
    if not sizing.get("qty"):
        return {"ok": False, "reason": sizing.get("reason", "sizing produced 0 qty")}

    qty = int(sizing["qty"])
    side = _order_side(candidate)
    product = _product_for(exchange, itype)
    display = candidate.get("symbol") or sym

    # MCX options: (1) a MARKET buy pays the ASK on a thin far-OTM strike, which
    # can blow past funds ("Required margin exceeds available") — so use a LIMIT
    # a hair above LTP (defined, funded cost that still crosses to fill). (2) cap
    # to ONE lot, and slice to the freeze quantity, so a multi-lot order can't
    # trip the exchange qty limit (NATURALGAS 2500 did).
    order_type = "MKT"
    limit_price: float | None = None
    is_mcx = exchange == "MCX"
    if is_mcx:
        # MCX order qty is in LOTS, not units (NFO is units) — verified live
        # 2026-07-08 (a NATURALGAS 315CE qty=1 filled = 1 lot / 1250). Sending
        # units (1250) made the RMS read it as 1250 LOTS → quantity-limit reject.
        qty = max(1, int(sizing.get("lots") or 1))
        ltp = float(sizing.get("unitPrice") or 0)
        if ltp > 0:
            order_type = "L"
            limit_price = round(ltp * 1.05, 1)      # cross the spread, capped cost

    # HARD MARGIN GATE (user rule 2026-07-16) — prove the margin OURSELVES before
    # touching the production order API. estCostInr from size_for_risk is the
    # authoritative requirement (handles MCX lots vs NFO units uniformly). A
    # doomed order is never sent; we skip locally and log why.
    # Cost from the LIVE CHAIN, never the signal's estimate (2026-07-16). The
    # estimate runs 30-42% light on stock candidates (SUNPHARMA: says ₹13,672,
    # real ₹9,642) and up to 100x on MCX (lot falls back to 1) — so the gate was
    # clearing orders against a fictional price and the broker then rejected them
    # on the real one (CGPOWER 12:20:42: "Required margin exceeds available
    # margin"). That is exactly the production-API reject this rule exists to
    # prevent, so the number the gate trusts must be the tradable price.
    _need = float(sizing.get("estCostInr")
                  or (qty * float(limit_price or sizing.get("unitPrice") or 0)))
    if not live_config.DRY_RUN and sym:
        try:
            _ltp = float((await samco3.get_quote(sym)).get("ltp") or 0)
        except Exception:  # noqa: BLE001 — no quote ⇒ keep the estimate
            _ltp = 0.0
        if _ltp > 0:
            _units = units_for(sym, qty, exchange)
            _real = _ltp * _units
            if _real > _need * 1.02:
                log.info("live_cost_from_chain", uid=uid, sym=sym, display=display,
                         estimate=round(_need), real=round(_real),
                         msg="signal under-priced this contract — gating on the real cost")
            _need = max(_need, _real)
    # PER-SLOT BUDGET (user 2026-07-30: "get 2-3 open live positions at a time
    # rather than making 1 trade"). The mirror is reactive — it takes whichever
    # signal PAPER fired first, and on 2026-07-30 that was BANKNIFTY at ₹22,471
    # against a ₹23,387 account. It filled, left ₹916, and the next four mirrors
    # (FINNIFTY ₹20,283 / NIFTY ₹7,890 / SENSEX ₹7,770 / HINDALCO ₹13,538) were
    # all refused for margin. One expensive contract ate the whole day.
    #
    # The budget refuses any single order costing more than its fair share of
    # the remaining funds, so the account spreads across several cheaper
    # contracts instead of being consumed by the first one through the door.
    # Checked AFTER the real-chain price is resolved above, so it budgets on the
    # tradable cost rather than the signal's estimate.
    if slot_budget_inr and _need > slot_budget_inr:
        log.info("live_slot_budget_skip", uid=uid, sym=sym, display=display,
                 need=round(_need), budget=round(slot_budget_inr),
                 msg="too expensive for one slot — leaving room for other positions")
        return {"ok": False, "skipped": True, "reason": (
            f"₹{_need:,.0f} exceeds the ₹{slot_budget_inr:,.0f} per-position "
            f"budget — skipped so funds stay free for other trades")}
    if not live_config.DRY_RUN and _need > 0:
        _have = await available_margin(uid)
        if _need > _have:
            log.warning("live_margin_skip", uid=uid, sym=sym, display=display,
                        need=round(_need), have=round(_have),
                        msg="order NOT sent — margin proven insufficient locally")
            return {"ok": False, "skipped": True, "reason": (
                f"needs ₹{_need:,.0f} margin, only ₹{_have:,.0f} available — skipped "
                f"locally; production order API not called")}

    # Dry-run guard (env) — never silently send when the operator wants logs.
    if live_config.DRY_RUN:
        log.warning("LIVE_SLEEVE_DRYRUN", uid=uid, sym=sym, side=side,
                    qty=qty, product=product, order_type=order_type)
        result = {"ok": True, "ordNum": None, "status": "DRY_RUN",
                  "reason": "dry-run — logged, not sent", "raw": {"dryRun": True}}
    else:
        result = await _place_order_safe(
            sym=sym, qty=qty, side=side,
            order_type=order_type, product=product, price=limit_price)
        # Commit the margin the moment it's away — the broker's funds number lags,
        # so the NEXT order in this same sweep must see it as already spent.
        if result.get("ordNum"):
            _reserve_margin(uid, _need)

    result = {**result, "sizing": sizing, "side": side, "product": product}
    await book.record(uid, sym=sym, display=display, side=side, qty=qty,
                      product=product, order_type=order_type, price=limit_price or sizing.get("unitPrice"),
                      exchange=exchange, segment=candidate.get("segment"),
                      result=result, strategy=strategy)
    # Track the position so the exit monitor manages trailing SL / target.
    if result.get("ok"):
        # Cost basis = the ACTUAL fill, read back from the broker's order book.
        # The estimate is only a fallback: it drives SL/target/P&L, so a stale
        # estimate stops the trade at the wrong price (2026-07-16 SENSEX: est
        # 97.55 vs fill 95.00 ⇒ stop 2.7% early, loss booked ₹49 too big).
        entry_px = float(sizing.get("unitPrice") or limit_price or 0)
        _on = result.get("ordNum")
        if _on and not live_config.DRY_RUN:
            _fill = await fill_price_for(str(_on))
            if _fill and _fill > 0:
                if abs(_fill - entry_px) > 0.01:
                    log.info("live_entry_basis_from_fill", uid=uid, sym=sym,
                             estimate=entry_px, fill=_fill)
                entry_px = _fill
        # Do NOT store the signal's estimate-based SL/target. Leave them NULL so
        # exit_monitor + the dashboard compute SL/target from the user's Goal
        # settings (profile slPct/targetPct) off the ACTUAL FILL price (synced by
        # reconcile). User directive 2026-07-09: goal settings govern, fill-based.
        await book.record_position(
            uid, sym=sym, display=display, side=side, qty=qty, exchange=exchange,
            entry_price=entry_px, sl=None, target=None,
            trail_pct=float(candidate.get("trailPct") or 0.20),
            ord_num=result.get("ordNum"), why=_why_of(candidate),
            # WHICH generator + how convinced — the live book could not be split
            # per strategy before this (2026-08-10), so a losing generator could
            # not be identified on real money the way it can on paper.
            generator=candidate.get("generator"),
            conviction_pct=candidate.get("convictionPct"),
            # Keep the ORIGINAL evidence, not just the 500-char summary: the
            # news-driven report has to name the headline, source and score.
            drivers=candidate.get("drivers") if isinstance(candidate.get("drivers"), list) else None)
        # Real order fired → alert the operator's phone (skip dry-run/simulated).
        if result.get("ordNum"):
            try:
                from app.services import ops_alert
                ops_alert.alert_bg(
                    "live_order_fired", f"🟢 Live order — {display}",
                    f"{side} {qty} × {display} @ ₹{entry_px:.2f} (order {result.get('ordNum')})",
                    priority="high", tags="moneybag")
                # …and a banner on the operator's own Mac (2026-08-06). The
                # phone push depends on ntfy + the network; the machine running
                # the book is the one place a real-money fill can always be
                # announced. Detached Popen — adds no latency to the order.
                ops_alert.notify_real_trade(
                    side=side, symbol=display, qty=qty, price=entry_px, uid=uid,
                    reason=_why_of(candidate) or str(strategy or ""),
                    order_num=str(result.get("ordNum") or ""))
            except Exception:  # noqa: BLE001
                pass
    return result


async def _notify_approval(uid: str, candidate: dict[str, Any], token: str) -> None:
    """Push a Telegram message with tap-to-approve / tap-to-skip magic links."""
    import os
    from app.services import push
    from app.services.user_context import using_uid
    base = os.getenv("ITB_PUBLIC_URL", "http://127.0.0.1:3032").rstrip("/")
    disp = candidate.get("symbol") or candidate.get("optionSymbol") or "trade"
    side = _order_side(candidate)
    msg = (f"🔴 *LIVE trade needs approval*\n{disp} · {side}\n\n"
           f"✅ Approve: {base}/api/live-approve?token={token}&action=approve\n"
           f"✋ Skip: {base}/api/live-approve?token={token}&action=skip\n\n"
           f"Expires in 10 min. No order fires until you tap Approve.")
    with using_uid(uid):
        await push.notify({"event": "live_approval", "priority": 2,
                           "title": "🔴 Approve live trade?", "message": msg})


def _why_of(candidate: dict[str, Any]) -> str | None:
    """Human-readable rationale for a sleeve trade, from the signal's thesis /
    drivers — the 'WHY' surfaced beside the position in the portal."""
    why = candidate.get("thesis") or candidate.get("why")
    if not why:
        dr = candidate.get("drivers")
        if isinstance(dr, list) and dr:
            why = "; ".join((d.get("title") if isinstance(d, dict) else str(d)) or "" for d in dr[:3])
        elif isinstance(dr, str):
            why = dr
    if not why:
        conv = candidate.get("convictionPct") or candidate.get("conviction")
        why = f"Signal fired ({conv}% conviction)" if conv else "Auto-signal entry"
    return str(why)[:500]


async def _place_leg(uid: str, sym: str, side: str, qty: int, *,
                     exchange: str, strategy: str | None,
                     display: str | None) -> dict[str, Any]:
    """One spread leg as a real MKT order (options carry as Overnight). Logged."""
    if live_config.DRY_RUN:
        res = {"ok": True, "ordNum": None, "status": "DRY_RUN",
               "reason": "dry-run", "raw": {"dryRun": True}}
    else:
        res = await samco3.place_order(sym=sym, qty=qty, side=side,
                                       order_type="MKT", product="Overnight")
    await book.record(uid, sym=sym, display=display, side=side, qty=qty,
                      product="Overnight", order_type="MKT", price=None,
                      exchange=exchange, segment="FNO", result=res, strategy=strategy)
    return res


async def place_spread_live(uid: str, spread: dict[str, Any], paper_lots: int, *,
                            per_trade_risk_inr: float, avl_funds: float,
                            strategy: str | None = None) -> dict[str, Any]:
    """Place a credit spread for REAL, multi-leg, safely.

    Order of operations (so we are NEVER naked-short if a leg fails):
      1. Size lots down to the LIVE per-trade-risk cap + real funds.
      2. Place every LONG (BUY) wing first — the hedge.
      3. Then place every SHORT (SELL) leg.
      4. If any leg fails, square everything already placed (rollback) and bail.
    """
    # SEGMENT KILL SWITCH (2026-07-23): credit spreads are the INDEX segment —
    # real money must honour enableIndexOptions. mirror_spread's preflight doesn't
    # check segments, so gate here (same chokepoint fix as place_live).
    from . import settings as _lset
    if not bool((await _lset.get(uid)).get("enableIndexOptions")):
        log.warning("live_spread_segment_disabled_skip", uid=uid,
                    underlying=spread.get("underlying"), strategy=strategy)
        return {"ok": False, "skipped": True, "reason":
                "index options disabled for live (segment kill switch) — spread not sent"}
    from app.services.spread_broker import _normalize_legs
    legs = _normalize_legs(spread)
    if not legs:
        return {"ok": False, "reason": "spread has no legs"}

    # Prefer the CURRENT lot from ScripMaster over the spread's (possibly stale)
    # value — this is what Samco validates the order qty against.
    lot_size = real_index_lot(spread.get("underlying") or "") or int(
        spread.get("lot") or spread.get("lot_size")
        or (spread.get("legs", [{}])[0].get("lot") if spread.get("legs") else 0) or 0)
    if lot_size <= 0:
        return {"ok": False, "reason": "unknown lot size"}
    max_loss_per_lot = float(spread.get("max_loss") or 0)
    if max_loss_per_lot <= 0:
        return {"ok": False, "reason": "spread max_loss unknown — cannot risk-size"}

    # RISK is governed by the STOP, not the theoretical defined max-loss (the
    # sleeve exits at STOP_MULT× the credit long before max-loss). So size the
    # per-trade RISK cap against the stop distance — using the full max-loss was
    # ~2.4× too conservative and blocked every index spread. FUNDS/margin still
    # need the full defined risk (the broker blocks it), so that check stays on
    # max_loss. (Gaps past the SL are covered by funds, just a bigger-than-intended
    # loss — the accepted trade-off for sizing on the stop.)
    stop_mult = float(os.getenv("ITB_SPREAD_STOP_MULT", "2.0"))
    credit_per_lot = float(spread.get("credit") or 0) * lot_size
    sl_risk_per_lot = min(stop_mult * credit_per_lot, max_loss_per_lot) if credit_per_lot > 0 else max_loss_per_lot
    if sl_risk_per_lot <= 0:
        return {"ok": False, "reason": "cannot determine stop-based risk"}

    lots_risk = int(per_trade_risk_inr // sl_risk_per_lot)   # size by the STOP
    lots_funds = int(avl_funds // max_loss_per_lot)          # margin needs full defined risk
    # SL / defined-risk is the risk control: the rupee cap never blocks — floor to
    # the minimum 1 spread lot. But INTERNAL margin pre-check (user 2026-07-09): if
    # 1 lot's defined-risk margin exceeds available, Samco rejects it, so skip here
    # rather than fire a doomed basket at the production API.
    lots = max(1, min(int(paper_lots or 1), lots_risk, lots_funds))
    if max_loss_per_lot * lots > avl_funds:
        return {"ok": False, "reason": (
            f"needs ₹{max_loss_per_lot * lots:,.0f} margin > ₹{avl_funds:,.0f} "
            f"available — skipped internally (avoids a broker margin reject)")}

    qty = lot_size * lots
    disp = f"{spread.get('underlying')} {spread.get('type')}"

    def _log_book(result: dict[str, Any]) -> Any:
        return book.record(
            uid, sym=(legs[0].get("sym") or ""), display=disp, side="SPREAD",
            qty=qty, product="Overnight", order_type="MKT", price=None,
            exchange="NFO", segment="FNO", result=result, strategy=strategy)

    if live_config.DRY_RUN:
        log.warning("LIVE_SPREAD_DRYRUN", uid=uid, underlying=spread.get("underlying"),
                    lots=lots, qty=qty, legs=len(legs))
        r = {"ok": True, "ordNum": None, "status": "DRY_RUN",
             "reason": "dry-run — logged, not sent", "raw": {"dryRun": True}}
        await _log_book(r)
        return {"ok": True, "dryRun": True, "lots": lots, "qtyPerLeg": qty}

    # STRATEGY BASKET — one call creates the basket + adds all legs, TAGGED with
    # the spread type ("Bear Call Spread" …) so the exchange nets the legs and
    # charges SPREAD (defined-risk) margin (~₹8.5k), not naked (~₹1.7L). A plain
    # basket did NOT net; the strategy tag is what unlocks spread margin.
    strat = samco3._STRAT_NAME.get((spread.get("type") or "").lower())
    if not strat:
        r = {"ok": False, "reason": f"no strategy-basket mapping for '{spread.get('type')}'"}
        await _log_book(r)
        return r
    # Rich OSB legs (BUY/hedge first) built from ScripMaster + live LTP.
    osb_legs = [await build_osb_leg(lg["sym"], lg["action"], lots, lot_size)
                for lg in sorted(legs, key=lambda x: 0 if x["action"] == "BUY" else 1)]
    cs = await samco3.create_strategy_basket(strat, osb_legs, name="GB")
    b_id = cs.get("bId")
    if not b_id:
        r = {"ok": False, "reason": f"strategy basket create failed: "
             f"{cs.get('msg')} (cd {cs.get('cd')})", "raw": cs}
        await _log_book(r)
        return r

    # Spread-margin pre-check — refuse if the NETTED margin exceeds funds. This
    # is the guard that stopped broken orders; with the strategy tag finalMrg
    # should be the spread margin, comfortably under funds.
    marg = await samco3.basket_order_list(b_id)
    fnl = marg.get("finalMrg")
    if fnl is not None and fnl > avl_funds:
        await samco3.delete_basket(b_id)
        r = {"ok": False, "reason": f"spread margin ₹{fnl:,.0f} exceeds funds "
             f"₹{avl_funds:,.0f}", "raw": marg}
        await _log_book(r)
        return r

    ex = await samco3.execute_basket(b_id, "allatonce")
    result = {"ok": ex.get("ok"), "ordNum": b_id, "status": ex.get("msg"),
              "reason": ex.get("reason"), "raw": ex.get("raw")}
    await _log_book(result)
    if ex.get("ok"):
        log.warning("LIVE_SPREAD_PLACED", uid=uid, underlying=spread.get("underlying"),
                    type=spread.get("type"), lots=lots, basket=b_id, marginInr=fnl)
        return {"ok": True, "lots": lots, "qtyPerLeg": qty, "basketId": b_id,
                "marginInr": fnl, "estRiskInr": round(sl_risk_per_lot * lots),
                "estMaxLossInr": round(max_loss_per_lot * lots)}
    await samco3.delete_basket(b_id)
    return {"ok": False, "reason": ex.get("reason") or "basket execute failed"}
