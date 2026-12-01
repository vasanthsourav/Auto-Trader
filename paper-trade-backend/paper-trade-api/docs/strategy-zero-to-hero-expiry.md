# Strategy spec — Zero→Hero Expiry Call (0DTE OTM momentum)

**Status:** design / not yet wired. **Author intent:** buy cheap OTM index options on
expiry day in the direction of momentum, scale out at 2×, trail the runner. Low
win-rate, high-payoff convexity trade. **Ship paper-only first**, then live with a
tiny fixed ticket.

> ⚠️ This is a lottery-ticket-when-hot trade, not an every-expiry trade. The edge is
> entirely in **timing + strike + exit discipline**, not in direction-guessing. All
> numbers below are **starting values to backtest**, not gospel.

---

## 1. Identity
- `strategy_key`: `zero_to_hero_expiry`
- `segment`: index options (NFO/BFO), **cash-settled** — no assignment risk
- `side`: **BUY only** (long CE or long PE, momentum-aligned). Never sell, never spread.
- `direction`: with the index trend only (reuse `_check_dont_fight_index`).

## 2. Universe & expiry gate
- **Only fires on an expiry day**, and only for the index that expires **that day**
  (staggered weekly calendar). Gate on a `is_expiry_day(index)` check off ScripMaster.
- **Preferred instruments (high-beta first):** `BANKNIFTY`, `SENSEX` ≫ `NIFTY`,
  `FINNIFTY`. Bank/Sensex give the range that makes a 3–5× possible; Nifty rarely does.
- Config: `zh_indices: ["BANKNIFTY", "SENSEX"]` (start narrow; widen after data).

## 3. Time gate (most important variable)
Expiry theta is brutal — only trade the windows where gamma pays for it.

| Window (IST) | Allow? | Why |
|---|---|---|
| 09:20–10:30 | ✅ conditional | opening trend, only on a clean breakout |
| 10:30–13:30 | ❌ **blocked** | midday chop = pure theta bleed |
| **13:30–15:00** | ✅✅ **primary** | power hour — gamma peaks, moves go violent |
| 15:00–15:15 | ⚠️ scalp only | pin fight; tight, small |
| ≥ 15:15 | ❌ **no new entry** | hard cutoff |

Config: `zh_entry_windows: [["09:20","10:30"], ["13:30","15:00"]]`,
`zh_hard_entry_cutoff: "15:15"`. Reuse `market_hours.entry_allowed` + a strategy-local
window check.

## 4. Regime / context filter (skip the graveyard days)
Fire **only** when the day can actually trend:
- **Index momentum present**: |intraday change| ≥ `zh_min_index_move_pct` (e.g. **0.35%**)
  in the trade direction, AND price beyond VWAP on the trade side.
- **Not pinned**: spot not within `zh_pin_band_pct` (e.g. **0.15%**) of the max-pain
  strike (from the option chain). A pinned expiry kills OTM.
- **Vol floor**: skip dead-low-VIX days — `zh_min_vix` (e.g. **12**), or a realized-range
  proxy if VIX unavailable.
- **Trend, not range**: `regime_classified` (already in the engine) must be `TREND`/
  directional, not `MIXED`/`RANGE`.

## 5. Strike selection (the sweet spot)
Not too far (never moves), not too near (no hero multiple).
- **Primary rule — delta band:** pick the OTM strike with **delta ∈ [0.08, 0.20]** in the
  momentum direction (CE for up, PE for down).
- **Fallback if greeks unavailable — premium band:** cheapest liquid strike with
  **premium ∈ [₹8, ₹30]** and **~0.7–1.2% OTM**.
- **Liquidity guard:** reject if bid-ask spread > `zh_max_spread_pct` (e.g. **8%**) or
  OI/volume below a floor — far-OTM illiquid strikes trap you on exit.
- **OI confirmation (bonus):** prefer strikes where **writers are unwinding** (CE OI
  falling into an up-move = trapped sellers = fuel).

Config: `zh_delta_band: [0.08, 0.20]`, `zh_premium_band: [8, 30]`,
`zh_max_spread_pct: 8`.

## 6. Entry triggers (all must hold)
Never buy "because it's cheap." Require the stack:
1. Expiry day ✅ + inside a `zh_entry_window` ✅ + before `zh_hard_entry_cutoff` ✅
2. Regime filter (§4) passes ✅
3. **Level break in trade direction**: spot breaks opening-range high/low **or** reclaims/
   loses VWAP **or** takes day-high/low — impulsive, not grinding.
4. Momentum not exhausted (RSI not extreme against continuation; VWAP slope aligned).
5. Direction aligned with index (`_check_dont_fight_index` passes).
6. Strike passes §5 (band + liquidity).

## 7. Sizing / cash allotment ("you will lose 100% sometimes")
- **Fixed small ticket per attempt:** `zh_ticket_inr` (e.g. **₹1,500–3,000**), NOT
  risk-based sizing — the whole premium is the risk.
- **Attempt cap per expiry:** `zh_max_attempts: 3`.
- **Per-expiry loss cap:** `zh_day_loss_cap_inr` (e.g. **₹6,000**) — 2–3 losers and done.
- **No averaging down. No revenge re-entry** after a stop.
- Sits under the sleeve's existing `dayLossCapInr` and `maxOrdersPerDay` as an extra,
  tighter cap.

## 8. Targets + trailing (the 2×/3× ask)
- **Scale out 50% at 2×** (`zh_scale_pct: 0.5`, `zh_scale_at: 2.0`).
- **Trail the remaining 50%** with a ratcheting stop: after 2×, stop = **peak − 25–30%**,
  never moving down (`zh_trail_buffer_pct: 27`), floored to lock ≥ **2×** on the runner
  (`zh_trail_floor_mult: 2.0`).
- **Trailing target** (let a 3×/5× run): once trailing is active the fixed target is
  removed and the trail carries it — your monitor already implements "trailing target".
- Maps to the per-position knobs we shipped today: set `targetPct` = 100 (2×), high
  `trailActivatePct`, `trailBufferPct` ≈ 27, `trailFloorPct` to lock 2×.

## 9. Stop-loss (cheap-option stops)
Use **level-based primary + backups** (% stops are noise on ₹10 options):
- **Underlying-level stop (primary):** exit if spot loses the breakout level — the
  *thesis* is dead, ignore the premium wick.
- **Time stop:** if not up ≥ `zh_timestop_mult` (e.g. **1.3×**) within
  `zh_timestop_min` (e.g. **12 min**), exit — theta is winning.
- **Premium floor (backstop):** hard `-45%` cap.

## 10. Exit / square-off (the traps)
- **Hard square-off by 15:15** (`zh_squareoff: "15:15"`) — reuse the EOD force-squareoff.
- **Never hold ITM to expiry** — the **STT trap**: STT on ITM settlement is 0.125% of full
  contract value, not premium, and can erase the profit. Add a hard rule: if the position
  is ITM and time ≥ 15:10, **force-sell immediately**, regardless of target/trail.
- Prefer **limit exits** on illiquid strikes to avoid slippage giving back the gain.

## 11. Expectancy (be honest)
~**20–30% win-rate, 3–5× payoff.** Positive expectancy **only** with the discipline above:
small tickets, level stops, mandatory 2× scale-out, hard cutoff, STT guard. One 5× pays
for four full losers; lose the discipline and theta + slippage + STT drag turns it
negative.

## 12. How it plugs into the engine
| Piece | Where it lives | Change |
|---|---|---|
| Signal generation | `app/services/signals.py` (new `zero_to_hero` source) | new candidate builder: expiry+window+regime → strike picker |
| Direction filter | existing `_check_dont_fight_index` | reuse |
| Strike picker | new helper (delta/premium band + liquidity) | new |
| Entry gates | `app/services/entry.py` / `auto_trader.py` | add window + attempt-cap + regime gates |
| Sizing | fixed ticket path | new `zh_ticket_inr` sizer (bypass risk-based) |
| Targets/trail | live monitor (`trader.py`) — per-position SL/target/trail | reuse (shipped 2026-07-27) |
| Square-off + STT guard | EOD squareoff + new ITM-force-sell rule | small add |
| Config | live-sleeve settings / a `zh_*` block | new knobs |

## 13. Validation before live
1. **Backtest** on the last ~20 expiries per index (`backtest-engine`): win-rate, avg
   multiple, max consecutive losers, expiry-day P&L distribution, slippage sensitivity.
2. **Paper-only** for ≥ 4–6 real expiries; compare fills/slippage vs backtest.
3. **Go live tiny**: one `zh_indices` name, `zh_ticket_inr` at the floor, `zh_max_attempts:
   1`, watch 3–4 expiries, then scale.

## 14. Open questions to resolve
- Greeks source for the delta band — does the chain feed give per-strike delta, or do we
  compute (Black-76) from IV?
- Max-pain computation — do we have full-chain OI at signal time?
- Opening-range / VWAP — available intraday from the arya feed, or need Samco charts?
- Exact STT/brokerage model for the expectancy sim.
