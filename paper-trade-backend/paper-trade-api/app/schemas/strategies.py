"""Pydantic schemas for the strategies framework — BRD section 4.2."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


# ── Enums (string literals so they serialise cleanly to JSON) ──────────

StrategyType = Literal[
    "agentic",
    "template:ma_crossover",
    "template:rsi_mean_reversion",
    "template:opening_range_breakout",
    "template:bounce_news",     # the existing auto-trader, when migrated
    "template:iron_condor",
    "template:covered_call",
    "template:pairs_trading",
    "ai_generated",
    "manual",                   # ad-hoc trades not bound to rules
]

Segment = Literal["EQ", "FNO", "ETF", "MCX", "CDS"]
StrategyStatus = Literal["active", "paused", "stopped", "killed"]
AllocationMode = Literal["fixed_rupee", "percent", "equal_weight"]


# ── Strategy record ────────────────────────────────────────────────────


class Strategy(BaseModel):
    """A first-class strategy. The same shape used by API responses and
    the in-process service layer."""

    id: int
    user_id: int
    name: str
    description: str | None = None
    type: StrategyType
    segment: Segment
    status: StrategyStatus
    allocation_mode: AllocationMode
    allocation_value: float
    current_capital: float
    peak_capital: float
    realised_pnl: float
    unrealised_pnl: float
    max_drawdown_pct: float
    rules: dict[str, Any] = Field(default_factory=dict)
    rms_overrides: dict[str, Any] = Field(default_factory=dict)
    source_prompt: str | None = None
    llm_version: str | None = None
    created_at: datetime
    updated_at: datetime
    paused_at: datetime | None = None
    stopped_at: datetime | None = None


class StrategyCreate(BaseModel):
    """Payload for POST /api/strategies — name + rules + initial allocation."""

    name: str = Field(min_length=1, max_length=191)
    description: str | None = None
    type: StrategyType = "manual"
    segment: Segment = "FNO"
    allocation_mode: AllocationMode = "percent"
    allocation_value: float = 0.0
    rules: dict[str, Any] = Field(default_factory=dict)
    rms_overrides: dict[str, Any] = Field(default_factory=dict)
    source_prompt: str | None = None
    llm_version: str | None = None


class StrategyUpdate(BaseModel):
    """Patch payload — everything optional. Lifecycle transitions
    (active/paused/stopped) flow through the dedicated /lifecycle route,
    not through this generic patch."""

    name: str | None = None
    description: str | None = None
    allocation_mode: AllocationMode | None = None
    allocation_value: float | None = None
    rules: dict[str, Any] | None = None
    rms_overrides: dict[str, Any] | None = None


# ── Per-signal decision log ────────────────────────────────────────────


SignalDecision = Literal["fired", "skipped", "rejected", "pending_confirmation"]


class StrategySignalEntry(BaseModel):
    """One decision a strategy made about a signal. Powers the BRD's
    "skip reasons grouped by RMS rule" report (section 4.2.2)."""

    id: int
    strategy_id: int
    signal_id: int | None = None
    symbol: str
    side: str
    conviction_pct: float | None = None
    decision: SignalDecision
    reason_code: str | None = None
    reason_text: str | None = None
    resulting_trade_id: int | None = None
    fired_at: datetime
