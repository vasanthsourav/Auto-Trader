"""Suite-wide safety net: a test must never touch REAL trading state.

WHY THIS EXISTS. On 2026-08-24 running this suite DELETED the operator's live
admin-portal lock. `freeze.set_frozen(False)` unlinks `ops/REAL_FROZEN` — the
actual marker the running engine stats every second — and two test files call it
to get a clean slate. The lock had been on since 13:28; the suite ran at ~14:09;
with the freeze gone the engine stopped out two AB10001 positions at 14:10:29
and 14:18:14 that the operator had deliberately left unmanaged, and the portal
still showed locked. Nobody was watching the marker, so the first symptom was
the operator asking why an SL fired on a locked account.

A test that can move real money is not a test. The marker is therefore
redirected, for every test in the suite, into a temp directory. The FILENAME is
preserved because test_real_freeze asserts on it — only the location moves, so
`set_frozen` still exercises the real write/unlink path against a real file.

If you add a test that manipulates any other real-world artefact — a marker
file, an env-backed switch, a live DB row — isolate it here, not in the test.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True, scope="session")
def _never_touch_the_real_freeze_marker(tmp_path_factory):
    from app.live_sleeve import freeze

    real = freeze.MARKER
    freeze.MARKER = tmp_path_factory.mktemp("ops") / real.name
    freeze._cache = (0.0, False, "")
    try:
        yield
    finally:
        freeze.MARKER = real
        freeze._cache = (0.0, False, "")
