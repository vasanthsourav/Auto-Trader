"""Shared value types passed between orchestration roles.

These are thin, explicit hand-off contracts — each role consumes one and
produces the next, so the coordinator can sequence them and the mode flag
(paper | live) routes execution/book without either side knowing the other.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any


class Mode(str, Enum):
    PAPER = "paper"
    LIVE = "live"


@dataclass(slots=True)
class Ctx:
    """Everything a role needs about *who* and *under what conditions*."""
    uid: str
    mode: Mode = Mode.PAPER
    regime: str | None = None          # trending / choppy / hostile ...
    window: str | None = None          # open / lunch / power-hour / pre-close
    at_iso: str | None = None          # decision timestamp (passed in, not clocked)

    @property
    def is_live(self) -> bool:
        return self.mode is Mode.LIVE


@dataclass(slots=True)
class Proposal:
    """What the Analyst emits — one tradeable idea (single leg or spread)."""
    symbol: str                        # underlying (NIFTY / NATURALGAS ...)
    side: str                          # CE / PE  (or bull_put / bear_call for spreads)
    segment: str                       # EQUITY / INDEX / MCX ...
    kind: str = "option"               # option | spread
    option_symbol: str | None = None   # resolved contract (<token>_<exch>)
    strike: float | None = None
    expiry_iso: str | None = None
    premium: float | None = None       # entry est.
    lot_size: int | None = None
    sl: float | None = None
    target: float | None = None
    trail_pct: float | None = None
    conviction: float | None = None    # 0-100 score from signals
    thesis: str = ""                   # drivers / rationale
    raw: dict[str, Any] = field(default_factory=dict)   # original candidate/spread

    def to_candidate(self) -> dict[str, Any]:
        """Back to the dict shape execute.place_live / place_order expect."""
        c = dict(self.raw)
        c.setdefault("symbol", self.symbol)
        c.setdefault("side", self.side)
        c.setdefault("segment", self.segment)
        c.setdefault("optionSymbol", self.option_symbol)
        c.setdefault("premium", self.premium)
        c.setdefault("lotSize", self.lot_size)
        return c


@dataclass(slots=True)
class Verdict:
    """Judge / Guardian output — take it, size it, or kill it."""
    take: bool
    size_mult: float = 1.0             # 0..1 downsize (0 ⇒ effectively skip)
    reason: str = ""
    source: str = ""                   # judge | guardian | ledger

    @staticmethod
    def block(reason: str, source: str = "") -> "Verdict":
        return Verdict(take=False, size_mult=0.0, reason=reason, source=source)


@dataclass(slots=True)
class ExecResult:
    ok: bool
    mode: Mode
    order_num: str | None = None
    fill_price: float | None = None
    qty: int | None = None
    reason: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Lesson:
    """Learner output — a diagnosed, structured takeaway from a closed trade.
    The `pattern` + `conditions` are what the Mistake Ledger matches on so the
    same setup can be recognised and vetoed/downsized before it recurs."""
    kind: str                          # loss | win | scratch
    pattern: str                       # short stable key, e.g. "mcx_gap_down_tight_sl"
    conditions: dict[str, Any]         # {segment, underlying, side, regime, window}
    action: str                        # avoid | downsize | widen_sl | widen_target | none
    lesson: str                        # human-readable
    severity: int = 1                  # 1..3 (drives downsize strength / veto)
    param_hint: dict[str, Any] | None = None   # optional tuned-param nudge for the Adapter

    def dict(self) -> dict[str, Any]:
        return asdict(self)
