# Request to Samco infra — market-data gRPC service details

**To:** Samco platform / infra team
**From:** paper-trade-api team
**Date:** 2026-06-02
**Subject:** Market-data gRPC service — onboarding paper-trade-api as a client

---

Hi team,

We're moving the paper-trade-api away from the REST middleware for market-data
reads (quotes, candles, option chains, expiries, symbol search) and onto a
gRPC connection — same pattern as our existing `watchlist-grpc` integration.
The goal is to cut middleware call volume (yesterday's Grafana spike hit
122k requests / 12h for a single user) and align with how other Samco
backends already consume internal services.

To finish wiring this up I need the following details. Items in **bold** are
hard blockers — coding can't start without them.

## 1. **`.proto` file** for the market-data service

Or a pointer to the proto repo / location. We've drafted a placeholder
`market_data.proto` mirroring our REST shape (in our project at
`proto/market_data.proto`), but yours is the source of truth — we'll
replace ours with it and regenerate stubs.

Expected RPCs (one each, equivalent to our current REST callsites):

- `GetMultiQuote` — batch LTP / change% for N tokens
- `GetCandles` — historical / intraday OHLCV bars
- `GetOptionChain` — strike chain for (underlying, expiry)
- `GetExpiryList` — expiry list for an underlying
- `Search` — symbol master search (token resolution)

If the service is split across multiple gRPC services (e.g. quote vs chart),
that's fine — just let us know which service hosts which RPC.

## 2. **Host + port**

Following the `watchlist-grpc.config.host = watchlist-grpc.example.invalid` /
`port = 9088` convention, we've assumed:

- Host: `market-data-grpc.example.invalid`
- Port: `9088`

Please confirm both, especially if there are separate environments
(dev / beta / prod) with different hosts.

## 3. **Authentication scheme**

How does the client authenticate per-RPC?

- API key in gRPC metadata (`x-api-key: <key>`)? — what's the key name?
- Bearer token in `authorization` metadata?
- mTLS with client certs?
- Reused Samco session token?

If we issue keys per consumer, please share the workflow to request one
for `paper-trade-api` (dev, beta, prod).

## 4. **TLS certificate / trust anchor**

- Is the service exposed over plain TLS (system CA bundle is enough)?
- Or does it use Samco's internal CA — in which case we need the root cert
  added to the channel's trust store.

## 5. Rate limits (nice-to-know)

- Per-consumer rate limit on `GetMultiQuote`? We plan to call it once every
  2 s with all currently-tracked tokens (~50–200 tokens per call during
  market hours).
- Any token-set size cap per request?
- Any retry guidance beyond gRPC's standard `UNAVAILABLE` / `DEADLINE_EXCEEDED`?

## 6. Behaviour parity with REST (sanity check)

- Does the gRPC service surface the same set of underlyings as the REST
  middleware (NIFTY indices, F&O stocks, MCX commodities)?
- Are option-chain snapshots identical (same strike list, same OI/vol values)?
- Are candles identical resolution-by-resolution (1MIN, 5MIN, 15MIN, 30MIN,
  60MIN, 1D)?

---

## What we'll do on receipt

Within a day of getting items 1–4 we'll:

1. Drop your `.proto` into our repo
2. Regenerate Python stubs (`scripts/gen_protos.sh`)
3. Run our validation harness (`scripts/validate_samco_grpc.py`) — opens the
   channel, calls `GetMultiQuote(["-21"])`, prints the NIFTY LTP. If that
   works end-to-end, we're cleared to start Phase 1 (the puller + local
   replica).

Happy to jump on a 15-min sync if any of this is easier to walk through live.

Thanks,
paper-trade-api team
