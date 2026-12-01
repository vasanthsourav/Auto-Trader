"""Every scheduled job must at least be able to START.

2026-08-20: `_job_live_exit_monitor` — the ONE-SECOND real-money stop loop —
raised `NameError: name 'asyncio' is not defined` on its first line of real
work, every second, for the whole session. scheduler.py had no module-level
`import asyncio`; the two other uses in the file each did a local
`import asyncio as _aio`, so the missing one was invisible until the
concurrency change added a bare `asyncio.gather`.

Nothing caught it because the failure is inside an APScheduler job: the
traceback goes to the scheduler's own logger, the job is marked failed, and the
next tick starts fresh. The visible symptoms were two things that look
unrelated to a stopped loop — no stop-loss was ever evaluated on real money,
and TCS26AUG2260PE showed 31.10 against a broker LTP of 8.60, because the same
loop publishes the broker snapshot the fast poll prices positions from.

These tests execute the job bodies with no users, which is enough to hit the
module-level names without placing an order or touching a broker.
"""
from __future__ import annotations

import ast
import io

import pytest

from app.services import scheduler


@pytest.mark.asyncio
async def test_live_exit_monitor_job_starts(monkeypatch):
    """With no users the job must complete quietly — not NameError."""
    async def _no_users():
        return []
    monkeypatch.setattr(scheduler.users_data, "list_users", _no_users)
    await scheduler._job_live_exit_monitor()   # must not raise


def test_every_bare_module_reference_in_scheduler_resolves():
    """Catch the whole class, not just this instance.

    Walks scheduler.py for `NAME.attr` uses at module scope and asserts each
    NAME is actually importable from the module — the check that would have
    failed on `asyncio.gather` the moment it was written.
    """
    src = io.open("app/services/scheduler.py", encoding="utf-8").read()
    tree = ast.parse(src)

    bound: set[str] = set(dir(scheduler)) | set(dir(__builtins__))
    # names bound anywhere in the file (locals, imports inside functions, args)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                bound.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bound.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            bound.add(node.name)
            for a in node.args.args + node.args.kwonlyargs:
                bound.add(a.arg)
            if node.args.vararg:
                bound.add(node.args.vararg.arg)
            if node.args.kwarg:
                bound.add(node.args.kwarg.arg)
        elif isinstance(node, ast.ClassDef):
            bound.add(node.name)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, (ast.comprehension,)):
            for t in ast.walk(node.target):
                if isinstance(t, ast.Name):
                    bound.add(t.id)

    unresolved = sorted({
        n.value.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
        and n.value.id not in bound
    })
    assert not unresolved, (
        f"scheduler.py uses these names with no binding anywhere: {unresolved} "
        "— each one is a NameError the moment that job fires")


def test_asyncio_is_imported_at_module_level():
    assert getattr(scheduler, "asyncio", None) is not None, (
        "the 1s real-money exit loop calls asyncio.gather directly")
