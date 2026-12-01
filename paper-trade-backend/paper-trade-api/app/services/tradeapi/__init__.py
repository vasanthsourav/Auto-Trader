"""Samco Trade API (public, https://tradeapi.samco.in) — the only broker
integration in the self-hosted build. Docs: https://docs-tradeapi.samco.in/

  instruments  ScripMaster directory: engine symbols <-> contract ids <-> the
               Trade API's tradingSymbol/exchange pairs (offline, no API calls)
  client       HTTP, session tokens, per-endpoint rate limits
  mapping      every response-field mapping, in ONE place (the docs disagree
               with themselves in places; fix shapes here, nowhere else)
"""
