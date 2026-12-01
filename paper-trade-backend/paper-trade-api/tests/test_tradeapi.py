"""Samco Trade API layer — instruments, mapping, routing (no network)."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone

import pytest

from app.services import samco3
from app.services.tradeapi import client as api
from app.services.tradeapi import instruments as I
from app.services.tradeapi import mapping as M

SCRIP = [
    dict(exchange="NSE", symbolCode="2885_NSE", tradingSymbol="RELIANCE-EQ", name="RELIANCE",
         instrument="EQ", lotSize="1", strikePrice="", expiryDate=""),
    dict(exchange="NFO", symbolCode="42863_NFO", tradingSymbol="NIFTY08DEC2627400PE", name="NIFTY",
         instrument="OPTIDX", lotSize="65", strikePrice="27400.0000", expiryDate="08/12/26"),
    dict(exchange="NFO", symbolCode="42864_NFO", tradingSymbol="NIFTY08DEC2627400CE", name="NIFTY",
         instrument="OPTIDX", lotSize="65", strikePrice="27400.0000", expiryDate="08/12/26"),
    dict(exchange="NFO", symbolCode="80245_NFO", tradingSymbol="ASIANPAINT26DEC1720PE",
         name="ASIANPAINT", instrument="OPTSTK", lotSize="250", strikePrice="1720.0000",
         expiryDate="29/12/26"),
    dict(exchange="BFO", symbolCode="821827_BFO", tradingSymbol="SENSEX26D1082100PE", name="SENSEX",
         instrument="IO", lotSize="20", strikePrice="82100.00", expiryDate="10/12/26"),
    dict(exchange="MFO", symbolCode="586228_MFO", tradingSymbol="CRUDEOILM16DEC268550CE",
         name="CRUDEOILM", instrument="OPTCOM", lotSize="10", strikePrice="8550.0000",
         expiryDate="16/12/26"),
    dict(exchange="MFO", symbolCode="591000_MFO", tradingSymbol="CRUDEOILM19DEC26FUT",
         name="CRUDEOILM", instrument="FUTCOM", lotSize="10", strikePrice="-0.01",
         expiryDate="19/12/26"),
]


@pytest.fixture
def d(monkeypatch):
    dd = I.Directory(path="/nonexistent")
    dd.load_rows(SCRIP)
    dd._mtime = 1.0
    monkeypatch.setattr(dd, "_fresh", lambda: None)
    monkeypatch.setattr(I, "_DIR", dd)
    return dd


# ── instruments ─────────────────────────────────────────────────────────────
def test_engine_symbols_resolve_to_contract_ids(d):
    assert d.resolve("NIFTY08DEC2627400PE") == "42863_NFO"          # weekly (day present)
    assert d.resolve("ASIANPAINTDEC261720PE") == "80245_NFO"        # monthly (no day)
    assert d.resolve("SENSEX10DEC2682100PE") == "821827_BFO"        # BSE weekly code in tsym
    assert d.resolve("586228_MFO") == "586228_MFO"
    assert d.resolve("RELIANCE") == "2885_NSE"
    assert d.resolve("NIFTY") == "-21" and d.resolve("-101") == "-101"
    assert d.resolve("NIFTY08DEC2627500PE") is None                 # strike not listed


def test_api_symbol_is_name_for_equity_and_tradingsymbol_for_derivatives(d):
    assert d.get("2885_NSE").api_symbol == "RELIANCE"
    assert d.get("42863_NFO").api_symbol == "NIFTY08DEC2627400PE"


def test_expiry_list_in_engine_format(d):
    assert d.expiry_list("NIFTY", "NFO", "Index Option", today=date(2026, 12, 1)) == ["08DEC2026"]
    assert d.expiry_list("CRUDEOILM", "MCX", "Commodity Option", today=date(2026, 12, 1)) == ["16DEC2026"]


def test_search_keeps_the_sn_contract(d):
    hits = d.search("CRUDEOILM")
    assert hits and hits[0]["sym"] == "591000_MFO" and hits[0]["sn"] == "CRUDEOILM"


# ── mapping ─────────────────────────────────────────────────────────────────
def test_quote_reads_nested_and_flat_shapes(d):
    nested = {"status": "Success", "quoteDetails": {"lastTradedPrice": "123.45", "changeValue": "1.5",
              "changePercentage": "1.23", "highValue": "130", "lowValue": "120",
              "lastTradedTime": "01/12/2026 10:15:00"}}
    flat = {"status": "Success", "lastTradedPrice": 99, "changePercentage": 0.5}
    q1 = M.quote(nested, "42863_NFO", d.get("42863_NFO"))
    q2 = M.quote(flat, "42863_NFO", d.get("42863_NFO"))
    assert q1["ltp"] == 123.45 and q1["high"] == 130 and q1["lastTradedTime"] > 0
    assert q2["ltp"] == 99.0 and q2["changePct"] == 0.5


def test_option_chain_pivots_flat_rows_with_mixed_types(d):
    resp = {"optionChainDetails": [
        {"tradingSymbol": "NIFTY08DEC2627400PE", "strikePrice": "27400", "optionType": "PE",
         "lastTradedPrice": 52.55, "openInterest": 1312350, "spotPrice": "27380"},
        {"tradingSymbol": "NIFTY08DEC2627400CE", "strikePrice": "27400", "optionType": "CE",
         "lastTradedPrice": "40.1", "openInterest": "900000"}]}
    ch = M.option_chain(resp, d, "NFO")
    row = ch["strPr"][0]
    assert row["prc"] == 27400 and row["atm"] is True
    assert row["pe"]["sym"] == "42863_NFO" and row["pe"]["ltp"] == 52.55
    assert row["ce"]["sym"] == "42864_NFO" and row["ce"]["oi"] == 900000
    assert ch["pcr"] == pytest.approx(1312350 / 900000, rel=1e-3)


def test_candles_keep_the_ist_wallclock_convention():
    bars = M.candles({"intradayCandleData": [
        {"dateTime": "2026-12-01 09:16:00", "open": "1", "high": "2", "low": "0.5", "close": "1.5", "volume": "10"},
        {"dateTime": "2026-12-01 09:15:00", "open": "1", "high": "1", "low": "1", "close": "1", "volume": "5"}]})
    assert [b["close"] for b in bars] == [1.0, 1.5]                  # sorted by time
    assert datetime.fromtimestamp(bars[0]["t"] / 1000, timezone.utc).strftime("%H:%M") == "09:15"


def test_rejected_order_is_not_ok():
    r = M.order_result({"orderNumber": "123", "exchangeOrderStatus": "REJECTED",
                        "rejectionReason": "RMS: margin"})
    assert r["ok"] is False and r["reason"] == "RMS: margin"
    assert M.order_result({"orderNumber": "124", "exchangeOrderStatus": "COMPLETE"})["ok"] is True


def test_positions_split_open_and_squared_off(d):
    day = {"positionSummary": {"totalGainAndLossAmount": "500", "dayGainAndLossAmount": "300"},
           "positionDetails": [
               {"tradingSymbol": "NIFTY08DEC2627400PE", "exchange": "NFO", "netQuantity": "65",
                "averagePrice": "50", "lastTradedPrice": "55", "realizedGainAndLoss": "0",
                "unrealizedGainAndLoss": "325", "productCode": "MIS"},
               {"tradingSymbol": "RELIANCE-EQ", "exchange": "NSE", "netQuantity": "0",
                "realizedGainAndLoss": "-120", "productCode": "MIS"}]}
    p = M.positions(day, None, d)
    assert p["dayRealised"] == -120 and len(p["positions"]) == 1
    assert p["positions"][0]["sym"] == "42863_NFO" and p["positions"][0]["qty"] == 65


# ── routing through the facade ──────────────────────────────────────────────
@pytest.fixture
def calls(monkeypatch, d):
    seen = []

    async def fake(method, path, *, token, category, params=None, json=None):
        seen.append((method, path, params, json))
        if path == "/quote/indexQuote":
            return {"status": "Success", "indexDetails": [{"spotPrice": 26000, "change": 50}]}
        if path == "/quote/getQuote":
            return {"status": "Success", "quoteDetails": {"lastTradedPrice": "55"}}
        if path == "/order/placeOrder":
            return {"status": "Success", "orderNumber": "9", "exchangeOrderStatus": "PENDING"}
        return {"status": "Success"}

    monkeypatch.setattr(api, "request", fake)
    samco3._quote_cache.clear()
    samco3._rejected.clear()
    samco3.set_session("U1", "tok-1")
    return seen


def test_index_and_option_quotes_hit_the_right_endpoints(calls):
    assert asyncio.run(samco3.get_quote("-21"))["ltp"] == 26000
    assert calls[-1][1:3] == ("/quote/indexQuote", {"indexName": "NIFTY 50"})
    assert asyncio.run(samco3.get_quote("NIFTY08DEC2627400PE"))["ltp"] == 55
    assert calls[-1][1:3] == ("/quote/getQuote", {"symbolName": "NIFTY08DEC2627400PE", "exchange": "NFO"})


def test_mcx_order_body_uses_mcx_exchange_and_string_numbers(calls):
    r = asyncio.run(samco3.place_order(sym="586228_MFO", qty=10, side="BUY",
                                       order_type="L", price=178.8, product="NRML"))
    body = calls[-1][3]
    assert r["ok"] and r["ordNum"] == "9"
    assert body["exchange"] == "MCX" and body["symbolName"] == "CRUDEOILM16DEC268550CE"
    assert body["quantity"] == "10" and body["price"] == "178.80" and body["orderType"] == "L"
    assert body["productType"] == "NRML" and body["orderValidity"] == "DAY"


def test_a_401_quarantines_the_token_and_drops_the_session(monkeypatch, d):
    dropped = []

    async def unauthorized(*_a, **_k):
        raise api.TradeApiError("Unauthorized", http=401, path="/quote/getQuote")

    monkeypatch.setattr(api, "request", unauthorized)
    monkeypatch.setattr(api, "invalidate", lambda uid: dropped.append(uid))
    samco3._quote_cache.clear()
    samco3._rejected.clear()
    samco3.set_session("U1", "tok-dead")
    with pytest.raises(api.TradeApiError):
        asyncio.run(samco3.get_quote("NIFTY08DEC2627400PE"))
    assert dropped == ["U1"] and samco3.recently_rejected("tok-dead")


# ── client ──────────────────────────────────────────────────────────────────
def test_session_expires_before_eight_ist():
    from datetime import timedelta
    ist = api.IST
    before = datetime(2026, 12, 1, 7, 0, tzinfo=ist)
    after = datetime(2026, 12, 1, 9, 0, tzinfo=ist)
    assert api._expiry_after(before) == datetime(2026, 12, 1, 7, 55, tzinfo=ist)
    assert api._expiry_after(after) == datetime(2026, 12, 2, 7, 55, tzinfo=ist)
    assert api._expiry_after(after) - after < timedelta(hours=23)
