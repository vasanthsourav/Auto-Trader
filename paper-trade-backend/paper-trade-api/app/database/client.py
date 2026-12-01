"""
MySQL connection pool + at-rest encryption + ad-hoc query helpers.

Single import point for the data layer. Schema is at `sql_files/`.
Local dev uses MySQL 5.7 image, prod uses 5.6+ (everything compatible).

AT-REST ENCRYPTION
   `samco_sessions.*_encrypted` columns hold AES-256-GCM ciphertexts.
   The key comes from env `DB_ENCRYPTION_KEY` on bootstrap and is mirrored
   into `app_secrets` (key='db_encryption_key') on first run so secondary
   processes / new boxes can pick it up from the DB. Rotate by writing a
   new row and restarting.

This module is the Python equivalent of `src/core/db.js` from the Node
codebase. Keeps the same encryption envelope format (IV(12) || tag(16)
|| ciphertext) so existing rows remain decryptable.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import datetime, timezone
from typing import Any, AsyncIterator

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from config.config_context import config

# ── Engine + session ─────────────────────────────────────────────────────

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def _build_url() -> str:
    """Build the SQLAlchemy URL from the loaded config singleton."""
    db = config.database
    return (f"mysql+aiomysql://{db.user}:{db.password}@{db.host}:{db.port}"
            f"/{db.database}?charset=utf8mb4")


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_async_engine(
            _build_url(),
            pool_size=10,
            max_overflow=5,
            pool_pre_ping=True,
            pool_recycle=3600,
            echo=False,  # set DB_ECHO=1 to debug SQL
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            get_engine(), expire_on_commit=False, class_=AsyncSession
        )
    return _session_factory


async def session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency / context manager. Use with `async with session()`."""
    async with get_session_factory()() as s:
        yield s


# ── Ad-hoc SQL helpers (for code that doesn't need an ORM session) ──────

async def query(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Execute a SELECT, return list of dicts (mirrors the Node `query()`)."""
    async with get_engine().connect() as conn:
        result = await conn.execute(text(sql), params or {})
        return [dict(row._mapping) for row in result.fetchall()]


async def query_one(sql: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
    rows = await query(sql, params)
    return rows[0] if rows else None


async def execute(sql: str, params: dict[str, Any] | None = None) -> int:
    """Execute INSERT/UPDATE/DELETE, return affected rowcount."""
    async with get_engine().begin() as conn:
        result = await conn.execute(text(sql), params or {})
        return result.rowcount


async def insert(sql: str, params: dict[str, Any] | None = None) -> int:
    """Run an INSERT and return the new row id.

    Use this instead of ``execute(sql) + query_one("SELECT LAST_INSERT_ID()")``
    — that pattern opens two separate connections and ``LAST_INSERT_ID()``
    is connection-local in MySQL, so it returned 0 erratically. This one
    pulls ``lastrowid`` from the same SQLAlchemy result and is reliable.
    """
    async with get_engine().begin() as conn:
        result = await conn.execute(text(sql), params or {})
        return int(result.lastrowid or 0)


async def close() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None


# ── At-rest encryption (AES-256-GCM) ────────────────────────────────────
# Envelope format: IV(12) || tag(16) || ciphertext, base64-encoded.
# Same shape as the Node `db.js` so existing samco_sessions rows decrypt.

_enc_key: bytes | None = None


def _derive_key(secret: str | bytes) -> bytes:
    """SHA-256 → 32-byte key. Same as Node `db.js` deriveKey()."""
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    return hashlib.sha256(secret).digest()


async def _load_encryption_key() -> bytes:
    global _enc_key
    if _enc_key is not None:
        return _enc_key

    # 1. Env bootstrap.
    env_key = config.auth.db_encryption_key
    # 2. DB override (rotated value persisted in app_secrets).
    db_key: str | None = None
    try:
        row = await query_one(
            "SELECT encrypted_value FROM app_secrets WHERE secret_key = :k",
            {"k": "db_encryption_key"},
        )
        if row:
            db_key = row["encrypted_value"]
    except Exception:
        # Table may not exist yet on a brand-new DB — that's fine, env wins.
        pass

    raw = db_key or env_key
    if not raw:
        raise RuntimeError("DB_ENCRYPTION_KEY not set in env or app_secrets")
    _enc_key = _derive_key(raw)
    return _enc_key


async def encrypt(plaintext: str | None) -> str | None:
    """AES-256-GCM. Returns base64 envelope `iv|tag|ct`, or None for None input."""
    if plaintext is None:
        return None
    key = await _load_encryption_key()
    aesgcm = AESGCM(key)
    iv = secrets.token_bytes(12)
    ct_with_tag = aesgcm.encrypt(iv, str(plaintext).encode("utf-8"), None)
    # cryptography puts tag at the end of ciphertext; we keep Node's
    # explicit IV||TAG||CT layout so existing rows stay readable.
    ct, tag = ct_with_tag[:-16], ct_with_tag[-16:]
    envelope = iv + tag + ct
    return base64.b64encode(envelope).decode("ascii")


async def decrypt(envelope: str | None) -> str | None:
    """Reverse of `encrypt`. Returns None on tamper / wrong key."""
    if not envelope:
        return None
    key = await _load_encryption_key()
    aesgcm = AESGCM(key)
    try:
        buf = base64.b64decode(envelope)
        if len(buf) < 28:
            return None
        iv, tag, ct = buf[:12], buf[12:28], buf[28:]
        plaintext = aesgcm.decrypt(iv, ct + tag, None)
        return plaintext.decode("utf-8")
    except Exception:
        return None


async def ensure_encryption_key_seeded() -> bool:
    """One-time setup: persist the env-supplied DB_ENCRYPTION_KEY into the
    `app_secrets` table so future starts can read it from the DB. Idempotent."""
    env_key = config.auth.db_encryption_key
    if not env_key:
        return False
    existing = await query_one(
        "SELECT secret_key FROM app_secrets WHERE secret_key = :k",
        {"k": "db_encryption_key"},
    )
    if existing:
        return False
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await execute(
        """INSERT INTO app_secrets (secret_key, encrypted_value, description, created_at, updated_at)
           VALUES (:k, :v, :d, :t, :t)""",
        {
            "k": "db_encryption_key",
            "v": env_key,
            "d": "AES-256-GCM key used to wrap samco_sessions.*_encrypted",
            "t": now,
        },
    )
    return True


# ── Session secret (cookie HMAC) — same bootstrap-from-DB pattern as the
#    encryption key. Stored ENCRYPTED in app_secrets with the AES key above.
#    First boot: env value seeds the row. Subsequent boots: env can be
#    removed; DB wins. Cached in `_session_secret` for synchronous cookie ops.

_session_secret: str | None = None


async def ensure_session_secret_seeded() -> bool:
    """Persist the env-supplied SESSION_SECRET into `app_secrets` (encrypted
    at rest with the AES key). Idempotent — does nothing if already stored."""
    env_secret = config.auth.session_secret
    if not env_secret:
        return False
    existing = await query_one(
        "SELECT secret_key FROM app_secrets WHERE secret_key = :k",
        {"k": "session_secret"},
    )
    if existing:
        return False
    encrypted = await encrypt(env_secret)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await execute(
        """INSERT INTO app_secrets (secret_key, encrypted_value, description, created_at, updated_at)
           VALUES (:k, :v, :d, :t, :t)""",
        {
            "k": "session_secret",
            "v": encrypted,
            "d": "HMAC-SHA256 secret signing the itb-uid auth cookie",
            "t": now,
        },
    )
    return True


async def load_session_secret() -> str:
    """Load + cache the cookie HMAC secret. DB takes precedence over env so
    rotating the row reaches every replica without redeploying."""
    global _session_secret
    if _session_secret is not None:
        return _session_secret
    db_value: str | None = None
    try:
        row = await query_one(
            "SELECT encrypted_value FROM app_secrets WHERE secret_key = :k",
            {"k": "session_secret"},
        )
        if row and row.get("encrypted_value"):
            db_value = await decrypt(row["encrypted_value"])
    except Exception:
        pass
    secret = db_value or config.auth.session_secret
    if not secret:
        raise RuntimeError(
            "SESSION_SECRET not set in env or app_secrets. "
            "On first deploy, set SESSION_SECRET env var so it can be seeded."
        )
    _session_secret = secret
    return _session_secret


def get_cached_session_secret() -> str:
    """Synchronous accessor for the secret. Must call `load_session_secret()`
    in lifespan before any cookie sign/verify happens."""
    if _session_secret is None:
        raise RuntimeError(
            "session_secret not loaded — call `await load_session_secret()` "
            "during lifespan startup before cookie operations."
        )
    return _session_secret
    return True
