"""Entry watch (2026-11-17) — a healthy stack that is not trading must page."""
from __future__ import annotations

import inspect

from app.services import entry_watch as W
from app.services import scheduler as S


def test_parse_samco_ltt():
    d = W.parse_ltt("07 Oct 2026, 10:14:40 AM")
    assert d is not None and (d.year, d.month, d.day, d.hour, d.minute) == (2026, 10, 7, 10, 14)
    assert W.parse_ltt("") is None and W.parse_ltt("garbage") is None


def test_bounce_news_silence_would_have_paged():
    """The real case: bounce-news traded up to 18-Sep, then the book kept
    trading index/MCX without it."""
    rows = [("bounce-news", "2026-09-17"), ("bounce-news", "2026-09-18"),
            ("index-intel", "2026-09-18"), ("index-intel", "2026-09-23"),
            ("mcx-momentum", "2026-09-23"), ("mcx-momentum", "2026-09-24"),
            ("index-intel", "2026-09-25")]
    days = ["2026-09-25", "2026-09-24", "2026-09-23", "2026-09-18", "2026-09-17"]
    assert W.silent_generators(rows, days, silent_days=3) == {"bounce-news": "2026-09-18"}


def test_event_generators_are_not_silent_by_design():
    rows = [("cas-settle", "2026-10-08"), ("index-intel", "2026-10-13"),
            ("index-intel", "2026-10-12"), ("index-intel", "2026-10-09")]
    days = ["2026-10-13", "2026-10-12", "2026-10-09", "2026-10-08"]
    assert W.silent_generators(rows, days, silent_days=3) == {}


def test_too_little_history_never_pages():
    assert W.silent_generators([("x", "2026-10-13")], ["2026-10-13"], silent_days=3) == {}


def test_jobs_are_scheduled_and_never_raise():
    src = inspect.getsource(S.start)
    assert "entry_watch_" in src and "generator_silence" in src
    for fn in (S._job_entry_watch, S._job_generator_silence):
        assert "except Exception" in inspect.getsource(fn)
