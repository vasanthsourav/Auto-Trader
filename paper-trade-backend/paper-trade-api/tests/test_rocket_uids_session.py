"""The bound Samco session must be the account callers name (2026-11-17).

samco3.set_session writes ONE task-local slot. _rocket_uids used to leave the
LAST account bound; with AB10003's login dead, every rocket scan and CAS tick on
the 17-Nov NIFTY expiry failed 401 under `using_uid(uids[0])`.
"""
from __future__ import annotations

import asyncio

from app.services import samco3
from app.services import scheduler as S


def test_first_account_session_is_left_bound(monkeypatch):
    async def users():
        return ["AB10001", "AB10002", "AB10003"]

    async def onboarded(_uid):
        return True

    async def ensure(uid):
        samco3.set_session(uid, f"sid-{uid}")
        return True

    monkeypatch.setattr(S.users_data, "list_users", users)
    monkeypatch.setattr(S.users_data, "is_onboarded", onboarded)
    monkeypatch.setattr(S, "_ensure_session", ensure)

    async def run():
        uids = await S._rocket_uids()
        return uids, samco3.current_session()[:2]

    uids, (bound_uid, bound_sid) = asyncio.run(run())
    assert uids[0] == "AB10001"
    assert (bound_uid, bound_sid) == ("AB10001", "sid-AB10001"), \
        "the session bound must be uids[0]'s, not the last account checked"
