"""Loads a YAML config file and validates it against the Pydantic Config model.

Mirrors `samco-team/llm-gateway-api/config/config_loader.py`. Secrets are
layered in from env vars after the YAML parse — never store passwords or
HMAC keys in committed YAML.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import yaml

from .models.config import Config

ALLOWED_ENVS = {"dev", "selfhost"}
ALIASES = {"development": "dev", "docker": "selfhost"}


def _resolve_env(env: str | None) -> str:
    raw = (env or "dev").lower().strip()
    v = ALIASES.get(raw, raw)
    if v not in ALLOWED_ENVS:
        sys.stderr.write(
            f"[config] Invalid APP_PROFILE='{raw}'. Must be one of: dev | selfhost.\n"
        )
        sys.exit(1)
    return v


def load_config(env: str = "dev") -> Config:
    """Load `config/<env>.yaml` and overlay env-var secrets onto the result."""
    env = _resolve_env(env)
    config_file = Path(__file__).parent / f"{env}.yaml"
    if not config_file.exists():
        raise FileNotFoundError(f"Configuration file not found: {config_file}")

    with open(config_file, "r") as f:
        config_data = yaml.safe_load(f) or {}

    config = Config(**config_data)

    # ── Secrets from env vars (never committed) ───────────────────────
    if v := os.getenv("DB_PASSWORD"):
        config.database.password = v
    if v := os.getenv("DB_HOST"):
        config.database.host = v
    if v := os.getenv("DB_USER"):
        config.database.user = v
    if v := os.getenv("DB_NAME"):
        config.database.database = v
    if v := os.getenv("DB_PORT"):
        config.database.port = int(v)

    if v := os.getenv("SESSION_SECRET"):
        config.auth.session_secret = v
    if v := os.getenv("DB_ENCRYPTION_KEY"):
        config.auth.db_encryption_key = v

    if v := os.getenv("LLM_GATEWAY_KEY") or os.getenv("OPENAI_API_KEY"):
        config.llm.gateway_key = v
    if v := os.getenv("LLM_GATEWAY_URL") or os.getenv("OPENAI_BASE_URL"):
        config.llm.gateway_url = v
    if v := os.getenv("LLM_MODEL"):
        config.llm.default_model = v

    # macOS Keychain vault fallback (2026-07-14) — prefer the login Keychain over
    # a plaintext env file for the LLM key, so it need not sit on disk. Only fires
    # when the env didn't already supply it (e.g. a direct `python main.py` that
    # didn't source ops/load-secrets.sh). No-op off macOS / when not stored.
    if not config.llm.gateway_key:
        import platform
        if platform.system() == "Darwin":
            try:
                import subprocess
                out = subprocess.run(
                    ["security", "find-generic-password", "-s", "greenbook",
                     "-a", "llm_gateway_key", "-w"],
                    capture_output=True, text=True, timeout=5)
                if out.returncode == 0 and out.stdout.strip():
                    config.llm.gateway_key = out.stdout.strip()
            except Exception:  # noqa: BLE001 — vault is best-effort
                pass

    # Market-data source (2026-12-01). The committed default is the Samco API
    # alone; ARYA_ENABLED=1 (set in ops/local.env) turns the local arya replica
    # back on for this machine only.
    if (v := os.getenv("ARYA_ENABLED")) is not None and v.strip() != "":
        config.arya.enabled = v.strip().lower() in ("1", "true", "yes", "on")

    if v := os.getenv("CORS_ORIGINS"):
        config.cors.origins = [o.strip() for o in v.split(",") if o.strip()]

    if v := os.getenv("DASHBOARD_PORT"):
        config.server.port = int(v)
    if v := os.getenv("BIND_HOST"):
        config.server.host = v

    # ── Required-secret validation per env ────────────────────────────
    # Each entry maps the env-var name (for the error message) to the
    # resolved value after YAML + env-var layering. A field is satisfied
    # if EITHER source supplied a non-empty value — so YAML defaults can
    # stand on their own when a Secret isn't wired up yet.
    required: dict[str, list[tuple[str, str]]] = {
        "dev": [],
        "selfhost": [
            ("DB_PASSWORD",       config.database.password),
            ("DB_ENCRYPTION_KEY", config.auth.db_encryption_key),
            ("SESSION_SECRET",    config.auth.session_secret),
        ],
        "beta": [
            ("DB_PASSWORD",       config.database.password),
            ("DB_ENCRYPTION_KEY", config.auth.db_encryption_key),
            ("SESSION_SECRET",    config.auth.session_secret),
        ],
        "prod": [
            ("DB_PASSWORD",       config.database.password),
            ("DB_ENCRYPTION_KEY", config.auth.db_encryption_key),
            ("SESSION_SECRET",    config.auth.session_secret),
            ("LLM_GATEWAY_KEY",   config.llm.gateway_key),
        ],
    }
    missing = [name for name, value in required[env] if not value]
    if missing:
        sys.stderr.write(
            f"[config] APP_PROFILE={env} requires these secrets: {', '.join(missing)}\n"
            f"[config] Provide them via config/{env}.yaml or env vars "
            f"(env var names: {', '.join(missing)}).\n"
        )
        sys.exit(1)

    return config
