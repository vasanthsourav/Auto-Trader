"""Streaming replica — not available in this build (always disabled)."""
from __future__ import annotations

from typing import Any

ENABLED = False
STREAM_STALE_S = 0.0


def latest(token: str) -> float | None:
    return None


def stats() -> dict[str, Any]:
    return {"enabled": False, "running": False, "tokens": 0, "cached": 0,
            "connects": 0, "updates": 0, "errors": 0, "updatesPerSec": None,
            "connectedForS": None, "lastUpdateAgeS": None}


def subscribe(tokens: list[str], *, owner: str = "default") -> None:
    return None


async def start() -> None:
    return None


async def stop() -> None:
    return None
