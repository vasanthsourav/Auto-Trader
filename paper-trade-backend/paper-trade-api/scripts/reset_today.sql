-- reset_today.sql
--
-- Wipe TODAY's paper-trade state and resync the corpus row so cumulative
-- balances match the remaining trade table. Safe to run while the
-- auto-trader is alive — single transaction so no in-flight race.
--
-- What this clears (TODAY only, identified by UTC date = CURDATE):
--   * paper_positions WHERE status='OPEN' AND DATE(entry_time)=CURDATE()
--   * active_trade_monitors WHERE DATE(entry_time)=CURDATE()
--   * paper_trades WHERE DATE(exit_time)=CURDATE() OR (exit_time IS NULL AND DATE(created_at)=CURDATE())
--   * paper_orders WHERE DATE(created_at)=CURDATE()
--
-- What this preserves:
--   * Historical paper_trades from prior days
--   * equity_curve_points (the daily-rollover snapshots)
--   * strategies + their settings (active/paused/dd_baseline_at)
--   * users / corpus_milestones / audit_log / strategy_signals
--   * starting_capital (it's a fixed config, not derived)
--
-- What this resyncs:
--   * corpus_accounts.realised_pnl_total = SUM(remaining paper_trades.pnl)
--   * corpus_accounts.current_corpus     = starting_capital + realised_pnl_total
--   * corpus_accounts.peak_corpus        = GREATEST(starting_capital, current_corpus)
--   * corpus_accounts.realised_pnl_today = 0  (clean slate for the day)
--   * corpus_accounts.trades_today       = 0
--   * corpus_accounts.consecutive_losses = 0
--   * corpus_accounts.peak_total_pnl_today + day_peak_lock_* = 0 / NULL
--   * strategies.dd_baseline_at = NOW (drawdown circuit gets a fresh window)
--   * strategies.max_drawdown_pct = 0 (cached value; live JOIN recomputes)
--
-- Why the resync matters: paper_broker.apply_realised_pnl writes to
-- corpus_accounts trade-by-trade. A raw DELETE FROM paper_trades does
-- NOT undo those writes, so without the resync the corpus row drifts
-- away from SUM(paper_trades.pnl) and the dashboard P&L tiles show
-- stale numbers. Incident 2026-05-25.
--
-- Run:
--   mysql -u root --password= india_trade_brain < scripts/reset_today.sql
--
-- One-liner (from repo root):
--   /opt/homebrew/opt/mysql/bin/mysql -u root --password= india_trade_brain < paper-trade-api/scripts/reset_today.sql

START TRANSACTION;

DELETE FROM paper_positions
 WHERE status = 'OPEN' AND DATE(entry_time) = CURDATE();

DELETE FROM active_trade_monitors
 WHERE DATE(entry_time) = CURDATE();

DELETE FROM paper_trades
 WHERE DATE(exit_time) = CURDATE()
    OR (exit_time IS NULL AND DATE(created_at) = CURDATE());

DELETE FROM paper_orders
 WHERE DATE(created_at) = CURDATE();

-- Per-day counters + day-peak lock state.
UPDATE corpus_accounts SET
  realised_pnl_today          = 0,
  trades_today                = 0,
  consecutive_losses          = 0,
  peak_total_pnl_today        = 0,
  peak_total_pnl_at           = NULL,
  day_peak_lock_tripped       = 0,
  day_peak_lock_tripped_at    = NULL,
  day_peak_lock_reason        = NULL,
  day_peak_lock_dom_side      = NULL,
  day_peak_lock_nifty_chg_pct = NULL,
  last_updated                = UTC_TIMESTAMP();

-- Cumulative resync from the (now smaller) paper_trades table.
UPDATE corpus_accounts c
JOIN (
  SELECT user_id, COALESCE(SUM(pnl), 0) AS sum_pnl
    FROM paper_trades GROUP BY user_id
) t ON t.user_id = c.user_id
SET
  c.realised_pnl_total = t.sum_pnl,
  c.current_corpus     = c.starting_capital + t.sum_pnl,
  c.peak_corpus        = GREATEST(c.starting_capital,
                                  c.starting_capital + t.sum_pnl);

-- Drawdown circuit: fresh window for every active strategy, clear
-- the cached max-DD on the row (live JOIN recomputes from trades).
UPDATE strategies SET
  dd_baseline_at   = UTC_TIMESTAMP(),
  max_drawdown_pct = 0
 WHERE status = 'active';

COMMIT;

-- ── Verify ────────────────────────────────────────────────────────────
SELECT 'paper_positions OPEN today'        AS label, COUNT(*) AS n FROM paper_positions WHERE status='OPEN' AND DATE(entry_time)=CURDATE();
SELECT 'paper_trades today',                COUNT(*)        FROM paper_trades WHERE DATE(exit_time)=CURDATE() OR (exit_time IS NULL AND DATE(created_at)=CURDATE());
SELECT 'paper_orders today',                COUNT(*)        FROM paper_orders WHERE DATE(created_at)=CURDATE();
SELECT 'active_monitors today',             COUNT(*)        FROM active_trade_monitors WHERE DATE(entry_time)=CURDATE();
SELECT user_id, starting_capital, current_corpus, realised_pnl_total, realised_pnl_today, peak_corpus FROM corpus_accounts;
