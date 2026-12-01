"""Static fallback list of NSE F&O underlyings.

Used by ``instruments._fetch_underlyings`` when Samco's Trade API
(decommissioned 2026-05-12) can't supply the live list. Kept here so
the news-text matcher can identify stock candidates beyond the two
hard-coded indices.

When NSE adds / removes F&O stocks, refresh this list. The format is
``(symbol, display_name, is_index)``. ``is_index=True`` marks broad
benchmark indices that the option-chain helper resolves via
``_INDEX_TOKEN`` rather than equity-search.
"""

from __future__ import annotations

NSE_FNO_SEED: list[tuple[str, str, bool]] = [
    # ── Indices ──
    ("NIFTY",       "NIFTY 50",         True),
    ("BANKNIFTY",   "NIFTY BANK",       True),
    ("FINNIFTY",    "NIFTY FIN SERVICE", True),
    ("MIDCPNIFTY",  "NIFTY MIDCAP SELECT", True),
    ("SENSEX",      "BSE SENSEX",       True),

    # ── Banking / NBFC ──
    ("HDFCBANK",    "HDFC Bank",                  False),
    ("ICICIBANK",   "ICICI Bank",                 False),
    ("SBIN",        "State Bank of India",        False),
    ("AXISBANK",    "Axis Bank",                  False),
    ("KOTAKBANK",   "Kotak Mahindra Bank",        False),
    ("INDUSINDBK",  "IndusInd Bank",              False),
    ("FEDERALBNK",  "Federal Bank",               False),
    ("PNB",         "Punjab National Bank",       False),
    ("BANKBARODA",  "Bank of Baroda",             False),
    ("CANBK",       "Canara Bank",                False),
    ("AUBANK",      "AU Small Finance Bank",      False),
    ("IDFCFIRSTB",  "IDFC First Bank",            False),
    ("BANDHANBNK",  "Bandhan Bank",               False),
    ("RBLBANK",     "RBL Bank",                   False),
    ("BAJFINANCE", "Bajaj Finance",               False),
    ("BAJAJFINSV", "Bajaj Finserv",               False),
    ("SBILIFE",    "SBI Life Insurance",          False),
    ("HDFCLIFE",   "HDFC Life Insurance",         False),
    ("ICICIPRULI", "ICICI Prudential Life",       False),
    ("ICICIGI",    "ICICI Lombard General",       False),
    ("LICHSGFIN",  "LIC Housing Finance",         False),
    ("CHOLAFIN",   "Cholamandalam Investment",    False),
    ("MUTHOOTFIN", "Muthoot Finance",             False),
    ("MANAPPURAM", "Manappuram Finance",          False),
    ("PFC",        "Power Finance Corp",          False),
    ("RECLTD",     "REC Limited",                 False),
    ("PEL",        "Piramal Enterprises",         False),
    ("IRCTC",      "IRCTC",                       False),

    # ── IT ──
    ("INFY",       "Infosys",                     False),
    ("TCS",        "Tata Consultancy Services",   False),
    ("HCLTECH",    "HCL Technologies",            False),
    ("WIPRO",      "Wipro",                       False),
    ("TECHM",      "Tech Mahindra",               False),
    ("LTIM",       "LTIMindtree",                 False),
    ("COFORGE",    "Coforge",                     False),
    ("PERSISTENT", "Persistent Systems",          False),
    ("MPHASIS",    "Mphasis",                     False),
    ("OFSS",       "Oracle Financial Services",   False),

    # ── Auto ──
    ("MARUTI",     "Maruti Suzuki",               False),
    ("TATAMOTORS", "Tata Motors",                 False),
    ("M&M",        "Mahindra & Mahindra",         False),
    ("BAJAJ-AUTO", "Bajaj Auto",                  False),
    ("EICHERMOT",  "Eicher Motors",               False),
    ("HEROMOTOCO", "Hero MotoCorp",               False),
    ("TVSMOTOR",   "TVS Motor",                   False),
    ("ASHOKLEY",   "Ashok Leyland",               False),
    ("MOTHERSON",  "Samvardhana Motherson",       False),
    ("BOSCHLTD",   "Bosch",                       False),
    ("MRF",        "MRF",                         False),
    ("APOLLOTYRE", "Apollo Tyres",                False),
    ("BALKRISIND", "Balkrishna Industries",       False),

    # ── Energy / Oil / Gas ──
    ("RELIANCE",   "Reliance Industries",         False),
    ("ONGC",       "Oil & Natural Gas Corp",      False),
    ("IOC",        "Indian Oil Corp",             False),
    ("BPCL",       "Bharat Petroleum",            False),
    ("HINDPETRO",  "Hindustan Petroleum",         False),
    ("GAIL",       "GAIL India",                  False),
    ("PETRONET",   "Petronet LNG",                False),
    ("IGL",        "Indraprastha Gas",            False),
    ("MGL",        "Mahanagar Gas",               False),
    ("OIL",        "Oil India",                   False),

    # ── Power / Utilities ──
    ("NTPC",       "NTPC",                        False),
    ("POWERGRID",  "Power Grid Corp",             False),
    ("TATAPOWER",  "Tata Power",                  False),
    ("ADANIPOWER", "Adani Power",                 False),
    ("ADANIENT",   "Adani Enterprises",           False),
    ("ADANIGREEN", "Adani Green Energy",          False),
    ("ADANIPORTS", "Adani Ports & SEZ",           False),
    ("JSWENERGY",  "JSW Energy",                  False),
    ("NHPC",       "NHPC",                        False),
    ("SJVN",       "SJVN",                        False),
    ("TORNTPOWER", "Torrent Power",               False),

    # ── Metals & Mining ──
    ("TATASTEEL",  "Tata Steel",                  False),
    ("JSWSTEEL",   "JSW Steel",                   False),
    ("HINDALCO",   "Hindalco Industries",         False),
    ("VEDL",       "Vedanta",                     False),
    ("COALINDIA",  "Coal India",                  False),
    ("SAIL",       "Steel Authority of India",    False),
    ("NMDC",       "NMDC",                        False),
    ("JINDALSTEL", "Jindal Steel & Power",        False),
    ("NATIONALUM", "National Aluminium",          False),
    ("HINDCOPPER", "Hindustan Copper",            False),

    # ── FMCG / Consumer ──
    ("HINDUNILVR", "Hindustan Unilever",          False),
    ("ITC",        "ITC",                         False),
    ("NESTLEIND",  "Nestle India",                False),
    ("BRITANNIA",  "Britannia Industries",        False),
    ("DABUR",      "Dabur India",                 False),
    ("MARICO",     "Marico",                      False),
    ("COLPAL",     "Colgate-Palmolive India",     False),
    ("GODREJCP",   "Godrej Consumer Products",    False),
    ("TATACONSUM", "Tata Consumer Products",      False),
    ("UBL",        "United Breweries",            False),
    ("MCDOWELL-N", "United Spirits",              False),
    ("VBL",        "Varun Beverages",             False),

    # ── Pharma / Health ──
    ("SUNPHARMA",  "Sun Pharmaceutical",          False),
    ("DRREDDY",    "Dr Reddy's Laboratories",     False),
    ("CIPLA",      "Cipla",                       False),
    ("DIVISLAB",   "Divi's Laboratories",         False),
    ("LUPIN",      "Lupin",                       False),
    ("AUROPHARMA", "Aurobindo Pharma",            False),
    ("BIOCON",     "Biocon",                      False),
    ("APOLLOHOSP", "Apollo Hospitals",            False),
    ("ZYDUSLIFE",  "Zydus Lifesciences",          False),
    ("ALKEM",      "Alkem Laboratories",          False),
    ("TORNTPHARM", "Torrent Pharmaceuticals",     False),
    ("GLENMARK",   "Glenmark Pharmaceuticals",    False),
    ("LAURUSLABS", "Laurus Labs",                 False),
    ("ABBOTINDIA", "Abbott India",                False),

    # ── Cement ──
    ("ULTRACEMCO", "UltraTech Cement",            False),
    ("GRASIM",     "Grasim Industries",           False),
    ("SHREECEM",   "Shree Cement",                False),
    ("AMBUJACEM",  "Ambuja Cements",              False),
    ("ACC",        "ACC",                         False),
    ("RAMCOCEM",   "Ramco Cements",               False),
    ("DALBHARAT",  "Dalmia Bharat",               False),

    # ── Infra / Capital Goods ──
    ("LT",         "Larsen & Toubro",             False),
    ("BHEL",       "BHEL",                        False),
    ("SIEMENS",    "Siemens",                     False),
    ("ABB",        "ABB India",                   False),
    ("CUMMINSIND", "Cummins India",               False),
    ("BEL",        "Bharat Electronics",          False),
    ("HAL",        "Hindustan Aeronautics",       False),
    ("BHARATFORG", "Bharat Forge",                False),
    ("ASTRAL",     "Astral",                      False),
    ("CROMPTON",   "Crompton Greaves Consumer",   False),
    ("HAVELLS",    "Havells India",               False),
    ("VOLTAS",     "Voltas",                      False),
    ("POLYCAB",    "Polycab India",               False),
    ("KEI",        "KEI Industries",              False),
    ("CGPOWER",    "CG Power and Industrial",     False),

    # ── Chemicals ──
    ("UPL",        "UPL",                         False),
    ("PIIND",      "PI Industries",               False),
    ("SRF",        "SRF",                         False),
    ("DEEPAKNTR",  "Deepak Nitrite",              False),
    ("AARTIIND",   "Aarti Industries",            False),
    ("TATACHEM",   "Tata Chemicals",              False),
    ("PIDILITIND", "Pidilite Industries",         False),
    ("BERGEPAINT", "Berger Paints",               False),
    ("ASIANPAINT", "Asian Paints",                False),
    ("KANSAINER",  "Kansai Nerolac Paints",       False),
    ("ATUL",       "Atul",                        False),
    ("NAVINFLUOR", "Navin Fluorine",              False),

    # ── Real Estate ──
    ("DLF",        "DLF",                         False),
    ("OBEROIRLTY", "Oberoi Realty",               False),
    ("GODREJPROP", "Godrej Properties",           False),
    ("PRESTIGE",   "Prestige Estates Projects",   False),
    ("LODHA",      "Macrotech Developers",        False),
    ("BRIGADE",    "Brigade Enterprises",         False),

    # ── Telecom / Media ──
    ("BHARTIARTL", "Bharti Airtel",               False),
    ("IDEA",       "Vodafone Idea",               False),
    ("INDIANB",    "Indian Bank",                 False),
    ("ZEEL",       "Zee Entertainment",           False),
    ("SUNTV",      "Sun TV Network",              False),
    ("PVRINOX",    "PVR INOX",                    False),
    ("NETWORK18",  "Network18 Media",             False),
    ("NAUKRI",     "Info Edge",                   False),

    # ── Consumer Tech / Discretionary ──
    ("ZOMATO",     "Zomato",                      False),
    ("PAYTM",      "One 97 Communications",       False),
    ("NYKAA",      "FSN E-Commerce Ventures",     False),
    ("DELHIVERY",  "Delhivery",                   False),
    ("POLICYBZR",  "PB Fintech",                  False),
    ("DIXON",      "Dixon Technologies",          False),
    ("TITAN",      "Titan Company",               False),
    ("TRENT",      "Trent",                       False),
    ("PAGEIND",    "Page Industries",             False),
    ("JUBLFOOD",   "Jubilant FoodWorks",          False),
    ("DEVYANI",    "Devyani International",       False),
    ("INDIGO",     "InterGlobe Aviation",         False),

    # ── Misc large-caps in F&O ──
    ("WIPRO",       "Wipro",                       False),
    ("CONCOR",      "Container Corp of India",     False),
    ("GUJGASLTD",   "Gujarat Gas",                 False),
    ("PETRONET",    "Petronet LNG",                False),
    ("HDFCAMC",     "HDFC Asset Management",       False),
    ("MFSL",        "Max Financial Services",      False),
    ("MCX",         "Multi Commodity Exchange",    False),
    ("BSE",         "BSE",                         False),
    ("CDSL",        "CDSL",                        False),
    ("ANGELONE",    "Angel One",                   False),
    ("IEX",         "Indian Energy Exchange",      False),
    ("IRCTC",       "IRCTC",                       False),
    ("IRFC",        "Indian Railway Finance Corp", False),
    ("SHRIRAMFIN",  "Shriram Finance",             False),
    ("LICI",        "Life Insurance Corp",         False),
]


# ── Tiered universe (added 2026-06-01 to spread morning cron load) ────
# Tier-1 = top-50 high-liquidity / high-OI names + the five indices.
# These get the full 5-min bounce-detector scan during market hours.
# Tier-2 = everything else in NSE_FNO_SEED (164 names) — scanned every
# 15 min instead. Manual selection by sector representation × ADV; a
# data-driven ranking (volume / open-interest based) can replace this
# list later without touching the scheduler or scan_bounces caller.
NSE_FNO_TIER_1: set[str] = {
    # Indices (always tier-1)
    "NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX",
    # Banking / NBFC
    "HDFCBANK", "ICICIBANK", "SBIN", "AXISBANK", "KOTAKBANK",
    "INDUSINDBK", "BAJFINANCE", "BAJAJFINSV",
    # IT
    "TCS", "INFY", "HCLTECH", "WIPRO", "TECHM", "LTIM", "PERSISTENT",
    # Energy / O&G / Power
    "RELIANCE", "ONGC", "BPCL", "IOC", "GAIL", "POWERGRID", "NTPC", "TATAPOWER",
    # Auto / Auto-Parts
    "MARUTI", "TATAMOTORS", "M&M", "BAJAJ-AUTO", "HEROMOTOCO", "EICHERMOT",
    # Metals / Cement
    "TATASTEEL", "JSWSTEEL", "HINDALCO", "VEDL", "ULTRACEMCO", "GRASIM",
    # FMCG / Pharma
    "HINDUNILVR", "ITC", "NESTLEIND", "ASIANPAINT", "SUNPHARMA", "DRREDDY",
    "CIPLA", "DIVISLAB",
    # Telecom + others
    "BHARTIARTL", "LT", "TITAN", "ADANIENT", "ADANIPORTS", "DLF",
}


# ── Live universe from ScripMaster (2026-08-12) ───────────────────────
# The static seed above rotted: measured against the 12-Aug ScripMaster, 61
# tradable stock-option underlyings were missing (DMART, JIOFIN, YESBANK,
# SUZLON, SWIGGY, HYUNDAI, HINDZINC, SBICARD, …) — 29% of the F&O stock
# universe was never scanned — while 33 seed names no longer carry options at
# all (ACC, ABBOTINDIA, BERGEPAINT, …), wasting scan calls on contracts that
# cannot trade. ScripMaster is already refreshed every morning by pre-open
# prep and is the authority for lots and order resolution, so the scan
# universe now derives from it too and self-heals as NSE adds/removes names.
# The seed remains the FALLBACK (file missing/unreadable) and the source of
# display names for the news matcher.

_INDEX_SYMS: set[str] = {sym for (sym, _, is_idx) in NSE_FNO_SEED if is_idx}
_scrip_stocks_cache: dict[str, object] = {"at": 0.0, "stocks": None}


def _scripmaster_path() -> str:
    """Same resolution as live_sleeve/execute._load_scrip — env override, else
    the repo-root ScripMaster.csv the pre-open prep refreshes."""
    import os
    env = os.getenv("ITB_SCRIPMASTER_PATH")
    if env:
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.abspath(os.path.join(here, "..", "..", "..", "..", "ScripMaster.csv"))


def scrip_stock_option_underlyings() -> set[str] | None:
    """Every NFO OPTSTK underlying in the current ScripMaster, cached 1h.
    None (→ callers fall back to the static seed) when the file is missing,
    unreadable, or implausibly small — a truncated download must not silently
    shrink the scan universe to nothing."""
    import csv
    import time
    now = time.time()
    cached = _scrip_stocks_cache["stocks"]
    if cached is not None and now - float(_scrip_stocks_cache["at"]) < 3600:
        return cached  # type: ignore[return-value]
    try:
        stocks: set[str] = set()
        with open(_scripmaster_path(), newline="") as fh:
            for row in csv.DictReader(fh):
                if ((row.get("exchange") or "").strip().upper() == "NFO"
                        and (row.get("instrument") or "").strip().upper() == "OPTSTK"):
                    und = (row.get("name") or "").strip().upper()
                    if und:
                        stocks.add(und)
        if len(stocks) < 100:      # NSE F&O has run 150-220 names for years
            return None
        _scrip_stocks_cache.update(at=now, stocks=stocks)
        return stocks
    except Exception:  # noqa: BLE001 — fall back to the seed, never raise
        return None


def tier_1_symbols() -> list[str]:
    live = scrip_stock_option_underlyings()
    if live is None:
        return sorted(NSE_FNO_TIER_1)
    # Indices are OPTIDX, not OPTSTK — they must survive the intersection.
    return sorted(s for s in NSE_FNO_TIER_1 if s in live or s in _INDEX_SYMS)


def tier_2_symbols() -> list[str]:
    live = scrip_stock_option_underlyings()
    if live is None:
        return [sym for (sym, _, _) in NSE_FNO_SEED if sym not in NSE_FNO_TIER_1]
    return sorted(live - NSE_FNO_TIER_1)

