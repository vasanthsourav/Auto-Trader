"""Per-job heartbeat for the scheduler.

A real-money exit loop once died on a NameError and looked exactly like an idle
loop: nothing in the logs said "this job has stopped running". Every scheduled
job now records when it last ran, whether that run raised, and how many runs the
scheduler had to skip, and anything failing or overdue is reported on
/api/health and /api/health/jobs.

  failing   the last run raised an exception
  overdue   the scheduler's next fire time is well in the past (the loop is
            stuck or the job is wedged)
  missed    runs skipped because the loop was too busy (misfire)
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import structlog

log = structlog.get_logger("job-health")

OVERDUE_GRACE_S = 180.0
_jobs: dict[str, dict[str, Any]] = {}
_sched = None


def _rec(job_id: str) -> dict[str, Any]:
    return _jobs.setdefault(job_id, {"runs": 0, "errors": 0, "missed": 0, "last_run": None,
                                     "last_ok": None, "last_error": None, "last_error_at": None,
                                     "failing": False})


def on_event(event: Any) -> None:
    """APScheduler listener for EXECUTED / ERROR / MISSED events."""
    from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_MISSED
    r = _rec(event.job_id)
    now = time.time()
    if event.code == EVENT_JOB_MISSED:
        r["missed"] += 1
        return
    r["runs"] += 1
    r["last_run"] = now
    if event.code == EVENT_JOB_ERROR:
        r["errors"] += 1
        r["failing"] = True
        r["last_error"] = f"{type(event.exception).__name__}: {event.exception}"[:300]
        r["last_error_at"] = now
        log.error("JOB_FAILED", job=event.job_id, err=r["last_error"], errors=r["errors"])
    elif event.code == EVENT_JOB_EXECUTED:
        if r["failing"]:
            log.warning("job_recovered", job=event.job_id)
        r["failing"] = False
        r["last_ok"] = now


def attach(scheduler: Any) -> None:
    from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_MISSED
    global _sched
    _sched = scheduler
    scheduler.add_listener(on_event, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR | EVENT_JOB_MISSED)


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


def snapshot(now: float | None = None) -> list[dict[str, Any]]:
    now = now or time.time()
    out = []
    jobs = _sched.get_jobs() if _sched is not None else []
    for j in jobs:
        r = _rec(j.id)
        nxt = j.next_run_time.timestamp() if getattr(j, "next_run_time", None) else None
        overdue_s = (now - nxt) if nxt and now - nxt > OVERDUE_GRACE_S else 0.0
        status = ("failing" if r["failing"] else "overdue" if overdue_s else
                  "ok" if r["runs"] else "waiting")
        out.append({"id": j.id, "status": status, "runs": r["runs"], "errors": r["errors"],
                    "missed": r["missed"], "lastRun": _iso(r["last_run"]), "lastOk": _iso(r["last_ok"]),
                    "lastError": r["last_error"], "nextRun": _iso(nxt),
                    "overdueS": round(overdue_s)})
    out.sort(key=lambda x: {"failing": 0, "overdue": 1, "waiting": 3, "ok": 4}.get(x["status"], 2))
    return out


def summary(now: float | None = None) -> dict[str, Any]:
    snap = snapshot(now)
    bad = [s["id"] for s in snap if s["status"] in ("failing", "overdue")]
    return {"jobs": len(snap), "failing": sum(s["status"] == "failing" for s in snap),
            "overdue": sum(s["status"] == "overdue" for s in snap),
            "missedRuns": sum(s["missed"] for s in snap), "attention": bad[:10]}
