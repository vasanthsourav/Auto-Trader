"""bounce-news gate A/B (2026-11-17, operator: "gap 3 -> A").

The loose arm (ITB_PAPER_LOOSE_UIDS) gets the 45 conviction floor back and
skips news_not_specific; everyone else keeps every gate; the loose arm never
mirrors to real money.
"""
from __future__ import annotations

import asyncio
import inspect

from app.services import auto_trader as A
from app.services import entry as E


def _conv(monkeypatch, uid, conv, loose):
    monkeypatch.setattr(E, "PAPER_LOOSE_UIDS", frozenset(loose))
    monkeypatch.setattr(E, "PAPER_CONVICTION_MIN", 50.0)

    async def prof(_uid):
        return {"convictionWindow": {"stock": {"min": 55, "max": 100}}}
    from app.repositories import users as U
    monkeypatch.setattr(U, "get_profile", prof)
    return asyncio.run(E._conviction_window_check(uid, "stock", {"convictionPct": conv}, book="paper"))


def test_loose_arm_gets_the_45_floor(monkeypatch):
    assert _conv(monkeypatch, "AB10002", 47.0, {"AB10002"})["ok"]


def test_other_accounts_keep_the_50_floor(monkeypatch):
    assert not _conv(monkeypatch, "AB10001", 47.0, {"AB10002"})["ok"]


def test_live_book_never_loosened(monkeypatch):
    monkeypatch.setattr(E, "PAPER_LOOSE_UIDS", frozenset({"AB10002"}))

    async def prof(_uid):
        return {"convictionWindow": {"stock": {"min": 55, "max": 100}}}
    from app.repositories import users as U
    monkeypatch.setattr(U, "get_profile", prof)
    r = asyncio.run(E._conviction_window_check("AB10002", "stock", {"convictionPct": 47.0}, book="live"))
    assert not r["ok"]


def test_news_gate_skipped_only_for_loose_arm():
    src = inspect.getsource(E.place_entry)
    assert "uid not in PAPER_LOOSE_UIDS" in src
    assert src.index("uid = require_uid()") < src.index("uid not in PAPER_LOOSE_UIDS")


def test_loose_arm_never_mirrors_to_live():
    tick = inspect.getsource(A._auto_tick_inner)
    assert "uid not in PAPER_LOOSE_UIDS" in tick, "single-leg mirror must skip the loose arm"
    assert "uid in PAPER_LOOSE_UIDS" in inspect.getsource(A._fire_as_spread), "spread mirror too"
