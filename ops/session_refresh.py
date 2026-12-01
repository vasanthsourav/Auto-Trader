#!/usr/bin/env python3
"""
Pre-open MARKET PREP — everything that must be fresh before the first signal.

Two jobs, both run at 08:45 IST on weekdays (see the launchd plist):

  1. SESSION REFRESH — log every configured account in, so nobody has to do it
     by hand each trading day.
  2. SCRIPMASTER REFRESH — pull the broker's contract master.

Why (2) lives HERE and not only in the app: the in-app job is a fixed 08:00 IST
cron, so it fires only if the backend happens to be running at 08:00. On
2026-08-05 the backend started at 09:06, the trigger was missed, and the master
sat EIGHT DAYS stale (28-07). Contracts that had rolled resolved to dead tokens
and 34 live signals were discarded that morning at "contract not tradable in
ScripMaster (stale/unlisted token) — not sent" — all FINNIFTY 25/08/26, a
contract that is perfectly tradable the moment the master is current.

Standing rule (user, 2026-08-05): the daily market setup must guarantee the
latest data. This script is that guarantee — it runs before the open regardless
of whether the backend is up, and it is LOUD when any step fails.

WHY THIS EXISTS
---------------
Samco sessions expire daily. Until now each account had to be logged in
manually every morning, and an account that was missed simply did not trade:
the session is what binds `samco3`, so a stale one means no quotes, no orders,
and no exits for that user. On 2026-08-05 one of three accounts (AB10003) was
already 22h stale at 09:05 while the other two had been refreshed.

CREDENTIALS
-----------
Passwords are NEVER stored in this repo, in the database, or in an env file.
They live in the macOS login Keychain under the same `greenbook` service the
project already uses for the LLM key (see ops/vault-setup.sh), one entry per
account:

    security add-generic-password -U -A -s greenbook -a samco_pw_AB10002 -w 'thepassword'

An account with no Keychain entry is SKIPPED with a warning rather than
failing the run — adding a new account is a Keychain command, not a code change.

FAILURE IS LOUD
---------------
A silent failure here is indistinguishable from "quiet morning" and would cost
a full trading day. Every outcome is logged, and any failure raises an ops
alert through the same path the health agent uses.

Run manually:   .venv/bin/python ops/session_refresh.py
Scheduled:      ops/com.greenbook.session-refresh.plist (weekdays, pre-open)
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import subprocess
import sys

# Run from anywhere — resolve the API package relative to this file.
ROOT = pathlib.Path(__file__).resolve().parent.parent
API = ROOT / "paper-trade-backend" / "paper-trade-api"
sys.path.insert(0, str(API))

# Load the app's env BEFORE importing anything from it. launchd starts this with
# a bare environment — no DB credentials, no ITB_SCRIPMASTER_URL — so without
# this the 08:45 run dies on "Access denied for user 'root'" and the ScripMaster
# step silently reports "URL not set". Both failures look like a quiet morning,
# which is exactly the class of silent breakage this script exists to prevent.
# Parsed by hand rather than via python-dotenv: no dependency to install on a
# trading box, and the format here is plain KEY=VALUE.
def _load_env(path: pathlib.Path) -> int:
    if not path.exists():
        return 0
    n = 0
    for raw in path.read_text().splitlines():
        line = raw.strip()
        # ops/local.env is a SHELL file using `export KEY=value`; .env.dev is
        # plain KEY=value. Accept both rather than silently skipping every
        # exported secret.
        if line.startswith("export "):
            line = line[7:].strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:      # never override a real env var
            os.environ[k] = v
            n += 1
    return n


# Both files matter: .env.dev holds the app config (DB credentials), while
# ops/local.env holds exported ops secrets such as ITB_SCRIPMASTER_URL.
_loaded = _load_env(API / ".env.dev") + _load_env(ROOT / "ops" / "local.env")

# The LLM key and, on this box, other secrets live in the login Keychain rather
# than on disk (see ops/vault-setup.sh). ITB_SCRIPMASTER_URL is set in the
# backend's process env; mirror the same lookup so a bare launchd run finds it.
if not os.environ.get("ITB_SCRIPMASTER_URL"):
    try:
        _r = subprocess.run(["security", "find-generic-password", "-s", "greenbook",
                             "-a", "scripmaster_url", "-w"],
                            capture_output=True, text=True, timeout=15)
        if _r.returncode == 0 and _r.stdout.strip():
            os.environ["ITB_SCRIPMASTER_URL"] = _r.stdout.strip()
    except Exception:  # noqa: BLE001
        pass

KEYCHAIN_SERVICE = "greenbook"
ACCOUNT_PREFIX = "samco_pw_"


def keychain_password(uid: str) -> str | None:
    """Password for `uid` from the login Keychain, or None when absent."""
    try:
        out = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE,
             "-a", f"{ACCOUNT_PREFIX}{uid}", "-w"],
            capture_output=True, text=True, timeout=15)
    except Exception:  # noqa: BLE001
        return None
    return out.stdout.strip() or None if out.returncode == 0 else None


async def refresh_scripmaster() -> tuple[bool, str]:
    """Pull a fresh contract master. Returns (ok, detail).

    Independent of the backend process — if this box can reach the internet at
    08:45, the master is current before the first signal of the day."""
    try:
        from app.services import guardrails
        res = await guardrails.refresh_scripmaster()
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {str(e)[:120]}"
    if res.get("ok"):
        return True, f"{res.get('bytes', 0):,} bytes"
    if res.get("skipped"):
        return False, str(res.get("reason") or "skipped")
    return False, str(res.get("reason") or res)


# Idempotency marker. The launchd job fires every 5 minutes across the pre-open
# window so a Mac switched on late still gets its prep — but WITHOUT this guard
# that means a fresh login attempt every 5 minutes all morning. Samco locks an
# account after a handful of bad passwords (AB10003 reached "1 attempt
# remaining" on 2026-08-05 from just two runs), so repeated attempts are not a
# harmless retry; they are a way to lock every account on the box.
#
# One successful run per day writes the marker and every later firing exits
# immediately. A FAILED run does not write it, so the next slot retries.
def _marker_path() -> pathlib.Path:
    import datetime as _d
    return pathlib.Path(f"/tmp/greenbook-prep-{_d.date.today().isoformat()}.done")


def already_done_today() -> bool:
    return _marker_path().exists()


def mark_done(detail: str) -> None:
    try:
        _marker_path().write_text(detail)
    except Exception:  # noqa: BLE001
        pass


# ---- PER-ACCOUNT HARD-FAIL LATCH ------------------------------------------
#
# The day marker above guards only the SUCCESS path, and the failure path is the
# one that does damage. On 2026-09-07 the stored password for AB10003 was wrong;
# the marker was therefore never written, so every one of the nine pre-open slots
# retried it — four ran before it was caught, alternating "Incorrect Password"
# (cd=-2) and "Maximum attempts reached and your Account is Blocked!" (cd=-4).
# A wrong password is not a transient error: it is terminal until a human resets
# it, and retrying it is precisely how the account gets blocked. Third time this
# pattern has bitten (2026-08-05 it reached "1 attempt remaining" from two runs).
#
# So a hard auth failure latches that ONE uid off for the rest of the window and
# the rest of the week. The other accounts keep refreshing normally — the whole
# point is that a single bad credential must not cost the healthy accounts their
# morning login (which is what writing the day marker by hand would have done).
#
# DELIBERATELY NOT DATED, and deliberately not in /tmp. A wrong password is still
# wrong tomorrow, so a dated marker would burn a fresh attempt every morning; and
# /tmp is reaped every few days (the 07-Sep day marker was gone by 10-Sep), which
# would silently un-latch it. Clearing the latch is a human act, done alongside
# fixing the credential — see the operator note printed on skip.
HARDFAIL_DIR = pathlib.Path.home() / ".greenbook"


def _hardfail_path(uid: str) -> pathlib.Path:
    return HARDFAIL_DIR / f"prep-hardfail-{uid}"


# Matched on the message text, NOT on `cd`: samco_auth.login_with_password raises
# RuntimeError(msg) carrying Samco's own string, and the numeric code stays in the
# log line. Anything not listed here (network blips, samco3 unreachable, 5xx) is
# genuinely transient and MUST stay retryable — latching those would turn a
# thirty-second outage into an account that does not trade all week.
_HARD_AUTH_MARKERS = (
    "incorrect password",
    "invalid password",
    "maximum attempts",
    "account is blocked",
    "account is locked",
)


def is_hard_auth_failure(msg: str) -> bool:
    """True when `msg` says the credential itself is wrong or the account is shut."""
    low = (msg or "").lower()
    return any(m in low for m in _HARD_AUTH_MARKERS)


def hardfail_latched(uid: str) -> bool:
    return _hardfail_path(uid).exists()


def latch_hardfail(uid: str, msg: str) -> None:
    try:
        HARDFAIL_DIR.mkdir(parents=True, exist_ok=True)
        import datetime as _d
        _hardfail_path(uid).write_text(
            f"{_d.datetime.now().isoformat(timespec='seconds')}  {msg}\n"
            f"\nThe stored password for {uid} was rejected by Samco. Further login\n"
            f"attempts are how the account gets BLOCKED, so this account is now\n"
            f"skipped every morning until a human clears this file.\n\n"
            f"To recover:\n"
            f"  1. Reset/unblock the password at Samco and confirm it logs in there.\n"
            f"  2. security add-generic-password -U -A -s greenbook "
            f"-a {ACCOUNT_PREFIX}{uid}\n"
            f"  3. rm {_hardfail_path(uid)}\n"
            f"  4. .venv/bin/python ops/session_refresh.py --only {uid}\n")
    except Exception:  # noqa: BLE001 — never let bookkeeping break the run
        pass


async def main() -> int:
    # `--only` is a deliberate human act (verifying a just-fixed credential), so
    # like --force it ignores the day marker — otherwise the one run you actually
    # want to make is the one that no-ops.
    partial = "--only" in sys.argv
    if already_done_today() and "--force" not in sys.argv and not partial:
        print(f"prep already completed today ({_marker_path()}) — nothing to do")
        return 0

    from app.database import client as db
    from app.services import samco_auth

    rows = await db.query(
        "SELECT DISTINCT samco_uid FROM users WHERE samco_uid IS NOT NULL "
        "AND samco_uid <> '' AND status = 'active' ORDER BY samco_uid", {})
    # status='active' (2026-08-06, user directive: keep AB10001 / AB10002 /
    # AB10003 only). Deactivated accounts keep every row of their trade
    # history — they are simply not logged in each morning, so the pre-open
    # run stops reporting failures for accounts nobody intends to trade.
    uids = [r["samco_uid"] for r in rows]
    if not uids:
        print("no accounts configured")
        return 0

    # `--only UID` — verify ONE account after fixing its credential, without
    # re-logging the healthy ones. Re-logging an account issues it a new session
    # and invalidates the one the running backend holds, so doing it mid-session
    # to test a third account is not free; `--force` re-logs everybody.
    if "--only" in sys.argv:
        try:
            want = sys.argv[sys.argv.index("--only") + 1].strip().upper()
        except IndexError:
            print("--only needs a uid, e.g. --only AB10003")
            return 2
        if want not in uids:
            print(f"--only {want}: not an active account (have: {', '.join(uids)})")
            return 2
        uids = [want]
        print(f"--only {want}: refreshing this account alone")

    ok, skipped, failed, latched = [], [], [], []
    for uid in uids:
        # A latched account is skipped BEFORE the Keychain is read, so a wrong
        # password cannot be re-offered to Samco by any of the nine slots.
        # Tracked apart from `skipped` so the alert says "credential rejected"
        # rather than "no Keychain entry" — two very different operator actions.
        if hardfail_latched(uid):
            latched.append(uid)
            print(f"SKIP  {uid}: hard-fail latch set — credential rejected "
                  f"previously; not retrying (see {_hardfail_path(uid)})")
            continue
        pw = keychain_password(uid)
        if not pw:
            skipped.append(uid)
            print(f"SKIP  {uid}: no Keychain entry ({ACCOUNT_PREFIX}{uid})")
            continue
        try:
            await samco_auth.login_with_password(uid, pw)
            ok.append(uid)
            print(f"OK    {uid}: session refreshed")
        except Exception as e:  # noqa: BLE001 — one bad account must not stop the rest
            detail = str(e)[:140]
            failed.append((uid, detail))
            print(f"FAIL  {uid}: {detail}")
            # Terminal credential failure → latch this uid off. Transient errors
            # fall through untouched and stay retryable on the next slot.
            if is_hard_auth_failure(detail):
                latch_hardfail(uid, detail)
                print(f"      ^ credential rejected — {uid} LATCHED OFF until a "
                      f"human resets the password and removes "
                      f"{_hardfail_path(uid)}")

    # ---- DAY ROLLOVER -----------------------------------------------------
    # The corpus day counters (trades_today, realised_pnl_today, the day-loss
    # lock) only roll over when `ensure_rolled_to_today` is called — and the ONLY
    # callers are a corpus read path and the /summary HTTP endpoint. So the day
    # rolled over when somebody happened to open the dashboard.
    #
    # On 2026-08-11 nobody did before the open: every account still carried
    # 10-Aug's counters, AB10001 sat at trades_today=31 against a cap of 20, and
    # EVERY entry was rejected as "daily cap reached" until it was run by hand at
    # 10:30 — an hour and a quarter of the session lost. Yesterday's
    # realised_pnl_today was also still loaded, which can trip the day-loss lock
    # on a fresh morning.
    #
    # Prep already runs 08:45-09:25 before the open, so it does it here. Failure
    # is reported but never blocks the session refresh.
    rolled, roll_fail = 0, []
    try:
        from app.repositories import corpus as _corpus
        from app.database import client as _db
        for _r in await _db.query(
                "SELECT u.samco_uid FROM corpus_accounts c JOIN users u ON u.id=c.user_id"):
            try:
                await _corpus.ensure_rolled_to_today(_r["samco_uid"])
                rolled += 1
            except Exception as e:  # noqa: BLE001
                roll_fail.append(f"{_r['samco_uid']}: {str(e)[:60]}")
        print(f"{'OK   ' if not roll_fail else 'WARN '} day rollover: {rolled} account(s)"
              + (f", failed {roll_fail}" if roll_fail else ""))
    except Exception as e:  # noqa: BLE001 — never block prep on this
        print(f"WARN  day rollover skipped: {str(e)[:110]}")

    # ---- ScripMaster ------------------------------------------------------
    sm_ok, sm_detail = await refresh_scripmaster()
    print(f"{'OK   ' if sm_ok else 'FAIL '} ScripMaster: {sm_detail}")

    # ---- arya symbol master ----------------------------------------------
    # aryad warm-loads its universe from a CSV derived from the ScripMaster we
    # just pulled (see ops/build_arya_master.py for why it is not reading the
    # quote-master MySQL). It MUST be rebuilt in lockstep: aryad loads the master
    # once at startup, so yesterday's file means rolled contracts resolve to dead
    # tokens — the 2026-08-05 failure, reached by a new route.
    #
    # Only rebuilt when the ScripMaster refresh SUCCEEDED. Regenerating from a
    # stale source would just restamp the old universe with a fresh mtime and
    # hide the staleness from anything checking file age.
    if sm_ok:
        try:
            sys.path.insert(0, str(ROOT / "ops"))
            import build_arya_master as _bam
            _n, _skip, _dst = _bam.build()
            print(f"OK    arya master: {_n:,} instruments -> {_dst}")
        except Exception as e:  # noqa: BLE001 — never block prep on the feed master
            print(f"WARN  arya master NOT rebuilt: {type(e).__name__}: {str(e)[:110]}")
    else:
        print("WARN  arya master NOT rebuilt — ScripMaster refresh failed")

    print(f"\nsessions refreshed={len(ok)} skipped={len(skipped)} "
          f"latched={len(latched)} failed={len(failed)} "
          f"| scripmaster={'ok' if sm_ok else 'FAILED'}")

    if failed or skipped or latched or not sm_ok:
        # Loud on any shortfall: an account that silently misses its login is an
        # account that does not trade, and that is invisible until P&L is wrong.
        # A latched account is a STANDING shortfall — it alerts every morning
        # until the credential is fixed, which is the intent: the latch stops the
        # damage, it must not also make the problem quiet.
        try:
            from app.services import ops_alert
            detail = "; ".join(f"{u}: {e}" for u, e in failed) or ""
            if latched:
                detail += (" | CREDENTIAL REJECTED, login suppressed until reset: "
                           + ", ".join(latched))
            if skipped:
                detail += (" | no Keychain entry: " + ", ".join(skipped))
            if not sm_ok:
                detail += f" | SCRIPMASTER NOT REFRESHED: {sm_detail}"
            await ops_alert.alert(
                "session_refresh_incomplete",
                f"Pre-open prep: {len(ok)} sessions ok, {len(failed)} failed, "
                f"{len(latched)} latched, {len(skipped)} skipped, scripmaster="
                f"{'ok' if sm_ok else 'FAILED'}",
                detail, priority="high")
        except Exception as e:  # noqa: BLE001
            print(f"(alert failed: {e})")

    # Mark the day done only when nothing FAILED. Accounts with no Keychain
    # entry are skipped by choice, not by error, so they must not hold the
    # marker back forever — otherwise every 5-minute slot would retry all day.
    # A LATCHED account likewise must not hold it back: the latch already stops
    # its retries, and blocking the marker would make the healthy accounts
    # re-login in all nine slots for nothing.
    #
    # A `--only` run NEVER marks the day done. It touched one account by
    # definition, so claiming the day's prep is complete would suppress the very
    # full run (all accounts + ScripMaster) that still has to happen.
    if partial:
        print("--only run — day NOT marked complete; the full prep still runs")
    elif not failed and sm_ok:
        mark_done(f"sessions={len(ok)} skipped={len(skipped)} "
                  f"latched={len(latched)} scripmaster=ok")
        print("marked complete for today — later slots will no-op")
    else:
        print("NOT marked complete — the next 5-minute slot will retry")

    try:
        await db.close()
    except Exception:  # noqa: BLE001
        pass
    return 1 if (failed or not sm_ok) else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
