"""ScripMaster-backed instrument directory (offline).

The engine names contracts three ways and this module translates between them:

  * engine option symbols   NIFTY23NOV2625150PE (weekly: day present)
                            ASIANPAINTNOV262580PE (monthly: no day)
  * contract ids ("tokens") 42863_NFO, 586228_MFO, 2885_NSE; indices are
                            negative: -21 NIFTY 50, -101 SENSEX
  * Trade API identity      (tradingSymbol, exchange) for derivatives,
                            (name, exchange) for cash equity, indexName for indices

ScripMaster columns: exchange, exchangeSegment, symbolCode, tradingSymbol, name,
lastPrice, instrument, lotSize, strikePrice, expiryDate (dd/mm/yy), tickSize.
Indices are not in ScripMaster; they come from INDEX below (ids match the
Trade API's indexQuote listingId, e.g. SENSEX = -101).
"""
from __future__ import annotations

import csv
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import structlog

log = structlog.get_logger("tradeapi-instruments")

# token -> (Trade API indexName, engine root symbol)
INDEX: dict[str, tuple[str, str]] = {
    "-21": ("NIFTY 50", "NIFTY"),
    "-22": ("NIFTY BANK", "BANKNIFTY"),
    "-29": ("NIFTY FIN SERVICE", "FINNIFTY"),
    "-23": ("NIFTY MID SELECT", "MIDCPNIFTY"),
    "-101": ("SENSEX", "SENSEX"),
    "-102": ("BANKEX", "BANKEX"),
    "-26": ("INDIA VIX", "INDIAVIX"),
}
INDEX_BY_ROOT = {root: tok for tok, (_n, root) in INDEX.items()}
INDEX_BY_ROOT.update({"NIFTY 50": "-21", "NIFTY50": "-21", "NIFTY BANK": "-22",
                      "NIFTY FIN SERVICE": "-29", "INDIA VIX": "-26", "VIX": "-26"})

_OPT_SYM_RE = re.compile(r"^([A-Z&\-]+?)(\d{2})?([A-Z]{3})(\d{2}|\d{4})(\d+(?:\.\d+)?)(CE|PE)$")
_MON = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}
_OPT_INSTRUMENTS = {"OPTIDX", "OPTSTK", "OPTCOM", "IO", "SO", "OPTCUR", "OPTFUT"}
_FUT_INSTRUMENTS = {"FUTIDX", "FUTSTK", "FUTCOM", "IF", "SF", "FUTCUR"}
_DERIV_GROUP = {"NFO": "NFO", "BFO": "BFO", "MFO": "MFO", "MCX": "MFO", "CDS": "CDS"}


@dataclass(frozen=True)
class Instrument:
    token: str            # "42863_NFO"
    exchange: str         # NFO / BFO / MFO / NSE / BSE / CDS
    trading_symbol: str   # what the Trade API wants for derivatives
    name: str             # underlying / equity name
    instrument: str       # OPTIDX, OPTSTK, OPTCOM, IO, SO, FUTSTK, EQ, ...
    lot: int
    strike: float | None
    expiry: date | None
    opt: str | None       # CE / PE / None

    @property
    def is_option(self) -> bool:
        return self.opt is not None

    @property
    def api_symbol(self) -> str:
        """symbolName for the Trade API: name for cash equity, tradingSymbol otherwise."""
        return self.name if self.instrument == "EQ" else self.trading_symbol


def default_path() -> str:
    return os.getenv("ITB_SCRIPMASTER_PATH") or os.path.abspath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "..",
        "ScripMaster.csv"))


def _f(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _exp(s: str) -> date | None:
    for fmt in ("%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d", "%d%b%Y", "%d-%b-%Y"):
        try:
            return datetime.strptime((s or "").strip(), fmt).date()
        except ValueError:
            continue
    return None


class Directory:
    """Loaded once, reloaded when the file's mtime changes (daily refresh)."""

    def __init__(self, path: str | None = None):
        self.path = path or default_path()
        self._mtime = -1.0
        self.by_token: dict[str, Instrument] = {}
        self.by_tsym: dict[tuple[str, str], Instrument] = {}
        self.equity: dict[tuple[str, str], Instrument] = {}
        self.tsym_any: dict[str, Instrument] = {}
        self.options: dict[tuple[str, str, date, float, str], Instrument] = {}
        self.expiries: dict[tuple[str, str, str], list[date]] = {}

    # ── loading ────────────────────────────────────────────────────────────
    def _fresh(self) -> None:
        try:
            m = os.path.getmtime(self.path)
        except OSError:
            if self._mtime < 0:
                log.warning("scripmaster_missing", path=self.path)
                self._mtime = 0.0
            return
        if m != self._mtime:
            self.load_rows(self._read(self.path))
            self._mtime = m

    @staticmethod
    def _read(path: str):
        with open(path, newline="", encoding="utf-8", errors="ignore") as fh:
            yield from csv.DictReader(fh)

    def load_rows(self, rows) -> None:
        by_token, by_tsym, equity, options, tsym_any = {}, {}, {}, {}, {}
        exps: dict[tuple[str, str, str], set[date]] = {}
        for r in rows:
            exch = (r.get("exchange") or "").strip().upper()
            tok = (r.get("symbolCode") or "").strip()
            tsym = (r.get("tradingSymbol") or "").strip().upper()
            if not exch or not tok or not tsym:
                continue
            inst = (r.get("instrument") or "").strip().upper()
            opt = tsym[-2:] if inst in _OPT_INSTRUMENTS and tsym[-2:] in ("CE", "PE") else None
            ins = Instrument(
                token=tok, exchange=exch, trading_symbol=tsym,
                name=(r.get("name") or "").strip().upper(), instrument=inst,
                lot=int(_f(r.get("lotSize")) or 1),
                strike=_f(r.get("strikePrice")) if opt else None,
                expiry=_exp(r.get("expiryDate") or ""), opt=opt)
            by_token[tok] = ins
            by_tsym[(exch, tsym)] = ins
            tsym_any.setdefault(tsym, ins)
            if inst == "EQ":
                equity[(exch, ins.name)] = ins
            group = _DERIV_GROUP.get(exch)
            if opt and group and ins.expiry and ins.strike is not None:
                options[(group, ins.name, ins.expiry, round(ins.strike, 2), opt)] = ins
                kind = "Index Option" if inst in ("OPTIDX", "IO") else (
                    "Commodity Option" if inst == "OPTCOM" else "Stock Option")
                exps.setdefault((ins.name, group, kind), set()).add(ins.expiry)
            elif inst in _FUT_INSTRUMENTS and group and ins.expiry:
                kind = "Commodity Future" if inst == "FUTCOM" else "Future"
                exps.setdefault((ins.name, group, kind), set()).add(ins.expiry)
        self.by_token, self.by_tsym, self.equity, self.options = by_token, by_tsym, equity, options
        self.tsym_any = tsym_any
        self.expiries = {k: sorted(v) for k, v in exps.items()}
        log.info("scripmaster_loaded", instruments=len(by_token), options=len(options))

    # ── lookups ────────────────────────────────────────────────────────────
    def get(self, token: str) -> Instrument | None:
        self._fresh()
        return self.by_token.get(token)

    def resolve(self, symbol_or_token: str) -> str | None:
        """Any engine name for an instrument -> contract id (or index id)."""
        self._fresh()
        s = (symbol_or_token or "").strip().upper()
        if not s:
            return None
        if s.lstrip("-").isdigit() and s.startswith("-"):
            return s if s in INDEX else None
        if s in self.by_token:
            return s
        if s in INDEX_BY_ROOT:
            return INDEX_BY_ROOT[s]
        tok = self.option_token(s)
        if tok:
            return tok
        for exch in ("NSE", "BSE"):
            ins = self.equity.get((exch, s))
            if ins:
                return ins.token
        if s in self.tsym_any:
            return self.tsym_any[s].token
        base = s.split("-")[0]
        ins = self.equity.get(("NSE", base))
        return ins.token if ins else None

    def option_token(self, engine_symbol: str) -> str | None:
        """NIFTY23NOV2625150PE / ASIANPAINTNOV262580PE -> contract id."""
        m = _OPT_SYM_RE.match(engine_symbol)
        if not m:
            return None
        name, dd, mon, yy, strike_s, side = m.groups()
        if mon not in _MON:
            return None
        year = int(yy) if len(yy) == 4 else 2000 + int(yy)
        strike = round(float(strike_s), 2)
        groups = ("BFO",) if name in ("SENSEX", "BANKEX") else ("NFO", "MFO", "CDS")
        for g in groups:
            if dd:
                try:
                    exp = date(year, _MON[mon], int(dd))
                except ValueError:
                    return None
                ins = self.options.get((g, name, exp, strike, side))
                if ins:
                    return ins.token
            else:   # monthly: the latest expiry in that month for this contract
                cands = [k for k in self.options
                         if k[0] == g and k[1] == name and k[3] == strike and k[4] == side
                         and k[2].year == year and k[2].month == _MON[mon]]
                if cands:
                    return self.options[max(cands, key=lambda k: k[2])].token
        return None

    def expiry_list(self, name: str, exchange: str = "NFO",
                    instrument: str = "Index Option", today: date | None = None) -> list[str]:
        """Upcoming expiries as 23NOV2026 strings (the engine's format)."""
        self._fresh()
        g = _DERIV_GROUP.get(exchange.upper(), exchange.upper())
        today = today or date.today()
        exps = self.expiries.get((name.upper(), g, instrument)) or []
        return [e.strftime("%d%b%Y").upper() for e in exps if e >= today]

    def chain_rows(self, name: str, exchange: str, expiry: date) -> list[Instrument]:
        self._fresh()
        g = _DERIV_GROUP.get(exchange.upper(), exchange.upper())
        return [v for k, v in self.options.items() if k[0] == g and k[1] == name.upper()
                and k[2] == expiry]

    def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        """Indices, then cash equities, then futures — shaped like the old
        symbol search ({sn, sym, exc, tsym}) so callers' `sn` match still works."""
        self._fresh()
        q = (query or "").strip().upper()
        out: list[dict[str, Any]] = []
        for tok, (iname, root) in INDEX.items():
            if q in (root, iname):
                out.append({"sn": root, "sym": tok, "exc": "INDEX", "tsym": iname})
        for (exch, name), ins in self.equity.items():
            if name == q or ins.trading_symbol.startswith(q):
                out.append({"sn": name, "sym": ins.token, "exc": exch, "tsym": ins.trading_symbol})
        futs = sorted((v for v in self.by_token.values()
                       if v.instrument in _FUT_INSTRUMENTS and v.name == q and v.expiry),
                      key=lambda v: v.expiry)
        out += [{"sn": v.name, "sym": v.token, "exc": v.exchange, "tsym": v.trading_symbol}
                for v in futs[:3]]
        return out[:limit]


_DIR: Directory | None = None


def directory() -> Directory:
    global _DIR
    if _DIR is None:
        _DIR = Directory()
    return _DIR
