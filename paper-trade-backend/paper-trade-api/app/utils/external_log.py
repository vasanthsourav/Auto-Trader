"""Centralised observability for outbound HTTP calls.

Every external API the project hits (Samco GraphQL, recows, LLM
gateway, RSS feeds, yfinance, Anthropic) should go through one of the
helpers here so we get a uniform request/response log line per call:

    external_call api=samco3.quote method=POST url=https://tradeapi.samco.in/quote/getQuote
                  req_bytes=312 status=200 resp_bytes=487 latency_ms=142

Lets you grep one log to answer "how many requests have we made today",
"which upstream is slow", "did Samco return 429s during this signal
sweep", etc. — without bolting per-call print statements onto every
service file.

Two entry points:

* ``make_logged_client(api, **kwargs)`` — returns an
  ``httpx.AsyncClient`` with ``event_hooks`` already wired. Drop-in
  replacement for ``httpx.AsyncClient(...)`` at any callsite.

* ``log_external_call(api, ...)`` — manual one-shot logger for callers
  that don't use httpx (yfinance, feedparser). Use as a context
  manager or call ``.success()`` / ``.failure()`` directly.

Auth headers are redacted (we never log the bearer token / API key).
Request + response bodies are size-only by default; pass
``log_body_chars=N`` to also capture the first N chars (handy when
debugging upstream errors).
"""

from __future__ import annotations

import os
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx
import structlog


log = structlog.get_logger("external")

# How loudly to log outbound calls: "compact" (default, response line only),
# "full" (adds the request line with headers/body), or "off". See _on_request.
_VERBOSITY = (os.getenv("ITB_LOG_EXTERNAL", "compact") or "compact").strip().lower()


# Header values we always redact in logs. The KEYS are still logged so
# you can see whether auth was sent at all, just not the secret.
_REDACT_HEADERS = {
    "authorization", "x-service-token", "x-api-key", "anthropic-api-key",
    "cookie", "set-cookie", "sessionid", "session-id",
}


def _redact_headers(headers: httpx.Headers | dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        items = headers.items() if hasattr(headers, "items") else dict(headers).items()
    except Exception:
        return {}
    for k, v in items:
        kl = str(k).lower()
        out[k] = "<redacted>" if kl in _REDACT_HEADERS else str(v)
    return out


def _short(body: bytes | str | None, n: int) -> str | None:
    if body is None or n <= 0:
        return None
    if isinstance(body, bytes):
        try:
            body = body.decode("utf-8", errors="replace")
        except Exception:
            return f"<{len(body)} bytes binary>"
    return body[:n] + ("…" if len(body) > n else "")


def make_logged_client(api: str, *,
                       log_body_chars: int = 0,
                       **kwargs: Any) -> httpx.AsyncClient:
    """Return an ``httpx.AsyncClient`` instrumented with request /
    response logging keyed by ``api`` (e.g. "samco3.quote", "recows",
    "anthropic", "rss.moneycontrol").

    ``log_body_chars > 0`` enables a truncated body preview in the
    log line — useful in dev when debugging upstream errors. Default 0
    keeps logs lean (size only).

    Every other kwarg is forwarded to ``httpx.AsyncClient`` unchanged.
    """
    state: dict[str, Any] = {}

    async def _on_request(request: httpx.Request) -> None:
        # State is ALWAYS tracked — latency on the response line depends on it,
        # so this must run regardless of verbosity.
        #
        # `request.content` MUST be guarded (2026-09-25). On a request httpx
        # rebuilt to follow a redirect, touching `.content` raises
        #   RuntimeError: Attempted to access streaming request content,
        #   without having called `read()`.
        # The hook runs inside the client, so that exception surfaces at the
        # CALL SITE and looks like the upstream failing.
        #
        # What it cost: every news source that answers with a 3xx died silently.
        # `news._fetch_source` catches the error, logs `source_failed` at
        # warning and returns [] — so MarketWatch (301) and ALL FIVE Google News
        # searches (302: Nifty, RBI, Fed, Crude, GiftNifty) produced ZERO rows
        # for as long as this existed. 6 of 12 configured sources, including
        # every macro search, while the feeds themselves were healthy and
        # serving 91-100 items each. An observability wrapper must never be able
        # to break the thing it observes.
        try:
            _req_bytes = len(request.content) if request.content else 0
        except Exception:  # noqa: BLE001 — streaming/redirected body, size unknown
            _req_bytes = 0
        state[id(request)] = {
            "started": time.perf_counter(),
            "req_bytes": _req_bytes,
        }
        # VERBOSITY (2026-08-03). This emitted a full request line — headers, URL,
        # body — for EVERY broker call, and the response line repeats the api,
        # method and URL while adding status and latency. Across 4 days that was
        # 130,998 lines inside a 118MB log, and structlog writes are SYNCHRONOUS,
        # so each one was blocking IO on the event loop. That was a measurable
        # contributor to the cron misfires (see scheduler job_defaults).
        #
        # 'compact' (default) keeps the response line only — status, latency and
        # ok are what anyone actually reads when debugging a broker call. Set
        # ITB_LOG_EXTERNAL=full to restore header/body dumps for a session, or
        # 'off' to silence external-call logging entirely.
        if _VERBOSITY != "full":
            return
        log.info(
            "external_call.request",
            api=api,
            method=request.method,
            url=str(request.url),
            req_bytes=state[id(request)]["req_bytes"],
            headers=_redact_headers(request.headers),
            req_body=_short(request.content, log_body_chars),
        )

    async def _on_response(response: httpx.Response) -> None:
        prev = state.pop(id(response.request), None)
        latency_ms = round(
            (time.perf_counter() - prev["started"]) * 1000, 1
        ) if prev else None
        try:
            resp_bytes = int(response.headers.get("content-length", 0)) or len(
                await response.aread() if not response.is_closed else b""
            )
        except Exception:
            resp_bytes = -1
        if _VERBOSITY == "off":
            return
        log.info(
            "external_call.response",
            api=api,
            method=response.request.method,
            url=str(response.request.url),
            status=response.status_code,
            ok=response.is_success,
            latency_ms=latency_ms,
            resp_bytes=resp_bytes,
            resp_body=_short(
                response.content if response.is_closed else None,
                log_body_chars if response.is_error or log_body_chars else 0,
            ) if log_body_chars or response.is_error else None,
        )

    hooks = kwargs.pop("event_hooks", {}) or {}
    hooks.setdefault("request", []).append(_on_request)
    hooks.setdefault("response", []).append(_on_response)
    return httpx.AsyncClient(event_hooks=hooks, **kwargs)


@asynccontextmanager
async def log_external_call(api: str, *,
                             method: str = "GET",
                             url: str,
                             extra: dict[str, Any] | None = None
                             ) -> AsyncIterator["_CallHandle"]:
    """Manual one-shot logger for callers that don't use httpx (yfinance,
    feedparser, raw socket fetches). Emits a ``request`` log entry on
    enter and either a ``response`` or ``error`` log on exit.

    Usage::

        async with log_external_call("yfinance",
                                      method="GET",
                                      url=f"yfinance:{ticker}") as h:
            df = yfinance.download(ticker, ...)
            h.ok(resp_bytes=len(df) if df is not None else 0)

    Pass ``url`` as a fake-but-meaningful scheme (e.g. ``yfinance:`` /
    ``feedparser:``) when the underlying lib hides the real HTTP URL.
    The point is to keep the same log shape so the same grep works.
    """
    started = time.perf_counter()
    # Same verbosity rule as the httpx hooks: in 'compact' the request line adds
    # nothing the response line does not already carry (api/method/url), and it
    # doubles the write volume on a synchronous logger. samco3.quote alone
    # emitted 238 of these in 45 seconds.
    if _VERBOSITY == "full":
        log.info("external_call.request", api=api, method=method, url=url, **(extra or {}))
    handle = _CallHandle(api=api, method=method, url=url, started=started)
    try:
        yield handle
        if not handle._closed:
            handle.ok()
    except Exception as e:
        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        log.warning("external_call.error",
                     api=api, method=method, url=url,
                     latency_ms=latency_ms, err=str(e))
        raise


class _CallHandle:
    """Returned by ``log_external_call`` — caller invokes ``.ok(...)``
    or ``.fail(...)`` to attach response metadata to the log line."""

    def __init__(self, api: str, method: str, url: str, started: float):
        self.api = api
        self.method = method
        self.url = url
        self.started = started
        self._closed = False

    def ok(self, *, status: int = 200, resp_bytes: int | None = None,
           extra: dict[str, Any] | None = None) -> None:
        if self._closed:
            return
        self._closed = True
        latency_ms = round((time.perf_counter() - self.started) * 1000, 1)
        log.info("external_call.response",
                  api=self.api, method=self.method, url=self.url,
                  status=status, ok=True, latency_ms=latency_ms,
                  resp_bytes=resp_bytes, **(extra or {}))

    def fail(self, *, status: int = 0, err: str = "",
             extra: dict[str, Any] | None = None) -> None:
        if self._closed:
            return
        self._closed = True
        latency_ms = round((time.perf_counter() - self.started) * 1000, 1)
        log.warning("external_call.error",
                     api=self.api, method=self.method, url=self.url,
                     status=status, ok=False, latency_ms=latency_ms,
                     err=err, **(extra or {}))
