"""Every exit label the engines can emit must be one closePosition accepts.

This list has now been the cause of the same outage three times. A new reason
is introduced in an exit loop, `ALLOWED_EXIT_REASONS` is not updated, and
closePosition raises on the exact code path that closes a position — so the
trade stays OPEN and the loop retries it every tick forever. DAY_PROFIT_LOCK
and MIS_CUTOFF_1515 were each found this way after the fact; LADDER_LOCK was
found on 2026-08-19 with ~20 positions stuck in the retry loop — 347 matched
stop_exit/exit_failed pairs in two minutes — one of them (NAUKRIAUG261360PE)
trading at 12.55 against a locked stop of 21.35.

Reading the labels out of the source is the point: this test cannot be
satisfied by remembering to update it, only by the two actually agreeing.
"""
from __future__ import annotations

import io
import re

from app.services.paper_broker import ALLOWED_EXIT_REASONS

# The engines that hand a reason to closePosition.
_ENGINES = ("app/services/monitor.py", "app/live_sleeve/trader.py")
# `reason = "X"` and `reason="X"` — how both loops assign it.
_PAT = re.compile(r'reason\s*=\s*"([A-Z][A-Z0-9_]{2,})"')


def _emitted() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in _ENGINES:
        src = io.open(path, encoding="utf-8").read()
        for label in _PAT.findall(src):
            found.setdefault(label, []).append(path)
    return found


def test_every_emitted_reason_is_accepted():
    missing = {lbl: files for lbl, files in _emitted().items()
               if lbl not in ALLOWED_EXIT_REASONS}
    assert not missing, (
        "these exit labels are emitted but would be REJECTED by "
        "closePosition, leaving the position open and retrying every tick: "
        + ", ".join(f"{k} ({', '.join(sorted(set(v)))})"
                    for k, v in sorted(missing.items())))


def test_the_engines_actually_emit_something():
    # Guards the regex: if the assignment style changes, the test above would
    # silently pass on an empty set and stop protecting anything.
    found = _emitted()
    assert len(found) >= 4, f"only found {sorted(found)} — the pattern has drifted"
    assert "SL_HIT" in found and "TRAIL_HIT" in found


def test_ladder_lock_specifically():
    assert "LADDER_LOCK" in ALLOWED_EXIT_REASONS
