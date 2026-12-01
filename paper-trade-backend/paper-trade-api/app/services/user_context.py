"""
Per-request UID context. Python equivalent of the Node AsyncLocalStorage
pattern in `src/core/user-context.js`.

Sets the active Samco UID for a request so downstream queries auto-scope
to that user via `current_uid()` without passing it explicitly.
"""

from __future__ import annotations

from contextvars import ContextVar
from contextlib import contextmanager
from typing import Iterator

_uid: ContextVar[str | None] = ContextVar("itb_uid", default=None)


def current_uid() -> str | None:
    return _uid.get()


def require_uid() -> str:
    uid = _uid.get()
    if not uid:
        raise RuntimeError("no active uid — wrap call in `with using_uid(uid):`")
    return uid


@contextmanager
def using_uid(uid: str | None) -> Iterator[None]:
    """`with using_uid('AB10003'): ...` — scopes downstream calls to that uid."""
    token = _uid.set(uid)
    try:
        yield
    finally:
        _uid.reset(token)
