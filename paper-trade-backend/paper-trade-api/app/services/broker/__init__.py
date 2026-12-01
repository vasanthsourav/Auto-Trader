"""Broker abstraction — bring-your-own Trade API. (2026-07-03, Phase 1)

Every subscriber connects THEIR broker account; the engine talks to a
BrokerAdapter, never to a specific broker. Samco is the first adapter
(it wraps the existing samco3 module); adding Zerodha/Upstox/etc. means
one new file implementing the same five methods — nothing else changes.

Live-money execution additionally requires BOTH:
  • the product-wide switch (entitlements.LIVE_TRADING_ENABLED — stays
    off until SEBI RA registration + exchange empanelment are complete)
  • the user's own explicit live opt-in on a proven paper record.
Until then every adapter runs in paper mode: real quotes, simulated fills.
"""

from .registry import adapter_for, get_broker_config, set_broker_config, remove_broker_config  # noqa: F401
from .base import BrokerAdapter  # noqa: F401
