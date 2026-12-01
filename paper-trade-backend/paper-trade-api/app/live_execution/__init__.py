"""Live (REAL-MONEY) order execution — deliberately separate from paper.

Structure (2026-07-07): the paper engine (app/services/paper_broker) simulates
fills; THIS package is the ONLY code that can send a real order to the broker.
Kept in its own folder so the real-money path is easy to find, review, and
gate, and never entangled with the paper flow.

Safety, by construction — a real order fires ONLY when ALL of these hold:
  1. Master switch ON        — env ITB_LIVE_EXECUTION_ENABLED=1 (default 0).
  2. Caller is authorised    — uid in ITB_LIVE_ALLOWLIST (your account, "me
                               now"), OR passes the product 3-key gate later
                               (execution.live_ready — product flag + opt-in +
                               proven record).
  3. Order API configured    — Samco's real order mutation is supplied
                               (config.ORDER_MUTATION); until then place_order
                               raises, so nothing malformed can ever be sent.
  4. Not dry-run             — ITB_LIVE_DRY_RUN=1 logs the intended order and
                               returns without sending (safe wiring test).

execution.place_order() is the single choke point that calls into here.
"""
from __future__ import annotations

from .config import DRY_RUN, in_allowlist, master_enabled
from .samco_orders import place_order
from .toggle import is_on as toggle_on
from .toggle import status as live_status

__all__ = ["master_enabled", "in_allowlist", "place_order", "DRY_RUN",
           "toggle_on", "live_status"]
