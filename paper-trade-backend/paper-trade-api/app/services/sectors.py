"""Symbol → sector map for RMS exposure limits (BRD 4.5.2).

Phase 1 uses a hand-curated seed of NIFTY 50 constituents grouped into
NSE GICS-style sector buckets. Symbols outside this map trip an
``advisory_pass`` in RMS step 5 — present but not enforced — so the
chain doesn't false-reject small-cap names while we lack a feed.

Phase 2: load from a dedicated ``instruments_sectors`` table refreshed
nightly from a vendor (Samco doesn't expose sector classification on
the quote endpoint). Hook is ``lookup_sector`` — swap the body, keep
the signature.
"""

from __future__ import annotations


_NIFTY50_SECTORS: dict[str, str] = {
    # IT
    "TCS": "IT",
    "INFY": "IT",
    "WIPRO": "IT",
    "HCLTECH": "IT",
    "TECHM": "IT",
    "LTIM": "IT",
    # Banking & Financial Services
    "HDFCBANK": "Banks",
    "ICICIBANK": "Banks",
    "KOTAKBANK": "Banks",
    "SBIN": "Banks",
    "AXISBANK": "Banks",
    "INDUSINDBK": "Banks",
    "BAJFINANCE": "NBFC",
    "BAJAJFINSV": "NBFC",
    "HDFCLIFE": "Insurance",
    "SBILIFE": "Insurance",
    # Oil & Gas, Energy
    "RELIANCE": "Energy",
    "ONGC": "Energy",
    "BPCL": "Energy",
    "COALINDIA": "Energy",
    "NTPC": "Power",
    "POWERGRID": "Power",
    "TATAPOWER": "Power",
    # Auto
    "MARUTI": "Auto",
    "TATAMOTORS": "Auto",
    "M&M": "Auto",
    "BAJAJ-AUTO": "Auto",
    "HEROMOTOCO": "Auto",
    "EICHERMOT": "Auto",
    # Metals
    "TATASTEEL": "Metals",
    "JSWSTEEL": "Metals",
    "HINDALCO": "Metals",
    # FMCG
    "HINDUNILVR": "FMCG",
    "ITC": "FMCG",
    "NESTLEIND": "FMCG",
    "BRITANNIA": "FMCG",
    "TATACONSUM": "FMCG",
    # Pharma
    "SUNPHARMA": "Pharma",
    "DRREDDY": "Pharma",
    "CIPLA": "Pharma",
    "DIVISLAB": "Pharma",
    "APOLLOHOSP": "Healthcare",
    # Cement
    "ULTRACEMCO": "Cement",
    "GRASIM": "Cement",
    "SHREECEM": "Cement",
    # Telecom & Consumer Services
    "BHARTIARTL": "Telecom",
    "ASIANPAINT": "Consumer",
    "TITAN": "Consumer",
    # Conglomerate / Diversified
    "LT": "Capital Goods",
    "ADANIPORTS": "Infrastructure",
    "ADANIENT": "Diversified",
    # Indices (treated as their own bucket for F&O exposure rolling).
    "NIFTY": "Index",
    "BANKNIFTY": "Index",
    "FINNIFTY": "Index",
    "MIDCPNIFTY": "Index",
    "SENSEX": "Index",
}


def lookup_sector(symbol: str) -> str | None:
    """Return the sector for ``symbol``, or ``None`` when unknown.

    Strips common option/future suffixes so ``RELIANCE25MAY1400CE``
    still resolves to ``Energy``. Option/future strings vary by source;
    this is best-effort.
    """
    if not symbol:
        return None
    s = symbol.strip().upper()
    if s in _NIFTY50_SECTORS:
        return _NIFTY50_SECTORS[s]
    # Strip everything from the first digit onwards (option/fut suffix).
    base = ""
    for ch in s:
        if ch.isdigit():
            break
        base += ch
    return _NIFTY50_SECTORS.get(base)
