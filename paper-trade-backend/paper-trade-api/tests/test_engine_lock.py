"""One engine per database (engine_lock)."""
from __future__ import annotations

import asyncio

import pytest

from app.services import engine_lock as L


class _Res:
    def __init__(self, v):
        self.v = v

    def scalar(self):
        return self.v


class FakeMySQL:
    """A named lock shared by every connection, like MySQL's GET_LOCK."""

    def __init__(self):
        self.owner = None
        self.next_id = 1

    def connect(self):
        db = self

        class Conn:
            def __init__(self):
                self.id = db.next_id
                db.next_id += 1
                self.closed = False

            async def execute(self, sql, params):
                s = str(sql)
                if "GET_LOCK" in s:
                    if db.owner in (None, self.id):
                        db.owner = self.id
                        return _Res(1)
                    return _Res(0)
                if "IS_USED_LOCK" in s:
                    return _Res(1 if db.owner == self.id else 0)
                raise AssertionError(s)

            async def close(self):
                self.closed = True
                if db.owner == self.id:
                    db.owner = None

        async def _c():
            return Conn()
        return _c


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(L, "CHECK_S", 0.01)
    L._state.update(role="starting", conn=None, task=None)


def test_first_process_runs_the_engine(monkeypatch):
    db = FakeMySQL()
    monkeypatch.setattr(L, "_connect", db.connect())
    started = []

    async def go():
        ok = await L.run_engine_when_holder(lambda: started.append(1), on_lost=lambda: None)
        L._state["task"].cancel()
        return ok
    assert asyncio.run(go()) is True
    assert started == [1] and L.status()["role"] == "holder"


def test_second_process_stands_by_and_takes_over_when_the_first_dies(monkeypatch):
    db = FakeMySQL()
    holder_conn = asyncio.run(db.connect()())
    asyncio.run(holder_conn.execute("SELECT GET_LOCK(:n, 0)", {}))     # another engine holds it
    monkeypatch.setattr(L, "_connect", db.connect())
    started = []

    async def go():
        ok = await L.run_engine_when_holder(lambda: started.append(1), on_lost=lambda: None)
        assert ok is False and L.status()["role"] == "standby" and started == []
        await asyncio.sleep(0.03)
        assert started == []                                   # still held elsewhere
        await holder_conn.close()                              # the other engine dies
        for _ in range(50):
            await asyncio.sleep(0.01)
            if started:
                break
        L._state["task"].cancel()
    asyncio.run(go())
    assert started == [1] and L.status()["role"] == "holder"


def test_holder_that_loses_the_lock_stops(monkeypatch):
    db = FakeMySQL()
    monkeypatch.setattr(L, "_connect", db.connect())
    lost = []

    async def go():
        await L.run_engine_when_holder(lambda: None, on_lost=lambda: lost.append(1))
        db.owner = None                                        # e.g. the DB restarted
        for _ in range(50):
            await asyncio.sleep(0.01)
            if lost:
                break
    asyncio.run(go())
    assert lost == [1] and L.status()["role"] == "lost"


def test_db_down_at_boot_means_standby_not_crash(monkeypatch):
    async def boom():
        raise ConnectionError("db not ready")
    monkeypatch.setattr(L, "_connect", boom)

    async def go():
        ok = await L.run_engine_when_holder(lambda: None, on_lost=lambda: None)
        L._state["task"].cancel()
        return ok
    assert asyncio.run(go()) is False and L.status()["role"] == "standby"
