"""Trade API responses -> the engine's long-standing shapes. ONE place.

The docs contradict themselves in places (quote fields nested under
`quoteDetails` vs top-level; numbers as strings vs numbers; array names that
differ by endpoint). Every tolerance lives here, so a shape surprise found
against the live API is a one-file fix.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .instruments import Directory, Instrument


def num(v: Any, default: float = 0.0) -> float:
    try:
        return float(str(v).replace(",", "")) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def first(d: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ""):
            return d[k]
    return default


def rows(resp: dict[str, Any], *keys: str) -> list[dict[str, Any]]:
    for k in keys:
        v = (resp or {}).get(k)
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            return [v]
    return []


_TS_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S",
               "%d %b %Y, %I:%M:%S %p", "%d/%m/%y %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d",
               "%d-%m-%Y", "%d/%m/%Y")


def ist_wallclock_ms(s: Any) -> int:
    """IST wall-clock text -> epoch ms *as if UTC*. This is the convention the
    engine's candle consumers were built on (the old chart API labelled IST
    times with a 'Z'), so a 09:15 IST bar keeps reading back as 09:15."""
    if isinstance(s, (int, float)):
        return int(s if s > 1e11 else s * 1000)
    txt = str(s or "").strip().replace("Z", "")
    for fmt in _TS_FORMATS:
        try:
            return int(datetime.strptime(txt, fmt).replace(tzinfo=timezone.utc).timestamp() * 1000)
        except ValueError:
            continue
    return 0


def ist_text_to_epoch_s(s: Any) -> float:
    """IST wall-clock text -> real epoch seconds (for freshness checks)."""
    ms = ist_wallclock_ms(s)
    return (ms / 1000.0) - 19800 if ms else 0.0


# ── quotes ──────────────────────────────────────────────────────────────────
def quote(resp: dict[str, Any], token: str, ins: Instrument | None) -> dict[str, Any]:
    q = resp.get("quoteDetails") if isinstance(resp.get("quoteDetails"), dict) else resp
    ltp = num(first(q, "lastTradedPrice", "ltp"))
    return {
        "symbol": first(q, "tradingSymbol", "symbolName", default=ins.trading_symbol if ins else token),
        "token": token,
        "exchange": first(q, "exchange", default=ins.exchange if ins else None),
        "ltp": ltp,
        "change": num(first(q, "changeValue", "change")),
        "changePct": num(first(q, "changePercentage", "changePercent")),
        "prevClose": num(first(q, "previousClose")),
        "open": num(first(q, "openValue", "open")),
        "high": num(first(q, "highValue", "high")),
        "low": num(first(q, "lowValue", "low")),
        "volume": num(first(q, "totalTradedVolume", "totalTradeVolume")),
        "oi": num(first(q, "openInterest")),
        "lastTradedTime": ist_text_to_epoch_s(first(q, "lastTradedTime", "lastTradeTime")),
        "source": "tradeapi",
    }


def index_quote(resp: dict[str, Any], token: str, root: str) -> dict[str, Any]:
    r = (rows(resp, "indexDetails") or [{}])[0]
    ltp = num(first(r, "spotPrice", "lastTradedPrice"))
    chg = num(first(r, "change", "changeValue"))
    return {
        "symbol": root, "token": token, "exchange": "INDEX", "ltp": ltp,
        "change": chg, "changePct": num(first(r, "changePercentage")),
        "prevClose": num(first(r, "closeValue")) or (ltp - chg if ltp else 0.0),
        "open": num(first(r, "openValue")), "high": num(first(r, "highValue")),
        "low": num(first(r, "lowValue")), "volume": num(first(r, "totalTradedVolume")),
        "lastTradedTime": ist_text_to_epoch_s(first(r, "lastTradedTime")),
        "source": "tradeapi",
    }


def multi_quote_row(r: dict[str, Any], token: str) -> dict[str, Any]:
    return {
        "symbol": first(r, "tradingSymbol", "symbolName"), "token": token,
        "exchange": first(r, "exchange"),
        "ltp": num(first(r, "lastTradePrice", "lastTradedPrice", "spotPrice")),
        "change": num(first(r, "change", "changeValue")),
        "changePct": num(first(r, "changePercent", "changePercentage")),
        "prevClose": num(first(r, "previousClose", "close")),
        "open": num(first(r, "open")), "high": num(first(r, "high")), "low": num(first(r, "low")),
        "volume": num(first(r, "totalTradeVolume")), "oi": num(first(r, "openInterest")),
        "source": "tradeapi",
    }


# ── option chain ────────────────────────────────────────────────────────────
def option_chain(resp: dict[str, Any], d: Directory, exchange: str,
                 spot_hint: float = 0.0) -> dict[str, Any]:
    """Flat optionChainDetails rows -> {strPr:[{prc, atm, ce:{…}, pe:{…}}], pcr, mCoi, mPoi}."""
    by_strike: dict[float, dict[str, Any]] = {}
    spot = spot_hint
    ce_oi = pe_oi = 0.0
    for r in rows(resp, "optionChainDetails"):
        k = round(num(first(r, "strikePrice")), 2)
        side = str(first(r, "optionType", default="")).upper()
        if side not in ("CE", "PE"):
            continue
        tsym = str(first(r, "tradingSymbol", default="")).upper()
        sym = first(r, "symbol")
        if not sym:
            ins = d.by_tsym.get((exchange.upper(), tsym)) or d.tsym_any.get(tsym)
            sym = ins.token if ins else tsym
        oi = num(first(r, "openInterest"))
        leg = {"sym": sym, "tsym": tsym, "ltp": num(first(r, "lastTradedPrice")), "oi": oi,
               "iv": num(first(r, "impliedVolatility")), "vol": num(first(r, "volume")),
               "delta": num(first(r, "delta"))}
        row = by_strike.setdefault(k, {"prc": k, "atm": False})
        row["ce" if side == "CE" else "pe"] = leg
        spot = spot or num(first(r, "spotPrice"))
        if side == "CE":
            ce_oi += oi
        else:
            pe_oi += oi
    strikes = sorted(by_strike)
    if strikes and spot:
        atm = min(strikes, key=lambda s: abs(s - spot))
        by_strike[atm]["atm"] = True
    max_ce = max(strikes, key=lambda s: (by_strike[s].get("ce") or {}).get("oi", 0), default=None)
    max_pe = max(strikes, key=lambda s: (by_strike[s].get("pe") or {}).get("oi", 0), default=None)
    return {"strPr": [by_strike[s] for s in strikes], "spot": spot,
            "pcr": round(pe_oi / ce_oi, 3) if ce_oi else None,
            "mCoi": max_ce, "mPoi": max_pe}


# ── candles ─────────────────────────────────────────────────────────────────
def candles(resp: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for b in rows(resp, "intradayCandleData", "indexIntraDayCandleData",
                  "historicalCandleData", "indexCandleData"):
        out.append({"t": ist_wallclock_ms(first(b, "dateTime", "date")),
                    "open": num(b.get("open")), "high": num(b.get("high")),
                    "low": num(b.get("low")), "close": num(first(b, "close", "ltp")),
                    "vol": num(b.get("volume"))})
    out.sort(key=lambda x: x["t"])
    return out


# ── account ─────────────────────────────────────────────────────────────────
def limits(resp: dict[str, Any], segment: str = "EQUITY") -> dict[str, Any]:
    """getLimits -> the old account_summary keys (avlToTrade, cashBal, utilised…)."""
    blk = resp.get("commodityLimit" if segment.upper() == "COMMODITY" else "equityLimit") or {}
    avl = num(first(blk, "netAvailableMargin", "grossAvailableMargin"))
    return {"avlToTrade": avl, "netCash": avl, "cashBal": num(blk.get("notionalCash")),
            "ldgBal": num(blk.get("grossAvailableMargin")), "utilised": num(blk.get("marginUsed")),
            "tot": num(blk.get("grossAvailableMargin")), "pldgAmt": num(blk.get("collateralMarginAgainstShares")),
            "payInToday": num(blk.get("payInToday"))}


def positions(day: dict[str, Any], net: dict[str, Any] | None, d: Directory) -> dict[str, Any]:
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    day_realised = 0.0
    for p in rows(day, "positionDetails") + rows(net or {}, "positionDetails"):
        tsym = str(first(p, "tradingSymbol", default="")).upper()
        exch = str(first(p, "exchange", default="")).upper()
        key = (exch, tsym, str(first(p, "productCode", default="")))
        if key in seen:
            continue
        qty = int(num(first(p, "netQuantity", "calculatedNetQuantity")))
        realised = num(p.get("realizedGainAndLoss"))
        unreal = num(p.get("unrealizedGainAndLoss"))
        if qty == 0:
            day_realised += realised
            seen[key] = {}
            continue
        ins = d.by_tsym.get((exch, tsym)) or d.tsym_any.get(tsym)
        seen[key] = {
            "sym": ins.token if ins else tsym, "display": tsym, "qty": qty,
            "avgPrice": num(first(p, "averagePrice", "averageBuyPrice")),
            "ltp": num(p.get("lastTradedPrice")), "pnl": realised + unreal,
            "dayPnl": realised + unreal, "product": first(p, "productCode"),
            "side": "BUY" if qty > 0 else "SELL", "exchange": exch,
        }
    summ = (day or {}).get("positionSummary") or {}
    return {"totPnL": num(summ.get("totalGainAndLossAmount")),
            "daysPnL": num(summ.get("dayGainAndLossAmount")),
            "dayRealised": round(day_realised, 2),
            "positions": [v for v in seen.values() if v]}


def holdings(resp: dict[str, Any]) -> dict[str, Any]:
    out = []
    for h in rows(resp, "holdingDetails"):
        qty = int(num(first(h, "holdingsQuantity", "calculatedNetQuantity")))
        if qty == 0:
            continue
        out.append({"symbol": first(h, "tradingSymbol"), "sym": first(h, "tradingSymbol"),
                    "isin": first(h, "isin"), "qty": qty,
                    "avgPrice": round(num(h.get("averagePrice")), 2),
                    "ltp": round(num(h.get("lastTradedPrice")), 2),
                    "pnl": round(num(h.get("totalGainAndLoss")), 2), "dayPnl": 0.0,
                    "curVal": round(num(h.get("holdingsValue")), 2),
                    "invVal": round(num(h.get("averagePrice")) * qty, 2)})
    s = (resp or {}).get("holdingSummary") or {}
    return {"holdings": out, "invVal": sum(x["invVal"] for x in out),
            "curVal": num(s.get("portfolioValue")) or sum(x["curVal"] for x in out),
            "totPnL": num(s.get("totalGainAndLossAmount"))}


# ── orders ──────────────────────────────────────────────────────────────────
def order_result(resp: dict[str, Any]) -> dict[str, Any]:
    det = resp.get("orderDetails") or {}
    status = str(first(resp, "exchangeOrderStatus", default=first(det, "orderStatus", default="")))
    rejected = status.upper() == "REJECTED"
    return {"ok": bool(first(resp, "orderNumber", "ordernumber")) and not rejected,
            "ordNum": first(resp, "orderNumber", "ordernumber"),
            "status": status, "reason": first(resp, "rejectionReason", "statusMessage") if rejected else None,
            "avgPrice": num(first(det, "avgExecutionPrice", "filledPrice")) or None,
            "raw": resp}


def order_book(resp: dict[str, Any]) -> dict[str, Any]:
    """Kept in the old envelope so existing readers keep working."""
    lst = [{"ordNum": first(o, "orderNumber"), "symOrdId": first(o, "symbol"),
            "tsym": first(o, "tradingSymbol"), "tranTyp": first(o, "transactionType"),
            "ordSts": first(o, "orderStatus", "status"), "tQty": first(o, "totalQuantity", "quantity"),
            "flPrc": first(o, "averagePrice", "fillPrice"), "prdTyp": first(o, "productCode"),
            "ordTyp": first(o, "orderType"), "excSeg": first(o, "exchange"),
            "prc": first(o, "orderPrice"), "ordT": first(o, "orderTime"),
            "rjctRsn": first(o, "rejectionReason")}
           for o in rows(resp, "orderBookDetails")]
    return {"cd": "0", "msg": resp.get("statusMessage"), "res": {"orderBookList": lst}}
