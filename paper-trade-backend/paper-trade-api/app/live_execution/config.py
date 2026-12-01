"""Live-execution configuration — every real-money switch in one place.

ALL default to the safe/off value. Turning real orders on is a deliberate,
auditable act (set the env vars), never an accident.
"""
from __future__ import annotations

import os

# ── Master switch — the single kill switch for ALL real-money orders. ──
# Off by default. While 0, place_order() always refuses to send.
MASTER_ENABLED = os.getenv("ITB_LIVE_EXECUTION_ENABLED", "0") == "1"

# ── Dry-run — log the order that WOULD be placed and return, without
# sending. Lets you verify the whole path end-to-end with zero risk. ──
DRY_RUN = os.getenv("ITB_LIVE_DRY_RUN", "1") == "1"     # default ON (safe)

# ── Personal allowlist ("me now") — comma-separated uids permitted to
# trade real money ahead of the product-wide 3-key gate. Empty by default. ──
_ALLOWLIST = {u.strip().upper() for u in
              os.getenv("ITB_LIVE_ALLOWLIST", "").split(",") if u.strip()}

# ── Samco Trade-API order endpoint — the REST URL the order client POSTs to,
# authenticated with the user's pasted access token (see broker_token.py).
# Defaults to Samco's documented order endpoint; override to match your
# environment (e.g. a beta host). The token is per-user; this is the URL. ──
ORDER_URL = os.getenv("ITB_SAMCO_ORDER_URL",
                      "https://tradeapi.samco.in/order/placeOrder")
# Header name that carries the access token (Samco Trade API uses x-session-token).
ORDER_TOKEN_HEADER = os.getenv("ITB_SAMCO_ORDER_TOKEN_HEADER", "x-session-token")

# V3.2 session-token endpoint — POST {apiKey, apiSecret} → {sessionToken}.
# The dashboard's apiKey/apiSecret are already AES-encrypted, so they're sent
# as-is (per Samco's SDK sample). The calling server IP must be registered.
SESSION_TOKEN_URL = os.getenv("ITB_SAMCO_SESSION_URL",
                              "https://tradeapi.samco.in/session/token")


# Optional order relay — when set, the order is POSTed to this relay (running
# on a VM with a Samco-registered fixed IP) instead of directly to Samco, so
# the order exits from that IP. Solves the shared-office-IP problem. See
# ops/order_relay.py + ops/ORDER-RELAY.md.
ORDER_RELAY_URL = os.getenv("ITB_SAMCO_ORDER_RELAY", "")       # e.g. http://<vm-ip>:8088/relay/order
ORDER_RELAY_SECRET = os.getenv("ITB_RELAY_SECRET", "")


def master_enabled() -> bool:
    return MASTER_ENABLED


def in_allowlist(uid: str) -> bool:
    return bool(uid) and uid.upper() in _ALLOWLIST


def order_api_configured() -> bool:
    return bool(ORDER_URL)
