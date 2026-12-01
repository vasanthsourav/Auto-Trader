"""Scheduled jobs report failures and overdue runs instead of dying silently."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.services import job_health as J


def setup_function(_f):
    J._jobs.clear()
    J._sched = None


def test_a_failing_job_is_reported_and_recovery_clears_it():
    state = {"fail": True}

    async def flaky():
        if state["fail"]:
            raise NameError("name 'stop_price' is not defined")

    async def fine():
        return None

    async def go():
        s = AsyncIOScheduler()
        J.attach(s)
        s.add_job(flaky, "interval", seconds=0.05, id="exit_loop")
        s.add_job(fine, "interval", seconds=0.05, id="news")
        s.start()
        await asyncio.sleep(0.2)
        snap1 = {x["id"]: x for x in J.snapshot()}
        state["fail"] = False
        await asyncio.sleep(0.2)
        snap2 = {x["id"]: x for x in J.snapshot()}
        s.shutdown(wait=False)
        return snap1, snap2
    snap1, snap2 = asyncio.run(go())
    assert snap1["exit_loop"]["status"] == "failing"
    assert "stop_price" in snap1["exit_loop"]["lastError"]
    assert snap1["news"]["status"] == "ok"
    assert snap2["exit_loop"]["status"] == "ok" and snap2["exit_loop"]["errors"] >= 1


def test_a_job_whose_next_run_is_long_past_is_overdue():
    past = datetime.now(timezone.utc) - timedelta(minutes=10)
    J._sched = SimpleNamespace(get_jobs=lambda: [SimpleNamespace(id="eod_squareoff", next_run_time=past)])
    s = J.summary()
    assert s["overdue"] == 1 and s["attention"] == ["eod_squareoff"]


def test_missed_runs_are_counted():
    from apscheduler.events import EVENT_JOB_MISSED
    J.on_event(SimpleNamespace(code=EVENT_JOB_MISSED, job_id="mis_cutoff"))
    J.on_event(SimpleNamespace(code=EVENT_JOB_MISSED, job_id="mis_cutoff"))
    J._sched = SimpleNamespace(get_jobs=lambda: [SimpleNamespace(
        id="mis_cutoff", next_run_time=datetime.now(timezone.utc) + timedelta(hours=1))])
    assert J.snapshot(time.time())[0]["missed"] == 2 and J.summary()["missedRuns"] == 2
