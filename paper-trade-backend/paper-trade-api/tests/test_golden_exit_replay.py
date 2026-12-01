"""Golden-day replay: recorded price paths must keep producing the same exits.

If this fails, exit behaviour changed. If the change is intended, regenerate
the golden file deliberately and review the diff in the pull request:

    UPDATE_GOLDEN=1 python -m pytest tests/test_golden_exit_replay.py
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import pytest

from app.services import exit_experiment as X
from app.services import exit_replay, monitor

HERE = Path(__file__).parent
PATHS = json.loads((HERE / "fixtures" / "exit_paths.json").read_text())["paths"]
GOLDEN = HERE / "golden" / "exit_replay.json"
GENERATORS = ("bounce-news", "mcx-momentum", "index-intel")


@pytest.fixture
def pinned(monkeypatch):
    """Every setting that shapes an exit, pinned so the golden file never depends
    on whoever's settings.env is loaded."""
    monkeypatch.setattr(X, "active", lambda *a, **k: True)
    monkeypatch.setattr(X, "SL_PCT", 8.0)
    monkeypatch.setattr(X, "TARGET_PCT", 15.0)
    monkeypatch.setattr(X, "_PACKAGE_SL_BY_GEN", {"bounce-news": 5.0})
    monkeypatch.setattr(X, "_PACKAGE_EXEMPT_GENS", frozenset({"orb-equity"}))
    monkeypatch.setattr(X, "FIRST_TRIGGER_PCT", 13.0)
    monkeypatch.setattr(X, "RUNG_STEP_PCT", 5.0)
    monkeypatch.setattr(X, "FIRST_LOCK_PCT", 10.0)
    monkeypatch.setattr(X, "FIRST_TARGET_PCT", 25.0)
    monkeypatch.setattr(X, "PROVE_IT_ENABLED", True)
    monkeypatch.setattr(X, "PROVE_IT_ALL_GENS", False)
    monkeypatch.setattr(X, "PROVE_IT_GENS", GENERATORS)
    monkeypatch.setattr(X, "_prove_it_params", lambda gen: (30.0, 3.0, 2.0))
    monkeypatch.setattr(X, "_PROVE_IT_ARMED_AT", datetime(2000, 1, 1))
    monkeypatch.setattr(monitor, "PROP_LOCK_ACTIVATE_PCT", 3.0)
    monkeypatch.setattr(monitor, "PROP_LOCK_FRAC", 0.5)
    monkeypatch.setattr(monitor, "PROP_LOCK_GENS", frozenset({"mcx-momentum", "bounce-news"}))
    monkeypatch.setattr(monitor, "PROP_LOCK_EXEMPT_UIDS", frozenset())
    monkeypatch.setattr(monitor, "PROP_LOCK_EXEMPT_BY_GEN", {})
    monkeypatch.setattr(monitor, "GRACE_MIN", 0.0)
    monkeypatch.setattr(monitor, "GRACE_SL_PCT", 0.0)
    monkeypatch.setattr(monitor, "BREAKEVEN_TRIGGER_PCT", 0.12)
    monkeypatch.setattr(monitor, "BREAKEVEN_LOCK_PCT", 0.03)


def _run_all() -> dict:
    return {f"{name}/{gen}": exit_replay.replay(bars, generator=gen)
            for name, bars in sorted(PATHS.items()) for gen in GENERATORS}


def test_recorded_paths_keep_their_exits(pinned):
    got = _run_all()
    if os.getenv("UPDATE_GOLDEN") == "1" or not GOLDEN.exists():
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
        if os.getenv("UPDATE_GOLDEN") != "1":
            pytest.fail("golden file was missing and has been created — review and commit it")
        return
    want = json.loads(GOLDEN.read_text())
    diffs = {k: {"was": want.get(k), "now": got.get(k)} for k in sorted(set(want) | set(got))
             if want.get(k) != got.get(k)}
    assert not diffs, "exit behaviour changed:\n" + json.dumps(diffs, indent=1)


def test_replay_is_deterministic(pinned):
    assert _run_all() == _run_all()
