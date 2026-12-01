"""Live sleeve — REAL-money trading, fully isolated from paper (2026-07-08).

A parallel trading path that places real orders on the user's actual Samco
account via the broker order API. It reuses ONLY the signal generation + entry-gate
*discipline*; it never touches paper_broker, spread_broker, auto_trader, or the
paper `profile`/corpus. Its capital is the account's REAL available funds
(fundsws `avlToTrade`), its settings/goals are separate (`live_settings`), and
every real order is logged in its own book (`live_orders`).

Safety posture: the sleeve is OFF by default (per-user kill switch). Even when
on, a real order needs the env master switch, dry-run OFF, an authorised +
fresh session, and it must pass the same entry gates as paper plus the sleeve's
own tight caps (per-trade risk, max orders/day, day loss cap).
"""
