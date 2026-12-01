"""
News specificity — does a candidate's news actually name the stock being traded?

WHY THIS EXISTS (2026-09-21)
----------------------------
The bounce book is sold as "agentic news", but on its own record the news is
almost never about the stock it trades. bounce-news, 01-Aug to 18-Sep, phantom-
price days (17/20/25-Aug) excluded, split by whether the trade's thesis names the
underlying:

    names the traded stock     166 trades   +₹41,977   62.7% win   R:R 0.91
    generic market headline  1,463 trades  −₹768,316   39.8% win   R:R 0.55

Only ~10% of trades carry news about the actual stock, and they are the
profitable ones. The other ~90% are technical bounce signals wearing a market-
wide headline ("Asian stocks edge lower", "Indices trade sideways"). That split
was measured with a cruder matcher than this one; this module is re-validated
against the same history before it gates anything (see the entry.py gate).

HOW IT MATCHES
--------------
News drivers carry only {title, source, score, published} — no symbol or entity
field — and the candidate's `symbol` is the NSE code (NESTLEIND), while headlines
use the company name ("Nestle India"). So, in order:

  1. ALIASES, when the underlying has an entry. These REPLACE the default rule
     rather than add to it, which is how short or ambiguous codes stay safe:
     OIL (Oil India) must not match "oil gains", IDEA must not match "the idea".
  2. Normalised containment for codes of 4+ characters: strip everything but
     A-Z0-9 from both sides and look for the code inside the headline. NSE codes
     are usually contractions of the name, so NESTLEIND is found in
     "NESTLEINDIASHARESSLIP…" and TATACHEM in "TATACHEMICALSINVESTORS…".
  3. Word-boundary match for shorter codes (ITC, DLF, PNB) — containment would
     find "LT" inside "RESULTS".

The alias map is meant to be iterated: when a genuinely specific headline is
refused, add its company name here rather than loosening the rule.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

MIN_CONTAIN_LEN = 4

# Company names that do not contract to their NSE code, and codes too short or
# too common to match on their own. An entry here is the COMPLETE rule for that
# underlying — include the bare code explicitly if it is safe to match.
ALIASES: dict[str, tuple[str, ...]] = {
    "NAUKRI": ("INFO EDGE", "NAUKRI"),
    "M&M": ("MAHINDRA & MAHINDRA", "MAHINDRA AND MAHINDRA", "M&M"),
    "BHARTIARTL": ("BHARTI AIRTEL", "AIRTEL"),
    "SBIN": ("STATE BANK", "SBI"),
    "KOTAKBANK": ("KOTAK",),
    "LT": ("LARSEN", "L&T"),
    "INFY": ("INFOSYS",),
    "HINDUNILVR": ("HINDUSTAN UNILEVER", "HUL"),
    "BAJFINANCE": ("BAJAJ FINANCE",),
    "BAJAJFINSV": ("BAJAJ FINSERV",),
    "ULTRACEMCO": ("ULTRATECH",),
    "VEDL": ("VEDANTA",),
    "IOC": ("INDIAN OIL",),
    "OIL": ("OIL INDIA",),
    "IDEA": ("VODAFONE IDEA",),
    "PIDILITIND": ("PIDILITE",),
    "RVNL": ("RAIL VIKAS", "RVNL"),
    "NYKAA": ("NYKAA", "FSN E-COMMERCE"),
    "TCS": ("TATA CONSULTANCY", "TCS"),
    "ITC": ("ITC",),
    "MCX": ("MULTI COMMODITY EXCHANGE", "MCX"),
    "HAL": ("HINDUSTAN AERONAUTICS", "HAL"),
    "BEL": ("BHARAT ELECTRONICS", "BEL"),
    "SAIL": ("STEEL AUTHORITY", "SAIL"),
    "BANKBARODA": ("BANK OF BARODA",),
    "FEDERALBNK": ("FEDERAL BANK",),
    "AUBANK": ("AU SMALL FINANCE", "AU BANK"),
    "ICICIGI": ("ICICI LOMBARD",),
    "ICICIPRULI": ("ICICI PRUDENTIAL",),
    "IEX": ("INDIAN ENERGY EXCHANGE", "IEX"),
}

_MONTH_TAIL = re.compile(r"(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d.*$")


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def _word(term: str, text_upper: str) -> bool:
    return re.search(r"(?<![A-Z0-9])" + re.escape(term.strip()) + r"(?![A-Z0-9])",
                     text_upper) is not None


def underlying_of(symbol: str) -> str:
    """'NESTLEINDSEP261300PE' or 'NESTLEIND' -> 'NESTLEIND'."""
    return _MONTH_TAIL.sub("", (symbol or "").upper().strip())


def names_underlying(symbol: str, texts: Iterable[Any]) -> bool:
    """True when any text names the underlying of `symbol`."""
    und = underlying_of(symbol)
    if not und:
        return False
    upper = [str(t).upper() for t in (texts or []) if t]
    if not upper:
        return False
    if und in ALIASES:
        return any(_word(a, u) for a in ALIASES[und] for u in upper)
    code = _norm(und)
    if len(code) >= MIN_CONTAIN_LEN:
        return any(code in _norm(u) for u in upper)
    return any(_word(und, u) for u in upper)


def candidate_texts(candidate: dict[str, Any]) -> list[str]:
    """Every piece of news text a candidate carries: driver headlines + thesis."""
    out = [d.get("title") for d in (candidate.get("drivers") or [])
           if isinstance(d, dict) and d.get("title")]
    if candidate.get("thesis"):
        out.append(candidate["thesis"])
    return out
