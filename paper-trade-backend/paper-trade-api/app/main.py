"""Application factory and lifespan management.

  APP_PROFILE=dev|beta|prod  python main.py
  or:
  uvicorn main:app --host 0.0.0.0 --port 3031
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import structlog
from asgi_correlation_id import CorrelationIdMiddleware
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from config.config_context import config

from app.exceptions import AppError
from app.exceptions.handlers import app_error_handler

# ── Global datetime encoder ──────────────────────────────────────────────
# Every ``_now()`` in the repository layer writes ``datetime.now(timezone.utc)``
# as a *naive* string ("2026-05-14 06:15:30"). MySQL stores those bytes
# verbatim and hands back a naive ``datetime`` on read. FastAPI's default
# encoder then calls ``isoformat()`` which yields no timezone marker;
# browsers parse the result as **local** time and the displayed clock
# slides by the user's UTC offset (5.5h for IST). Override the default
# encoder once at import time so every datetime field in every response
# is emitted as ``...Z``. Treating naive datetimes as UTC is safe here
# because all writers use ``datetime.now(timezone.utc)``.
from fastapi.encoders import ENCODERS_BY_TYPE as _ENCODERS_BY_TYPE


def _datetime_to_utc_iso(d: datetime) -> str:
    aware = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_ENCODERS_BY_TYPE[datetime] = _datetime_to_utc_iso

# ── Logging ──────────────────────────────────────────────────────────────
structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.dev.ConsoleRenderer() if config.app_profile == "dev"
        else structlog.processors.JSONRenderer(),
    ],
)
logger = structlog.get_logger("itb")
logging.getLogger("itb")  # ensure stdlib logger exists too


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Startup + shutdown — secret bootstrap, monitor, scheduler.

    Boot order:
      1. Seed `db_encryption_key` into app_secrets if missing (env → DB).
      2. Seed `session_secret` (encrypted at rest with the AES key).
      3. Cache the session secret for synchronous cookie sign/verify.
      4. Start the SL/Target monitor + APScheduler.
    After step 1+2 succeed once, both env vars can be removed and the
    next deploy reads them from the DB.
    """
    logger.info("boot.start", profile=config.app_profile)
    # THE SEEDING STEPS MUST NOT BE ABLE TO BLOCK THE LOAD (fixed 2026-09-02).
    #
    # These were one try-block. When the backend starts before MySQL is ready —
    # routine on this machine, which boots the stack at ~09:22 — the FIRST call
    # (ensure_encryption_key_seeded) raised on connect, the whole block jumped to
    # except, and `load_session_secret()` was NEVER CALLED. `_session_secret`
    # then stayed None for the entire life of the process, so every cookie
    # sign/verify raised:
    #
    #   unhandled_exception  err=session_secret not loaded ...  path=/api/auth/samco-bind
    #
    # i.e. NOBODY COULD LOG IN and the admin portal would not load, all day,
    # while /api/health cheerfully reported ok. It is also why the heartbeat sent
    # 143 "DOWN/unhealthy" alerts on 01-Sep — they were correct.
    #
    # The insult: `load_session_secret()` falls back to `config.auth.session_secret`,
    # which IS set (64 chars) — it would have succeeded on its own every time.
    # Seeding is an optimisation (persist the secret so replicas share it); the
    # LOAD is what the process actually needs. So they are now independent, and
    # the load is retried in the background until the DB comes up.
    from app.database import client as _db
    try:
        await _db.ensure_encryption_key_seeded()
        await _db.ensure_session_secret_seeded()
    except Exception as e:
        logger.warning("secret_seeding_skipped", err=str(e),
                       detail="DB not ready — seeding is best-effort; the LOAD "
                              "below is what matters and runs regardless")
    try:
        await _db.load_session_secret()
        logger.info("secrets_loaded", source="db_with_env_fallback")
    except Exception as e:
        logger.error("secret_bootstrap_failed", err=str(e),
                     detail="COOKIES ARE DEAD — no login, no admin portal. "
                            "Retrying in the background.")

        async def _retry_session_secret() -> None:
            import asyncio as _a
            for attempt in range(1, 61):          # ~10 min at 10s
                await _a.sleep(10)
                try:
                    await _db.ensure_encryption_key_seeded()
                    await _db.ensure_session_secret_seeded()
                except Exception:  # noqa: BLE001 — seeding stays best-effort
                    pass
                try:
                    await _db.load_session_secret()
                    logger.warning("secrets_loaded_on_retry", attempt=attempt,
                                   detail="cookie operations are alive again")
                    return
                except Exception as err:  # noqa: BLE001
                    if attempt % 6 == 0:
                        logger.error("secret_retry_still_failing",
                                     attempt=attempt, err=str(err)[:120])
            logger.error("secret_retry_gave_up",
                         detail="login/admin portal will stay broken until restart")

        try:
            import asyncio as _asyncio
            _asyncio.create_task(_retry_session_secret())
        except Exception as e2:  # noqa: BLE001
            logger.error("secret_retry_schedule_failed", err=str(e2))
    # The trading engine (monitor + scheduler) runs in ONE process per database:
    # see app/services/engine_lock.py. A second copy serves the API on standby.
    def _start_engine() -> None:
        try:
            from app.services import monitor as _monitor
            _monitor.start()
        except Exception as e:
            logger.error("monitor_start_failed", err=str(e))
        try:
            from app.services import scheduler as _sched
            _sched.start()
        except Exception as e:
            logger.error("scheduler_start_failed", err=str(e))

    from app.services import engine_lock as _engine_lock
    await _engine_lock.run_engine_when_holder(_start_engine)

    # Startup self-check — loud health banner so misconfig (missing LLM key,
    # dry-run vs live mismatch, DB down) is caught at boot, not mid-market.
    try:
        from app.services import boot_check as _bc
        await _bc.run_startup_checks()
    except Exception as e:
        logger.error("boot_check_failed", err=str(e))

    # Rebind the Samco 3.0 session from the DB if a sessId was persisted
    # by a prior login. Lets consumers (index_intel, bounce_detector, etc.)
    # work immediately after a restart without forcing the user to re-login.
    # Skipped silently when samco3 is disabled or nothing is stored.
    try:
        from app.services import samco3 as _samco3
        if _samco3.config.samco3.enabled:
            from app.database import client as _db
            # Rebind EVERY account, not just the newest (2026-08-05). This was
            # `ORDER BY last_login DESC LIMIT 1`, so a restart bound exactly one
            # uid and every other account was left with no samco3 session for the
            # rest of the day. Symptoms are quiet and easy to misread: repeated
            # `fill_price_lookup_failed` and `samco3.portfolio ok=False` for the
            # unbound accounts, while the bound one behaves perfectly — so the
            # box looks healthy and one user's real orders silently lose their
            # fill prices. Caught live mid-session with AB10001 unbound.
            rows = await _db.query(
                """SELECT u.samco_uid, s.session_token_encrypted
                   FROM samco_sessions s JOIN users u ON u.id=s.user_id
                   WHERE s.session_token_encrypted IS NOT NULL
                   ORDER BY s.last_login DESC""", {})
            bound, failed = [], []
            for row in rows or []:
                uid = row["samco_uid"]
                try:
                    sess = await _db.decrypt(row["session_token_encrypted"])
                except Exception:  # noqa: BLE001 — one bad row must not skip the rest
                    sess = None
                if sess:
                    _samco3.set_session(uid, sess)
                    bound.append(uid)
                else:
                    failed.append(uid)
            if bound:
                logger.info("samco3_session_rebound_from_db", uids=bound,
                            count=len(bound), undecryptable=failed or None)
    except Exception as e:
        logger.warning("samco3_rebind_failed", err=str(e))

    yield
    try:
        from app.services import monitor as _monitor
        _monitor.stop()
    except Exception:
        pass
    try:
        from app.services import scheduler as _sched
        _sched.stop()
    except Exception:
        pass
    logger.info("boot.shutdown")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    is_prod = config.app_profile == "prod"
    app = FastAPI(
        title="India Trade Brain API",
        version="3.0.0-py",
        description="Paper-trade desk for Indian markets (NSE/BSE/NFO).",
        lifespan=lifespan,
        docs_url=None if is_prod else "/api/docs",
        redoc_url=None,
        openapi_url=None if is_prod else "/api/openapi.json",
    )

    # ── Middleware (added in this order; outermost is added last) ────
    if config.cors.enabled:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=config.cors.origins or ["*"],
            allow_credentials=config.cors.allow_credentials and bool(config.cors.origins),
            allow_methods=config.cors.allow_methods,
            allow_headers=config.cors.allow_headers,
        )
    app.add_middleware(CorrelationIdMiddleware)

    # ── Rate limiting (2026-07-06 hardening) — tight bucket on auth
    # mutations (OTP/login brute force), generous global safety net. ──
    from app.services import rate_limit as _rate_limit
    app.middleware("http")(_rate_limit.middleware)

    # ── Security headers (2026-07-06 hardening) — clickjacking, MIME
    # sniffing, referrer leakage; HSTS only in prod (served over HTTPS). ──
    @app.middleware("http")
    async def _security_headers(request, call_next):  # noqa: ANN001
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        if is_prod:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return resp

    # ── Exception handlers ───────────────────────────────────────────
    app.add_exception_handler(AppError, app_error_handler)

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(_req, exc: RequestValidationError):
        msg = "; ".join(e.get("msg", str(e)) for e in exc.errors())
        return JSONResponse(
            status_code=400,
            content={"error": {"message": f"Invalid request: {msg}",
                               "type": "validation_error", "code": 400}},
        )

    # ── Catch-all error monitor (2026-07-06 hardening) — record every
    # unhandled exception to error_log (built-in, no external service),
    # return a sanitized 500 carrying the correlation id for support. ──
    from asgi_correlation_id import correlation_id as _corr_id
    from app.services import errors as _errors

    def _best_effort_uid(request) -> str | None:  # noqa: ANN001
        try:
            from app.dependencies.auth import _service_uid_from_headers
            from app.services import samco_auth
            svc = _service_uid_from_headers(request)
            if svc:
                return svc
            return samco_auth.verify_cookie(request.cookies.get(samco_auth.COOKIE_NAME))
        except Exception:  # noqa: BLE001
            return None

    @app.exception_handler(Exception)
    async def _unhandled_handler(request, exc: Exception):
        cid = None
        try:
            cid = _corr_id.get()
        except Exception:  # noqa: BLE001
            pass
        logger.error("unhandled_exception", path=str(request.url.path),
                     method=request.method, err=str(exc)[:200], correlation_id=cid)
        await _errors.record(method=request.method, path=str(request.url.path),
                             status=500, exc=exc, correlation_id=cid,
                             uid=_best_effort_uid(request))
        return JSONResponse(
            status_code=500,
            content={"error": {"message": "Something went wrong on our end. "
                               "Please retry — if it persists, contact support with this reference.",
                               "type": "internal_error", "code": 500,
                               "correlation_id": cid}},
        )

    # ── Routers ──────────────────────────────────────────────────────
    from app.controllers.account import router as account_router
    from app.controllers.billing import router as billing_router
    from app.controllers.ai import router as ai_router
    from app.controllers.auth import router as auth_router
    from app.controllers.backtests import router as backtests_router
    from app.controllers.compat import router as compat_router
    from app.controllers.corporate_actions import router as corp_actions_router
    from app.controllers.data import router as data_router
    from app.controllers.decisions import router as decisions_router
    from app.controllers.errors import router as errors_router
    from app.controllers.share import router as share_router
    from app.controllers.coaching import router as coaching_router
    from app.controllers.postmortem import router as postmortem_router
    from app.controllers.leaderboard import router as leaderboard_router
    from app.controllers.live_trade import router as live_trade_router
    from app.controllers.streaks import router as streaks_router
    from app.controllers.coach_chat import router as coach_chat_router
    from app.controllers.referral import router as referral_router
    from app.controllers.live_sleeve import router as live_sleeve_router
    from app.controllers.orchestration import router as orchestration_router
    from app.controllers.live_approve import router as live_approve_router
    from app.controllers.track_seal import router as track_seal_router
    from app.controllers.digest import router as digest_router
    from app.controllers.equity import router as equity_router
    from app.controllers.macro import router as macro_router
    from app.controllers.positions import router as positions_router
    from app.controllers.profile import router as profile_router
    from app.controllers.readiness import router as readiness_router
    from app.controllers.samco3 import router as samco3_router
    from app.controllers.samco_reports import router as samco_reports_router
    from app.controllers.signals import router as signals_router
    from app.controllers.stats import router as stats_router
    from app.controllers.admin_accounts import router as admin_accounts_router
    from app.controllers.strategies import router as strategies_router
    from app.controllers.summary import router as summary_router
    from app.controllers.trades import router as trades_router
    from app.controllers.factors import router as factors_router
    from app.controllers.reversal_shadow import router as reversal_shadow_router
    from app.controllers.sl_intelligence import router as sl_intelligence_router
    from app.controllers.performance import router as performance_router
    from app.controllers.guardrails import router as guardrails_router
    from app.controllers.health_agent import router as health_agent_router
    from app.controllers.regime_router import router as regime_router_router
    from app.controllers.segment_prefs import router as segment_prefs_router

    app.include_router(auth_router)
    app.include_router(errors_router)
    app.include_router(share_router)
    app.include_router(coaching_router)
    app.include_router(postmortem_router)
    app.include_router(leaderboard_router)
    app.include_router(live_trade_router)
    app.include_router(streaks_router)
    app.include_router(coach_chat_router)
    app.include_router(referral_router)
    app.include_router(live_sleeve_router)
    app.include_router(orchestration_router)
    app.include_router(live_approve_router)
    app.include_router(track_seal_router)
    app.include_router(digest_router)
    app.include_router(profile_router)
    app.include_router(positions_router)
    app.include_router(signals_router)
    app.include_router(summary_router)
    app.include_router(trades_router)
    app.include_router(equity_router)
    app.include_router(corp_actions_router)
    app.include_router(backtests_router)
    app.include_router(readiness_router)
    app.include_router(stats_router)
    app.include_router(admin_accounts_router)
    app.include_router(macro_router)
    app.include_router(strategies_router)
    app.include_router(samco3_router)
    app.include_router(samco_reports_router)
    app.include_router(compat_router)
    app.include_router(data_router)
    app.include_router(ai_router)
    app.include_router(account_router)
    app.include_router(billing_router)
    app.include_router(factors_router)
    app.include_router(reversal_shadow_router)
    app.include_router(sl_intelligence_router)
    app.include_router(performance_router)
    app.include_router(guardrails_router)
    app.include_router(health_agent_router)
    app.include_router(regime_router_router)
    app.include_router(segment_prefs_router)
    app.include_router(decisions_router)

    # ── Health probe ─────────────────────────────────────────────────
    @app.get("/api/healthz")
    async def healthz() -> JSONResponse:
        return JSONResponse({
            "ok": True,
            "ts": datetime.now(timezone.utc).isoformat(),
            "profile": config.app_profile,
            "version": app.version,
        })

    # Frontend pings /api/health to decide between LIVE / DRY RUN / OFFLINE.
    @app.get("/api/health")
    async def health() -> JSONResponse:
        from app.services import monitor as monitor_mod
        from app.services import boot_check as _bc
        # LIVE, not the boot snapshot (2026-09-24). A DB blip at startup used to
        # pin `startup.ok=false` for the life of the process, and
        # ops/heartbeat.sh gates on that field — it paged 21 times in one morning
        # while the book was trading fine. See boot_check.refresh_transient_checks.
        try:
            _startup = await _bc.refresh_transient_checks()
        except Exception:  # noqa: BLE001 — health must never 500
            _startup = _bc.LAST_CHECK
        return JSONResponse({
            "ok": True,
            "dry_run": bool(getattr(config.trading, "dry_run", False)),
            "monitor": monitor_mod.is_running() if hasattr(monitor_mod, "is_running") else False,
            "engine": __import__("app.services.engine_lock", fromlist=["status"]).status(),
            "jobs": __import__("app.services.job_health", fromlist=["summary"]).summary(),
            "startup": _startup,
        })

    # Per-job heartbeat: what ran, what failed, what is overdue.
    @app.get("/api/health/jobs")
    async def health_jobs() -> JSONResponse:
        from app.services import job_health as _jh
        return JSONResponse({"summary": _jh.summary(), "jobs": _jh.snapshot()})

    # ── Static frontend (mounted LAST so /api/* matches first) ───────
    frontend_dir = _resolve_frontend_dir()
    if frontend_dir:
        app.mount("/", StaticFiles(directory=str(frontend_dir), html=True),
                  name="frontend")
        logger.info("frontend_mounted", dir=str(frontend_dir))

    return app


def _resolve_frontend_dir() -> Path | None:
    import os
    explicit = os.getenv("FRONTEND_DIR")
    if explicit and Path(explicit).exists():
        return Path(explicit)
    candidate = Path(__file__).resolve().parent.parent.parent / "india-trade-brain-frontend" / "public"
    return candidate if candidate.exists() else None


app = create_app()


if __name__ == "__main__":
    import uvicorn
    logger.info("server.start", host=config.server.host, port=config.server.port,
                cors_origins=config.cors.origins)
    uvicorn.run(
        "app.main:app",
        host=config.server.host,
        port=config.server.port,
        log_config=None,
        access_log=False,
    )
