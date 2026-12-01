# Green Book — AI-assisted paper-trading desk for Indian F&O and MCX

A research and **paper-trading** platform: an AI news analyst reads market news,
signal generators propose option trades on NSE/BSE indices, stocks and MCX
commodities, a gate stack decides which ones to take, and an exit engine manages
every position — all on simulated money, with every decision and its
counterfactual recorded so the strategy can be judged on evidence.

> **Paper trading only. Not investment advice.** Nothing here is a
> recommendation to buy or sell any security. Results shown by the app are
> simulated. This is an independent personal project.

## What's inside

| Part | Path | Stack |
|---|---|---|
| Trading brain (API, signals, gates, exits, scheduler) | `paper-trade-backend/paper-trade-api` | Python 3.12, FastAPI, APScheduler, MySQL |
| Trading terminal (UI) | `trade-terminal` | React, TypeScript, Vite |
| Ops (process supervisor, daily prep, studies) | `ops` | Python, shell, macOS launchd |

Highlights:

- **News → impact → trade.** An LLM judges each headline's impact on Indian
  markets; candidates must be named by the news to trade.
- **Every refusal is recorded.** Refused candidates are tracked to what they
  *would* have done, so each gate has to earn its place (`shadow_trades`).
- **Risk in R.** Every paper trade is sized to a fixed rupee risk at its stop, and
  strategies are scored per unit of risk, not by raw rupees.
- **A/B tests between accounts.** Exit rules (e.g. a proportional profit lock) run
  on one account against an otherwise identical control.
- **Data-integrity guards.** Paper fills must sit inside the market's real price
  range; stale feeds are detected instead of trusted.
- **Why it traded, why it didn't.** For any day: every candidate, the rule that
  refused it and why, what the taken trades did and the news behind them, what
  each refused one would have done, and whether each rule earned its place.
- **Exit engineering you can test.** The exit decision is one pure function. A
  golden-day test replays recorded price paths and fails if any exit changes, and
  `ops/exit_stress.py` runs any exit setting over thousands of realistic paths
  (block bootstrap through the real exit code) so settings are compared on evidence.
- **Built to survive the real world.** One engine per database (a second copy
  waits on standby), missed square-offs settle at the scheduled minute's price,
  every scheduled job reports failures and overdue runs on `/api/health`.
- **Expiry-day tooling.** Same-day expiry report, and a record-only trend
  (opening-range breakout) study with real option prices.

## Market data

Quotes, option chains and candles come from the **Samco API** (your own Samco
login). No other market-data service is required.

## Running locally

1. MySQL 8 with an empty `india_trade_brain` database.
2. `cp ops/local.env.example ops/local.env` and fill in values; secrets go in
   environment variables (`DB_PASSWORD`, `SESSION_SECRET`, `DB_ENCRYPTION_KEY`,
   `LLM_GATEWAY_URL` / `LLM_GATEWAY_KEY` for any OpenAI-compatible endpoint).
3. Backend:
   ```bash
   cd paper-trade-backend/paper-trade-api
   python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
   set -a; source ../../ops/local.env; set +a
   .venv/bin/python main.py            # serves on :3032
   ```
4. Frontend: `cd trade-terminal && cp .env.example .env && npm install && npm run dev` (:3000)
5. Tests: `cd paper-trade-backend/paper-trade-api && .venv/bin/python -m pytest -q -o addopts=""`

Real-money execution code exists but is **off by default** and gated by
database switches; this repository is intended for paper trading and research.
Orders sent through a broker API fall under SEBI's retail algorithmic trading
framework (in force for all brokers from 1 April 2026): use it only for your own
account, through your own API key, and check your broker's requirements first.

## Development

- Tests: `cd paper-trade-backend/paper-trade-api && python -m pytest -q -o addopts=""`
- Secret scan before every commit: `python3 ops/scan_secrets.py .` — or install the
  hook once with `sh ops/install-hooks.sh`.
- CI (`.github/workflows/ci.yml`) runs the secret scan (including full history),
  backend tests, the frontend build and both Docker images on every push.
- Changing exit behaviour on purpose: regenerate the golden file with
  `UPDATE_GOLDEN=1 python -m pytest tests/test_golden_exit_replay.py` and review the diff.
