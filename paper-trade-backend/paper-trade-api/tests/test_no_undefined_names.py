"""No undefined name may reach production. Twice in two days, one did.

    2026-08-20  scheduler.py  `asyncio` was never imported, so the ONE-SECOND
                              real-money stop loop raised NameError every
                              second for a whole session. No stop was
                              evaluated on real money all morning.
    2026-08-21  trader.py     the auto-exit guard passed `reason` where the
                              local is called `hit`. Python evaluates the
                              argument before the call, so it raised even with
                              the guard switched OFF — BANKNIFTY26AUG57700CE
                              sat 121 ticks past an operator-set stop of
                              285.00 at a price of 283.00.

Both are F821 and ruff finds both in under a second. Neither was caught by any
test, because both live on paths that only execute against a real broker.

`ops/deploy-backend.sh` now runs this check BEFORE killing the child, so a
failing check leaves the running backend untouched. This test is the same gate
in the suite.
"""
from __future__ import annotations

import io
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _ruff(*targets: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--select", "F821",
         "--output-format=concise", *targets],
        capture_output=True, text=True, cwd=ROOT)


def test_app_has_no_undefined_names():
    r = _ruff("app")
    assert r.returncode == 0, "undefined names found:\n" + r.stdout


def test_the_check_actually_detects_one():
    """A gate nobody has seen fail is a gate nobody should trust."""
    probe = ROOT / "tests" / "_f821_probe.py"
    probe.write_text("def f():\n    return not_a_real_name\n")
    try:
        r = _ruff(str(probe.relative_to(ROOT)))
        assert r.returncode != 0 and "F821" in r.stdout, (
            "ruff did not flag an obviously undefined name — is F821 enabled?")
    finally:
        probe.unlink(missing_ok=True)


def test_the_deploy_script_gates_on_it():
    sh = io.open(ROOT.parent.parent / "ops" / "deploy-backend.sh",
                 encoding="utf-8").read()
    assert "--select F821" in sh, "the deploy no longer checks for undefined names"
    # and it must run BEFORE the running process is killed
    assert sh.index("--select F821") < sh.index('kill -TERM "$OLD"'), (
        "the check runs after the child is killed — a failure would leave "
        "nothing running")
