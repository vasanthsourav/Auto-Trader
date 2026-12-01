"""One trading engine per database.

Two copies of the engine once ran the same paper book for a week, each
placing entries and exits on the same rows. The monitor and scheduler now start
only in the process that holds a MySQL named lock, taken on a connection kept
open for the life of the process (MySQL frees a named lock when its connection
closes, so a crashed holder releases it automatically).

  * holder   — runs the engine; checks every 30 s that it still owns the lock.
               If it ever does not (DB restart, dropped connection), it exits so
               the supervisor / Docker restarts it cleanly: two engines must
               never overlap, and a restart is the simplest way to guarantee it.
  * standby  — a second copy keeps serving the API and retries every 30 s; it
               starts the engine only once the holder is gone.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any, Awaitable, Callable

import structlog
from sqlalchemy import text

log = structlog.get_logger("engine-lock")

LOCK_NAME = os.getenv("ITB_ENGINE_LOCK_NAME", "greenbook_engine")
CHECK_S = float(os.getenv("ITB_ENGINE_LOCK_CHECK_S", "30"))

_state: dict[str, Any] = {"role": "starting", "conn": None, "task": None}


def status() -> dict[str, Any]:
    return {"role": _state["role"], "lock": LOCK_NAME}


async def _connect():
    from app.database.client import get_engine
    return await get_engine().connect()


async def _scalar(conn, sql: str) -> Any:
    r = await conn.execute(text(sql), {"n": LOCK_NAME})
    return r.scalar()


async def try_acquire(connect: Callable[[], Awaitable[Any]] | None = None) -> bool:
    """Take the lock without waiting. Keeps the connection open on success."""
    conn = await (connect or _connect)()
    try:
        got = await _scalar(conn, "SELECT GET_LOCK(:n, 0)")
    except Exception:
        await conn.close()
        raise
    if got == 1:
        _state["conn"] = conn
        return True
    await conn.close()
    return False


async def still_held() -> bool:
    conn = _state["conn"]
    if conn is None:
        return False
    try:
        return await _scalar(conn, "SELECT IS_USED_LOCK(:n) = CONNECTION_ID()") == 1
    except Exception as e:  # noqa: BLE001 — a dead connection means the lock is gone
        log.error("engine_lock_check_failed", err=str(e)[:160])
        return False


async def _watch_holder(on_lost: Callable[[], None]) -> None:
    while True:
        await asyncio.sleep(CHECK_S)
        if not await still_held():
            log.critical("ENGINE_LOCK_LOST", lock=LOCK_NAME,
                         detail="another engine may take over; exiting so this one restarts clean")
            _state["role"] = "lost"
            on_lost()
            return


async def _wait_as_standby(start_engine: Callable[[], None], on_lost: Callable[[], None]) -> None:
    while True:
        await asyncio.sleep(CHECK_S)
        try:
            if await try_acquire():
                _state["role"] = "holder"
                log.warning("ENGINE_LOCK_ACQUIRED_FROM_STANDBY", lock=LOCK_NAME)
                start_engine()
                await _watch_holder(on_lost)
                return
        except Exception as e:  # noqa: BLE001 — DB briefly unreachable: keep waiting
            log.warning("engine_lock_standby_retry_failed", err=str(e)[:160])


def _exit_process() -> None:
    os._exit(3)


async def run_engine_when_holder(start_engine: Callable[[], None],
                                 on_lost: Callable[[], None] = _exit_process) -> bool:
    """Start the engine now if this process gets the lock; otherwise stand by.
    Returns True when the engine was started immediately."""
    try:
        got = await try_acquire()
    except Exception as e:  # noqa: BLE001 — DB not up yet: stand by and retry
        log.error("engine_lock_unavailable", err=str(e)[:160])
        got = False
    loop = asyncio.get_event_loop()
    if got:
        _state["role"] = "holder"
        log.info("engine_lock_acquired", lock=LOCK_NAME)
        start_engine()
        _state["task"] = loop.create_task(_watch_holder(on_lost))
        return True
    _state["role"] = "standby"
    log.error("ENGINE_LOCK_HELD_ELSEWHERE", lock=LOCK_NAME,
              detail="another engine runs against this database; this process serves "
                     "the API only and will take over if that one stops")
    _state["task"] = loop.create_task(_wait_as_standby(start_engine, on_lost))
    return False
