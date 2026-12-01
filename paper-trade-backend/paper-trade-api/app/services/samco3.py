"""Broker data + order layer — Samco Trade API (public, https://tradeapi.samco.in).

The function names are the ones the whole engine has always called
(get_quote, multi_quote, candles, get_option_chain, expiry_list, positions,
place_order …); behind them is the documented public Trade API. Contract
lookups (symbols, strikes, lots, expiries) are answered offline from the
broker's public ScripMaster, so they cost no API calls.

Sessions: bind one with set_session(uid, token) before calls — the token comes
from samco_auth.get_token_for(uid), which creates/refreshes it from the user's
connected Trade API key. One slot per asyncio task (context vars).
"""
from __future__ import annotations

import contextvars
import time as _time
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from config.config_context import config  # noqa: F401  (kept: callers patch config here in tests)
from app.services.tradeapi import client as _api
from app.services.tradeapi import mapping as _map
from app.services.tradeapi.client import TradeApiError
from app.services.tradeapi.instruments import INDEX, directory

log = structlog.get_logger("samco3")
IST = timezone(timedelta(hours=5, minutes=30))

# ── session slot ────────────────────────────────────────────────────────────
_session_uid_v: contextvars.ContextVar[str | None] = contextvars.ContextVar("s3_uid", default=None)
_session_id_v: contextvars.ContextVar[str | None] = contextvars.ContextVar("s3_sid", default=None)
_order_sid_v: contextvars.ContextVar[str | None] = contextvars.ContextVar("s3_osid", default=None)


def set_session(uid: str | None, session_id: str | None, order_session_id: str | None = None) -> None:
    _session_uid_v.set(uid)
    _session_id_v.set(session_id)
    _order_sid_v.set(order_session_id or session_id)


def current_session() -> tuple[str | None, str | None, str | None]:
    return _session_uid_v.get(), _session_id_v.get(), _order_sid_v.get()


def has_session() -> bool:
    return bool(_session_id_v.get())


def has_order_session() -> bool:
    """The Trade API uses one token for data and orders."""
    return bool(_session_id_v.get())


def _token() -> str:
    sid = _session_id_v.get()
    if not sid:
        raise RuntimeError("samco3 session not bound — call set_session(uid, sid) first")
    return sid


# ── 401 bookkeeping (kept: callers ask whether a token was just rejected) ───
_rejected: dict[str, float] = {}
QUARANTINE_S = 300.0


def recently_rejected(session_id: str | None, ms_key: str = "quote") -> bool:
    return bool(session_id) and (_time.time() - _rejected.get(session_id, 0)) < QUARANTINE_S


async def _call(method: str, path: str, category: str, **kw: Any) -> dict[str, Any]:
    tok = _token()
    if recently_rejected(tok):
        raise TradeApiError("session rejected recently — not re-sent (401 quarantine)", http=401, path=path)
    try:
        out = await _api.request(method, path, token=tok, category=category, **kw)
    except TradeApiError as e:
        if e.http == 401:
            _rejected[tok] = _time.time()
            uid = _session_uid_v.get()
            if uid:
                _api.invalidate(uid)
        raise
    _rejected.pop(tok, None)
    return out


def circuit_state() -> dict[str, Any]:
    return {"open": False, **_api.stats()}


def circuit_reset(why: str = "manual") -> dict[str, Any]:
    _rejected.clear()
    return {"ok": True, "why": why}


def rate_limiter_stats() -> dict[str, float | int]:
    return _api.stats()


def status() -> dict[str, Any]:
    return {"broker": "samco-tradeapi", "base": _api.BASE_URL, "bound": has_session(),
            **_api.stats()}


# ── caches ──────────────────────────────────────────────────────────────────
_quote_cache: dict = {}
_option_chain_cache: dict = {}
_candles_cache: dict = {}
_account_cache: dict = {}
_QUOTE_TTL_S = 5.0
_OPTION_CHAIN_TTL_S = 90.0      # option chain is 1 req/s per session
_CANDLES_TTL_S = 60.0
_ACCOUNT_TTL_S = 10.0


def _cache_get(store: dict, key):
    hit = store.get(key)
    if hit and hit[0] > _time.monotonic():
        return hit[1]
    return None


def _cache_put(store: dict, key, payload, ttl_s: float) -> None:
    store[key] = (_time.monotonic() + ttl_s, payload)


def invalidate_account_cache() -> None:
    _account_cache.clear()


# ── arya compatibility stubs (the self-hosted build never runs arya) ────────
async def _arya_feed_stale() -> bool:
    return True


async def _arya(fn_name: str, *args: Any) -> Any:
    return None


# ── instruments (offline, ScripMaster) ──────────────────────────────────────
def _resolve_equity_token(symbol: str) -> str | None:
    ins = directory().equity.get(("NSE", (symbol or "").strip().upper()))
    return ins.token if ins else None


async def _ensure_token(symbol_or_token: str) -> str | None:
    return directory().resolve(symbol_or_token)


async def resolve_option_token(legacy_option_symbol: str) -> str | None:
    return directory().resolve(legacy_option_symbol)


async def search_symbol(query: str, segment: str = "All") -> list[dict[str, Any]]:
    return directory().search(query)


async def expiry_list(symbol: str, exchange: str = "NFO",
                      instrument: str = "Index Option") -> dict[str, Any]:
    return {"expL": directory().expiry_list(symbol, exchange, instrument)}


def _samco_date_to_epoch(s: str) -> int | None:
    for fmt in ("%d%b%Y", "%d-%b-%Y", "%Y-%m-%d"):
        try:
            d = datetime.strptime(s.strip().upper() if "%b" in fmt else s.strip(), fmt)
            return int(d.replace(hour=12, tzinfo=timezone.utc).timestamp())
        except (ValueError, AttributeError):
            continue
    return None


# ── quotes ──────────────────────────────────────────────────────────────────
async def _fetch_quote(tok: str) -> dict[str, Any]:
    """One live API read, no cache."""
    if tok in INDEX:
        iname, root = INDEX[tok]
        out = _map.index_quote(await _call("GET", "/quote/indexQuote", "quote",
                                           params={"indexName": iname}), tok, root)
    else:
        ins = directory().get(tok)
        if not ins:
            return {}
        out = _map.quote(await _call("GET", "/quote/getQuote", "quote",
                                     params={"symbolName": ins.api_symbol, "exchange": ins.exchange}),
                         tok, ins)
    return out


async def get_quote(symbol_or_token: str) -> dict[str, Any]:
    tok = await _ensure_token(symbol_or_token)
    if not tok:
        return {}
    cached = _cache_get(_quote_cache, tok)
    if cached is not None:
        return cached
    out = await _fetch_quote(tok)
    if out.get("ltp", 0) > 0:
        _cache_put(_quote_cache, tok, out, _QUOTE_TTL_S)
    return out


async def broker_quote(symbol_or_token: str) -> dict[str, Any]:
    """Always a fresh broker read — the price-corroboration gate depends on it."""
    tok = await _ensure_token(symbol_or_token)
    return await _fetch_quote(tok) if tok else {}


async def get_market_data(symbol_or_token: str) -> dict[str, Any]:
    return await get_quote(symbol_or_token)


async def multi_quote(symbols: list[str]) -> list[dict[str, Any]]:
    """One POST per 50 instruments, grouped by exchange as the API wants."""
    d = directory()
    toks = [t for t in [d.resolve(s) for s in symbols or []] if t]
    out: list[dict[str, Any]] = []
    for i in range(0, len(toks), 50):
        body: dict[str, list[str]] = {}
        back: dict[tuple[str, str], str] = {}
        for t in toks[i:i + 50]:
            if t in INDEX:
                key, name = "INDEX", INDEX[t][0]
            else:
                ins = d.get(t)
                if not ins:
                    continue
                key, name = ins.exchange, ins.api_symbol
            body.setdefault(key, []).append(name)
            back[(key, name.upper())] = t
        if not body:
            continue
        resp = await _call("POST", "/quote/multiQuote", "quote", json=body)
        for r in _map.rows(resp, "multiQuotes"):
            ex = str(_map.first(r, "exchange", default="")).upper()
            for nm in (_map.first(r, "tradingSymbol"), _map.first(r, "symbolName"),
                       _map.first(r, "indexName")):
                t = back.get((ex, str(nm or "").upper())) or back.get(("INDEX", str(nm or "").upper()))
                if t:
                    q = _map.multi_quote_row(r, t)
                    out.append(q)
                    if q["ltp"] > 0:
                        _cache_put(_quote_cache, t, q, _QUOTE_TTL_S)
                    break
    return out


# ── option chain ────────────────────────────────────────────────────────────
async def get_option_chain(symbol: str, expiry: str, exchange: str = "NFO") -> dict[str, Any]:
    key = (symbol, expiry, exchange)
    cached = _cache_get(_option_chain_cache, key)
    if cached is not None:
        return cached
    ep = _samco_date_to_epoch(expiry)
    exp_iso = datetime.fromtimestamp(ep, timezone.utc).strftime("%Y-%m-%d") if ep else None
    params = {"searchSymbolName": symbol, "exchange": exchange}
    if exp_iso:
        params["expiryDate"] = exp_iso
    spot = 0.0
    root_tok = directory().resolve(symbol)
    if root_tok in INDEX:
        try:
            spot = float((await get_quote(root_tok)).get("ltp") or 0)
        except Exception:  # noqa: BLE001 — chain still useful without spot
            spot = 0.0
    resp = await _call("GET", "/option/optionChain", "option_chain", params=params)
    out = _map.option_chain(resp, directory(), exchange, spot_hint=spot)
    _cache_put(_option_chain_cache, key, out, _OPTION_CHAIN_TTL_S)
    return out


# ── candles ─────────────────────────────────────────────────────────────────
def _iso_to_ist_text(s: str, with_time: bool = True) -> str:
    """Engine passes IST wall-clock ISO strings ("2026-11-19T09:15:00.000Z")."""
    raw = (s or "").replace("Z", "").split(".")[0]
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        dt = datetime.now(IST).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%d %H:%M:%S" if with_time else "%Y-%m-%d")


_RES_MIN = {"1MIN": 1, "3MIN": 3, "5MIN": 5, "10MIN": 10, "15MIN": 15, "30MIN": 30, "60MIN": 60, "1H": 60}


async def candles(symbol_or_token: str, *, start_iso: str, end_iso: str,
                  resolution: str = "1MIN") -> list[dict[str, Any]]:
    """[{t (IST wall-clock ms), open, high, low, close, vol}] — same shape as before."""
    tok = await _ensure_token(symbol_or_token)
    if not tok:
        return []
    key = (tok, start_iso, end_iso, resolution)
    cached = _cache_get(_candles_cache, key)
    if cached is not None:
        return cached
    daily = resolution.upper() in ("1D", "D", "DAY", "1DAY")
    if tok in INDEX:
        params = {"indexName": INDEX[tok][0]}
        path = "/history/indexCandleData" if daily else "/intraday/indexCandleData"
    else:
        ins = directory().get(tok)
        if not ins:
            return []
        params = {"symbolName": ins.api_symbol, "exchange": ins.exchange}
        path = "/history/candleData" if daily else "/intraday/candleData"
    params["fromDate"] = _iso_to_ist_text(start_iso, with_time=not daily)
    params["toDate"] = _iso_to_ist_text(end_iso, with_time=not daily)
    if not daily and _RES_MIN.get(resolution.upper(), 1) != 1:
        params["interval"] = str(_RES_MIN.get(resolution.upper(), 1))
    bars = _map.candles(await _call("GET", path, "candles", params=params))
    _cache_put(_candles_cache, key, bars, _CANDLES_TTL_S)
    return bars


# ── account ─────────────────────────────────────────────────────────────────
async def account_summary(segment: str = "EQUITY") -> dict[str, Any]:
    ck = (_session_id_v.get(), "limits", segment)
    cached = _cache_get(_account_cache, ck)
    if cached is not None:
        return cached
    out = _map.limits(await _call("GET", "/limit/getLimits", "limits"), segment)
    _cache_put(_account_cache, ck, out, _ACCOUNT_TTL_S)
    return out


async def positions() -> dict[str, Any]:
    ck = (_session_id_v.get(), "positions", None)
    cached = _cache_get(_account_cache, ck)
    if cached is not None:
        return cached
    day = await _call("GET", "/position/getPositions", "positions", params={"positionType": "DAY"})
    try:
        net = await _call("GET", "/position/getPositions", "positions", params={"positionType": "NET"})
    except TradeApiError:
        net = None
    out = _map.positions(day, net, directory())
    _cache_put(_account_cache, ck, out, _ACCOUNT_TTL_S)
    return out


async def funds_pnl(segment: str = "EQUITY") -> dict[str, Any]:
    p = await positions()
    lim = await account_summary(segment)
    unreal = sum(x.get("pnl", 0.0) for x in p.get("positions") or [])
    return {"relPnL": p.get("dayRealised", 0.0), "unRelPnL": round(unreal, 2),
            "netCash": lim.get("netCash", 0.0)}


async def holdings() -> dict[str, Any]:
    return _map.holdings(await _call("GET", "/holding/getHoldings", "holdings"))


async def user_account_details() -> dict[str, Any]:
    uid = _session_uid_v.get()
    info = _api.session_info(uid) if uid else None
    return {"uid": uid, "accountId": (info or {}).get("accountID"),
            "name": (info or {}).get("accountName")}


# ── orders (REAL money — callers own every safety gate) ─────────────────────
_PRODUCT = {"MIS": "MIS", "INTRADAY": "MIS", "NRML": "NRML", "OVERNIGHT": "NRML",
            "CARRYFORWARD": "NRML", "CNC": "CNC", "DELIVERY": "CNC"}
_ORDER_EXCHANGE = {"MFO": "MCX"}        # MCX options are listed as MFO, ordered as MCX


async def place_order(*, sym: str, qty: int, side: str, order_type: str = "L",
                      product: str = "MIS", price: float | None = None,
                      trigger_price: float = 0, validity: str = "DAY", amo: bool = False,
                      **_ignored: Any) -> dict[str, Any]:
    """POST /order/placeOrder. `sym` is a contract id or engine symbol.
    Returns {ok, ordNum, status, reason, avgPrice, raw}. No retries: a timed-out
    order may still have reached the exchange — check the order book instead."""
    tok = await _ensure_token(sym)
    ins = directory().get(tok) if tok else None
    if not ins:
        return {"ok": False, "reason": f"unknown instrument {sym}", "raw": None}
    ot = (order_type or "L").upper()
    body = {
        "symbolName": ins.api_symbol,
        "exchange": _ORDER_EXCHANGE.get(ins.exchange, ins.exchange),
        "transactionType": (side or "").upper(),
        "orderType": {"LIMIT": "L", "MARKET": "MKT"}.get(ot, ot),
        "quantity": str(int(qty)),
        "orderValidity": (validity or "DAY").upper(),
        "productType": _PRODUCT.get((product or "MIS").upper(), "MIS"),
        "afterMarketOrderFlag": "YES" if amo else "NO",
    }
    if price is not None and body["orderType"] in ("L", "SL"):
        body["price"] = f"{float(price):.2f}"
    if trigger_price and body["orderType"] in ("SL", "SL-M"):
        body["triggerPrice"] = f"{float(trigger_price):.2f}"
    try:
        resp = await _call("POST", "/order/placeOrder", "order", json=body)
    except TradeApiError as e:
        return {"ok": False, "reason": str(e), "raw": {"http": e.http, "code": e.code}}
    invalidate_account_cache()
    return _map.order_result(resp)


async def cancel_order(order_number: str) -> dict[str, Any]:
    try:
        resp = await _call("DELETE", "/order/cancelOrder", "order",
                           params={"orderNumber": order_number})
        return {"ok": True, "raw": resp}
    except TradeApiError as e:
        return {"ok": False, "reason": str(e)}


async def order_status(order_number: str) -> dict[str, Any]:
    return await _call("GET", "/order/getOrderStatus", "order_status",
                       params={"orderNumber": order_number})


async def order_book(status_filter: str = "ALL") -> dict[str, Any]:
    return _map.order_book(await _call("GET", "/order/orderBook", "order_book"))


# ── not offered by the public Trade API ─────────────────────────────────────
def _unsupported(name: str):
    async def _f(*_a: Any, **_k: Any) -> Any:
        raise NotImplementedError(f"samco3.{name} is not available on the public Trade API")
    _f.__name__ = name
    return _f


for _n in ("generate_otp", "validate_otp", "login_with_password", "validate_session", "logout",
           "probe_order_auth", "create_basket", "create_strategy_basket", "basket_order_list",
           "add_basket_leg", "basket_margin", "execute_basket"):
    globals()[_n] = _unsupported(_n)


async def delete_basket(b_id: str) -> None:  # best-effort cleanup — a no-op here
    return None
