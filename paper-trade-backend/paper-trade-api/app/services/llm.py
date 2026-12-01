"""
Production wrapper around the Samco LLM gateway. Python port of
`src/core/llm.js`. Gemini-only as of 2026-05-05 — no Claude usage.

Cache → daily budget → retries → cost tally, all backed by `llm_cache`
+ `llm_usage` MySQL tables (replaces bulletins/llm-cache.json /
bulletins/llm-usage.json).
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import hashlib
import json
import os
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from app.database import client as db
from config.config_context import config

log = structlog.get_logger("llm")

GATEWAY_URL = config.llm.gateway_url
GATEWAY_KEY = config.llm.gateway_key

FX = config.llm.inr_per_usd
FLASH_IN = (0.30 / 1000) * FX
FLASH_OUT = (0.60 / 1000) * FX
PRO_IN = (1.25 / 1000) * FX
PRO_OUT = (5.00 / 1000) * FX
# Anthropic public pricing (USD per 1M tokens) as of 2026-05.
HAIKU_IN  = (1.00 / 1000) * FX
HAIKU_OUT = (5.00 / 1000) * FX
SONNET_IN  = (3.00 / 1000) * FX
SONNET_OUT = (15.00 / 1000) * FX
OPUS_IN  = (15.00 / 1000) * FX
OPUS_OUT = (75.00 / 1000) * FX
# xAI Grok-4 Fast public pricing (USD per 1M tokens) as of 2026-05 —
# input $0.20, output $0.50. Used by default_model from 2026-06-01.
GROK_FAST_IN  = (0.20 / 1000) * FX
GROK_FAST_OUT = (0.50 / 1000) * FX
PRICING: dict[str, dict[str, float]] = {
    "google/gemini-2.5-flash":  {"in": FLASH_IN,  "out": FLASH_OUT},
    "google/gemini-2.0-flash":  {"in": FLASH_IN,  "out": FLASH_OUT},
    "google/gemini-2.5-pro":    {"in": PRO_IN,    "out": PRO_OUT},
    "anthropic/claude-haiku-4-5":  {"in": HAIKU_IN,  "out": HAIKU_OUT},
    "anthropic/claude-sonnet-4-6": {"in": SONNET_IN, "out": SONNET_OUT},
    "anthropic/claude-opus-4-7":   {"in": OPUS_IN,   "out": OPUS_OUT},
    "xai/grok-4-fast-non-reasoning": {"in": GROK_FAST_IN, "out": GROK_FAST_OUT},
    "xai/grok-4-fast-reasoning":     {"in": GROK_FAST_IN, "out": GROK_FAST_OUT},
}
DEFAULT_PRICING = {"in": GROK_FAST_IN, "out": GROK_FAST_OUT}

DAILY_BUDGET_INR = config.llm.daily_budget_inr
CACHE_TTL_MS = config.llm.cache_ttl_ms
DEFAULT_MODEL = config.llm.default_model
DEFAULT_TIMEOUT = config.llm.timeout_ms / 1000

IST = ZoneInfo("Asia/Kolkata")


def _today_ist() -> str:
    return datetime.now(IST).date().isoformat()


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:24]


async def _get_usage() -> dict[str, Any]:
    today = _today_ist()
    row = await db.query_one(
        "SELECT spent_inr, calls FROM llm_usage_daily WHERE usage_date = :d",
        {"d": today},
    )
    if not row:
        return {"date": today, "spentInr": 0.0, "calls": 0}
    return {
        "date": today,
        "spentInr": float(row["spent_inr"] or 0),
        "calls": int(row["calls"] or 0),
    }


async def _bump_usage(est_inr: float) -> None:
    today = _today_ist()
    await db.execute(
        """INSERT INTO llm_usage_daily (usage_date, spent_inr, calls, updated_at)
           VALUES (:d, :s, 1, UTC_TIMESTAMP())
           ON DUPLICATE KEY UPDATE
             spent_inr = spent_inr + VALUES(spent_inr),
             calls = calls + 1,
             updated_at = UTC_TIMESTAMP()""",
        {"d": today, "s": float(est_inr)},
    )


# Liveness counters (2026-08-04). The LLM died silently for a full trading
# session: the key had been swapped to a `gw-` gateway key while gateway_url
# still pointed at api.openai.com, so every call 401'd. Nothing surfaced it,
# because judge.py returns a fallback verdict instead of raising — gate 18 was
# inert and the book kept trading. Spend/calls alone could not reveal this: a
# dead key spends nothing, and "spent ₹0 today" looks identical to "quiet day".
# What distinguishes them is ATTEMPTS WITH ZERO SUCCESSES, so count both.
_HEALTH: dict[str, Any] = {"ok": 0, "fail": 0, "lastOkAt": None,
                           "lastErr": None, "lastErrAt": None}


def health() -> dict[str, Any]:
    """In-process call outcomes since boot. Deliberately not persisted: the
    question it answers is "is the LLM working right now", and a counter that
    survives a restart would answer a different, less useful one."""
    return dict(_HEALTH)


async def get_status() -> dict[str, Any]:
    u = await _get_usage()
    spent = u["spentInr"]
    return {
        "today": u["date"], "spentInr": spent, "calls": u["calls"],
        "budgetInr": DAILY_BUDGET_INR,
        "pctUsed": round((spent / DAILY_BUDGET_INR) * 100, 1) if DAILY_BUDGET_INR else 0,
        "available": spent < DAILY_BUDGET_INR,
    }


async def _read_cache(key: str) -> str | None:
    row = await db.query_one(
        "SELECT output_text, expires_at FROM llm_cache_entries WHERE cache_key = :k",
        {"k": key},
    )
    if not row:
        return None
    exp = row.get("expires_at")
    if isinstance(exp, datetime) and (datetime.utcnow() > exp):
        return None
    return row["output_text"]


async def _write_cache(key: str, text: str, model: str) -> None:
    await db.execute(
        """INSERT INTO llm_cache_entries
             (cache_key, model, output_text, created_at, expires_at)
           VALUES (:k, :m, :t, UTC_TIMESTAMP(),
                   DATE_ADD(UTC_TIMESTAMP(), INTERVAL :ttl SECOND))
           ON DUPLICATE KEY UPDATE
             model = VALUES(model),
             output_text = VALUES(output_text),
             created_at = VALUES(created_at),
             expires_at = VALUES(expires_at)""",
        {"k": key, "m": model, "t": text, "ttl": int(CACHE_TTL_MS / 1000)},
    )


def _is_anthropic_direct() -> bool:
    """True when GATEWAY_URL points at Anthropic's native API rather than
    an OpenAI-compatible gateway. We branch the request/response shape
    based on this."""
    return "api.anthropic.com" in (GATEWAY_URL or "")


async def _call_anthropic(prompt: str, model: str, timeout_s: float) -> dict[str, Any]:
    if not GATEWAY_KEY:
        raise RuntimeError("Anthropic key missing (LLM_GATEWAY_KEY)")
    # Anthropic accepts the bare model id without the 'anthropic/' prefix.
    bare_model = model.split("/", 1)[1] if model.startswith("anthropic/") else model
    headers = {
        "x-api-key": GATEWAY_KEY,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    body = {
        "model": bare_model,
        "max_tokens": 1024,
        "messages": [{"role": "user", "content": prompt}],
    }
    from app.utils.external_log import make_logged_client
    async with make_logged_client("anthropic", timeout=timeout_s) as client:
        r = await client.post(f"{GATEWAY_URL}/messages", headers=headers, json=body)
        if r.status_code >= 400:
            raise RuntimeError(f"anthropic {r.status_code}: {r.text[:200]}")
        data = r.json()
    blocks = data.get("content") or []
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
    usage = data.get("usage") or {}
    return {
        "text": text,
        "promptTokens": usage.get("input_tokens") or round(len(prompt) / 4),
        "completionTokens": usage.get("output_tokens") or round(len(text) / 4),
    }


async def _call_openai_compat(prompt: str, model: str, timeout_s: float,
                              base_url: str | None = None,
                              api_key: str | None = None) -> dict[str, Any]:
    """``base_url``/``api_key`` override the product gateway — the BYO-LLM
    path (2026-07-03). User keys are used in-flight only, never logged."""
    key = api_key or GATEWAY_KEY
    url = (base_url or GATEWAY_URL).rstrip("/")
    if not key:
        raise RuntimeError("LLM gateway key missing (LLM_GATEWAY_KEY or OPENAI_API_KEY)")
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    body = {"model": model, "messages": [{"role": "user", "content": prompt}]}
    from app.utils.external_log import make_logged_client
    async with make_logged_client("llm-gateway", timeout=timeout_s) as client:
        r = await client.post(f"{url}/chat/completions", headers=headers, json=body)
        if r.status_code >= 400:
            raise RuntimeError(f"gateway {r.status_code}: {r.text[:200]}")
        data = r.json()
    text = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
    usage = data.get("usage") or {}
    return {
        "text": text,
        "promptTokens": usage.get("prompt_tokens") or round(len(prompt) / 4),
        "completionTokens": usage.get("completion_tokens") or round(len(text) / 4),
    }


async def _call_gateway(prompt: str, model: str, timeout_s: float,
                        base_url: str | None = None,
                        api_key: str | None = None) -> dict[str, Any]:
    """Dispatch to Anthropic's native API or to an OpenAI-compat gateway
    based on GATEWAY_URL host. Caller doesn't need to know the difference.
    User overrides (BYO-LLM) always take the OpenAI-compat shape."""
    if base_url or api_key:
        return await _call_openai_compat(prompt, model, timeout_s,
                                         base_url=base_url, api_key=api_key)
    if _is_anthropic_direct():
        return await _call_anthropic(prompt, model, timeout_s)
    return await _call_openai_compat(prompt, model, timeout_s)


async def _user_override() -> dict[str, Any] | None:
    """BYO-LLM (2026-07-03): the active user's own provider config, or
    None → product gateway. Resolved per call from user_context, so no
    call site anywhere in the codebase needs to change."""
    try:
        from .user_context import current_uid
        uid = current_uid()
        if not uid:
            return None
        from . import user_llm
        return await user_llm.get_effective(uid)
    except Exception:  # noqa: BLE001
        return None


# Product policy (2026-07-03): when 1, users MUST bring their own LLM key —
# the product's funded gateway is never spent on subscriber traffic. The
# founder/dev box keeps 0 so system-context calls (no uid) still work.
REQUIRE_USER_LLM = os.getenv("ITB_REQUIRE_USER_LLM", "0") == "1"


async def llm(prompt: str, *, model: str | None = None,
              timeout_s: float | None = None, cache: bool = True) -> str:
    override = await _user_override()
    if override is None and REQUIRE_USER_LLM:
        from .user_context import current_uid
        if current_uid():  # a real user's context, not a system job
            raise RuntimeError(
                "no AI connected — add your own AI key in Settings → "
                "Account & connections (the product does not fund per-user "
                "AI usage). AI features are paused until then.")
    model = model or (override["model"] if override else DEFAULT_MODEL)
    timeout_s = timeout_s if timeout_s is not None else DEFAULT_TIMEOUT
    key = _sha(f"{model}::{prompt}")

    if cache:
        hit = await _read_cache(key)
        if hit:
            return hit

    if override is None:
        # Product-funded key → the product-wide daily budget applies.
        u = await _get_usage()
        if u["spentInr"] >= DAILY_BUDGET_INR:
            raise RuntimeError(
                f"llm: daily budget ₹{DAILY_BUDGET_INR} exhausted "
                f"(spent ₹{u['spentInr']:.2f}, {u['calls']} calls)."
            )

    last_err: Exception | None = None
    for attempt in range(3):
        try:
            r = await _call_gateway(prompt, model, timeout_s,
                                    base_url=override["base_url"] if override else None,
                                    api_key=override["api_key"] if override else None)
            if not r["text"]:
                raise RuntimeError("empty response from gateway")
            p = PRICING.get(model, DEFAULT_PRICING)
            est_inr = (r["promptTokens"] / 1000) * p["in"] + (r["completionTokens"] / 1000) * p["out"]
            if override is not None:
                # The user's own key → their own daily budget.
                from . import user_llm
                ok = await user_llm.check_and_bump_budget(
                    override["user_id"], est_inr, override["daily_budget_inr"])
                if not ok:
                    raise RuntimeError(
                        f"llm: your daily AI budget ₹{override['daily_budget_inr']:.0f} "
                        f"is used up for today — raise it in Settings → AI model.")
            else:
                await _bump_usage(est_inr)
            if cache:
                await _write_cache(key, r["text"], model)
            _HEALTH["ok"] += 1
            _HEALTH["lastOkAt"] = _dt.datetime.now(_dt.timezone.utc).isoformat()
            return r["text"]
        except Exception as e:
            last_err = e
            if attempt < 2:
                await asyncio.sleep(1 * (attempt + 1))
    _HEALTH["fail"] += 1
    _HEALTH["lastErr"] = str(last_err)[:200]
    _HEALTH["lastErrAt"] = _dt.datetime.now(_dt.timezone.utc).isoformat()
    raise RuntimeError(f"llm: failed after 3 attempts — {last_err}")


_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$")


async def llm_json(prompt: str, **opts: Any) -> Any:
    wrapped = f"{prompt}\n\nReply with ONLY a JSON object, no prose, no markdown fences."
    raw = await llm(wrapped, **opts)
    cleaned = _FENCE_RE.sub("", raw).strip()
    try:
        return json.loads(cleaned)
    except Exception:
        raise RuntimeError(f"llmJson: response was not JSON: {cleaned[:200]}")
