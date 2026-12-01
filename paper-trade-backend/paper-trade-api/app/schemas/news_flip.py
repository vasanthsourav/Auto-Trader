"""News-flip alert schemas — counter-direction news on open positions."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class NewsFlipConflict(BaseModel):
    """One news item that opposes the held option side."""

    title: str | None = None
    source: str | None = None
    score: float
    link: str | None = None
    published: str | None = None
    newsSide: Literal["CE", "PE"]


class NewsFlipAlert(BaseModel):
    """Per-position alert: counter-direction news detected on the underlying."""

    symbol: str  # option symbol (e.g. RELIANCEMAY26 3000 CE)
    underlying: str
    heldSide: Literal["CE", "PE"]
    qty: int | None = None
    unrealised: float | None = None
    severity: Literal["medium", "high"]
    conflicts: list[NewsFlipConflict]
    suggestion: str
    detectedAt: str
