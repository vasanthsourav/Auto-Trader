import re, json, pathlib

# extra columns = UPDATE-SET sweep (precise) + known SELECT-only columns.
# The broad bareword sweep was abandoned: it dumped alias/keyword noise onto
# `users` and blew past InnoDB's row-size limit.
_KW = set("""case when then else end and or not null round upper lower values now curdate true false
interval day int rows str float bool""".split())
_extra = {}
_upd = re.compile(r"UPDATE\s+([a-z_]+)\s+SET\s+(.*?)\s+WHERE", re.S | re.I)
_lhs = re.compile(r"([a-z_][a-z0-9_]*)\s*=")
for _f in pathlib.Path("app").rglob("*.py"):
    _t = _f.read_text(errors="ignore")
    for _m in _upd.finditer(_t):
        _tab = _m.group(1).lower()
        for _cm in _lhs.finditer(_m.group(2)):
            _c = _cm.group(1).lower()
            if _c not in _KW:
                _extra.setdefault(_tab, [])
                if _c not in _extra[_tab]:
                    _extra[_tab].append(_c)
# SELECT-only columns the app reads but never inserts/updates (found by testing).
_SELECT_ONLY = {
 "corpus_milestones": ["achieved_at"],
 "strategies": ["paused_at", "stopped_at", "started_at", "deleted_at"],
 "paper_orders": ["strategy_id"],
}
for _t, _cs in _SELECT_ONLY.items():
    _extra.setdefault(_t, [])
    for _c in _cs:
        if _c not in _extra[_t]:
            _extra[_t].append(_c)
extra = _extra

INSERT_COLS = {
 "users":"samco_uid, status, onboarded, created_at, updated_at",
 "user_profiles":"user_id, start_corpus, target_corpus, months, max_trades_per_day, success_threshold, index_threshold, sl_pct, target_pct, trail_activate_pct, trail_buffer_pct, trail_floor_pct, trail_target_buffer_pct, trading_days, total_return_pct, daily_target_pct, daily_target_inr, started_at, deadline_date, raw_json, created_at, updated_at",
 "corpus_accounts":"user_id, starting_capital, current_corpus, peak_corpus, realised_pnl_today, realised_pnl_total, trades_today, consecutive_losses, last_updated",
 "corpus_milestones":"user_id, milestone_order, target, label, achieved",
 "auto_modes":"user_id, enabled, armed_at, reason, updated_at",
 "strategies":"user_id, name, description, type, segment, status, allocation_mode, allocation_value, current_capital, peak_capital, realised_pnl, unrealised_pnl, max_drawdown_pct, rules_json, rms_overrides_json, source_prompt, llm_version, created_at, updated_at",
 "strategy_signals":"strategy_id, user_id, signal_id, symbol, side, conviction_pct, decision, reason_code, reason_text, resulting_trade_id, fired_at",
 "strategy_comments":"strategy_id, user_id, body, tag, created_at, updated_at",
 "paper_positions":"user_id, strategy_id, position_key, symbol, underlying, exchange, product, side, qty, lot_size, nifty_chg_pct_at_entry, conviction_pct, generator, entry_price, ltp, unrealised, thesis, meta_json, status, entry_time, raw_json, created_at, updated_at",
 "paper_trades":"user_id, strategy_id, trade_key, symbol, underlying, exchange, product, side, qty, lot_size, nifty_chg_pct_at_entry, conviction_pct, generator, entry_price, exit_price, entry_time, exit_time, exit_reason, pnl, thesis, meta_json, raw_json, created_at",
 "paper_orders":"user_id, order_number, symbol, exchange, side, qty, requested_price, ref_ltp, resolved_symbol, fill_price, order_type, product, status_message, paper, raw_json, created_at",
 "active_trade_monitors":"user_id, monitor_key, symbol, exchange, product, side, qty, thesis, nifty_chg_pct_at_entry, generator, entry_price, sl, target, trail_active, trail_sl, peak_ltp, trail_target_active, sl_loose_count, status, entry_time, created_at, updated_at",
 "holdings":"user_id, strategy_id, symbol, token, exchange, settled_qty, t1_qty, avg_buy_price, invested_value, status, created_at, updated_at",
 "holdings_movements":"holding_id, user_id, movement_type, qty_delta, price, cash_delta, paper_order_id, reason, ts",
 "backtests":"user_id, strategy_id, strategy_name, strategy_type, rules_json, start_date, end_date, timeframe, initial_capital, slippage_pct, status, created_at",
 "backtest_trades":"backtest_id, symbol, side, qty, entry_price, exit_price, entry_time, exit_time, exit_reason, pnl",
 "corporate_actions":"symbol, exchange, action_type, ex_date, ratio_from, ratio_to, amount_per_share, source, source_ref, notes, created_at, updated_at",
 "audit_log":"user_id, action, target_type, target_id, details_json, source, ts",
 "equity_curve_points":"user_id, curve_date, corpus, source, created_at",
 "samco_sessions":"user_id, secret_api_key_encrypted, access_token_encrypted, session_token_encrypted, token_uid, has_secret_key, authenticated, last_login, created_at, updated_at",
 "app_secrets":"secret_key, encrypted_value, description, created_at, updated_at",
 "calendar_events":"event_key, name, event_time, impact, category, source, added_at",
 "candle_history":"symbol, timeframe, t, o, h, l, c, vol, source",
 "fno_universe":"symbol, name, is_index, generated_at",
 "llm_cache_entries":"cache_key, model, output_text, created_at, expires_at",
 "llm_usage_daily":"usage_date, spent_inr, calls, updated_at",
 "macro_snapshots":"fetched_at, fetched_count, requested_count, stale, raw_meta",
 "macro_items":"snapshot_id, symbol, label, price, change_pct, raw_json",
 "news_items":"dedupe_key, source, region, title, url, summary, published_at, symbol, impact, sentiment, score, llm_scored, llm_reason, raw_json, created_at",
 "push_notification_events":"user_id, event_key, provider, title, message, priority, sent, results_json, created_at",
 "signals_cache":"user_id, generated_at, raw_json, created_at",
 "spot_history_points":"symbol, observed_at, price_value",
 "stream_health":"ts, market_open, running, tokens, updates, errors, age_s, sampled, moved, still_streak, verdict, fast_peak_tracked, fast_peak_ticks",
 "weekly_reviews":"user_id, generated_at, trades, wins, losses, win_rate, week_pnl, corpus, multiplier, milestones_achieved, raw_json",
 "position_advice_batches":"user_id, generated_at, advice_count",
}
uniques = {
 "users":[("uq_samco_uid","`samco_uid`")], "user_profiles":[("uq_user","`user_id`")],
 "corpus_accounts":[("uq_user","`user_id`")], "corpus_milestones":[("uq_user_ms","`user_id`, `milestone_order`")],
 "auto_modes":[("uq_user","`user_id`")], "paper_positions":[("uq_pos","`user_id`, `position_key`")],
 "paper_trades":[("uq_trade","`user_id`, `trade_key`")], "paper_orders":[("uq_order","`user_id`, `order_number`")],
 "active_trade_monitors":[("uq_mon","`user_id`, `monitor_key`")], "equity_curve_points":[("uq_curve","`user_id`, `curve_date`")],
 "samco_sessions":[("uq_user","`user_id`")], "app_secrets":[("uq_secret","`secret_key`")],
 "llm_usage_daily":[("uq_usage","`usage_date`")], "llm_cache_entries":[("uq_cache","`cache_key`")],
 "calendar_events":[("uq_event","`event_key`")], "news_items":[("uq_dedupe","`dedupe_key`")],
 "fno_universe":[("uq_symbol","`symbol`")], "candle_history":[("uq_candle","`symbol`, `timeframe`, `t`")],
}
EXPLICIT = {
 "t":"BIGINT","o":"DECIMAL(24,6)","h":"DECIMAL(24,6)","l":"DECIMAL(24,6)","c":"DECIMAL(24,6)","vol":"BIGINT",
 "price":"DECIMAL(24,6)","price_value":"DECIMAL(24,6)","change_pct":"DOUBLE","spent_inr":"DECIMAL(24,6)",
 "calls":"INT","week_pnl":"DECIMAL(24,6)","corpus":"DECIMAL(24,6)","multiplier":"DOUBLE","win_rate":"DOUBLE",
 "trades":"INT","wins":"INT","losses":"INT","score":"DOUBLE","advice_count":"INT","fetched_count":"INT",
 "requested_count":"INT","tokens":"BIGINT","updates":"BIGINT","errors":"BIGINT","age_s":"DOUBLE","priority":"INT",
 "milestones_achieved":"INT","fast_peak_ticks":"BIGINT","fast_peak_tracked":"INT","moved":"INT","still_streak":"INT",
 "snapshot_id":"BIGINT","is_index":"TINYINT(1)","stale":"TINYINT(1)","market_open":"TINYINT(1)","running":"TINYINT(1)",
 "sampled":"TINYINT(1)","has_secret_key":"TINYINT(1)","authenticated":"TINYINT(1)","llm_scored":"TINYINT(1)",
 "sent":"TINYINT(1)","event_time":"DATETIME","added_at":"DATETIME","generated_at":"DATETIME","fetched_at":"DATETIME",
 "published_at":"DATETIME","observed_at":"DATETIME","expires_at":"DATETIME","last_login":"DATETIME","usage_date":"DATE",
 "output_text":"LONGTEXT","summary":"TEXT","title":"TEXT","url":"TEXT","message":"TEXT","raw_meta":"LONGTEXT",
 "results_json":"LONGTEXT","llm_reason":"TEXT","reason":"TEXT","encrypted_value":"LONGTEXT","verdict":"VARCHAR(64)",
 "last_rolled_date":"DATE","reserve_buffer_pct":"DOUBLE","error_message":"TEXT","equity_curve_json":"LONGTEXT",
 "achieved_at":"DATETIME","applied_at":"DATETIME","finished_at":"DATETIME",
}
MONEY=re.compile(r"(capital|corpus|pnl|price|ltp|unrealised|realised|amount|invested_value|allocation_value|^target$|^sl$|^tg$|trail_sl|peak_ltp|qty_delta|cash_delta|per_share|drawdown|daily_target_inr|peak_total_pnl_today)")
PCT=re.compile(r"_pct($|_)|conviction_pct")
INTC=re.compile(r"^(qty|lot_size|months|max_trades_per_day|trades_today|consecutive_losses|milestone_order|trading_days|sl_loose_count|settled_qty|t1_qty|ratio_from|ratio_to|trade_count|applied_holdings)$")
BOOL=re.compile(r"^(onboarded|enabled|achieved|paper|trail_active|trail_target_active|partial_booked|applied|armed)$|tripped$")
IDCOL=re.compile(r"^(strategy_id|backtest_id|holding_id|resulting_trade_id|paper_order_id)$")
KEYSTR=re.compile(r"(_key$|_number$|^signal_id$|^token$|^token_uid$|_encrypted$)")
DTCOL=re.compile(r"(_at$|_time$|^ts$|^fired_at$|^last_updated$|^armed_at$|^started_at$|^finished_at$)")
DATECOL=re.compile(r"_date$")
TEXTCOL=re.compile(r"^(thesis|description|notes|body|reason_text|details_json|source_prompt|status_message)$")
JSONCOL=re.compile(r"_json$")

def coltype(c):
    if c=="created_at": return "DATETIME NOT NULL"
    if c in ("updated_at","updated"): return "DATETIME NULL"
    if c in EXPLICIT: return EXPLICIT[c]+" NULL"
    if JSONCOL.search(c): return "LONGTEXT NULL"
    if TEXTCOL.search(c): return "TEXT NULL"
    if BOOL.search(c): return "TINYINT(1) NOT NULL DEFAULT 0"
    if c=="user_id": return "BIGINT NOT NULL"
    if IDCOL.search(c): return "BIGINT NULL"
    if INTC.search(c): return "INT NULL"
    if PCT.search(c): return "DOUBLE NULL"
    if MONEY.search(c): return "DECIMAL(24,6) NULL"
    if DATECOL.search(c): return "DATE NULL"
    if DTCOL.search(c): return "DATETIME NULL"
    if KEYSTR.search(c): return "VARCHAR(191) NULL"
    return None  # unknown -> caller decides

out=[]
out.append("-- 000_base_schema.sql — RECONSTRUCTED from the app's raw SQL (INSERT + UPDATE + SELECT columns).")
out.append("-- NOT the production schema: column TYPES/SIZES are inferred; sweep-only columns default to")
out.append("-- TEXT (stored out-of-row) and a few may be extra/harmless. A mysqldump of the real DB should")
out.append("-- supersede this. Base tables (migrations 001-004) were absent from the repo; ~43 others self-create.\n")
for t, ic in INSERT_COLS.items():
    auth=[c.strip() for c in ic.split(",")]
    cols=list(auth)
    for c in extra.get(t,[]):
        if len(c)>1 and c not in cols and c!="id": cols.append(c)
    lines=["  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT"]
    for c in cols:
        if c=="id": continue
        ct=coltype(c)
        if ct is None:
            # unknown type: authoritative col -> VARCHAR(255); sweep-only -> TEXT (out of row)
            ct = "VARCHAR(255) NULL" if c in auth else "TEXT NULL"
        lines.append(f"  `{c}` {ct}")
    lines.append("  PRIMARY KEY (`id`)")
    for name,expr in uniques.get(t,[]):
        lines.append(f"  UNIQUE KEY {name} ({expr})")
    out.append(f"CREATE TABLE IF NOT EXISTS `{t}` (\n"+",\n".join(lines)+"\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;\n")

# user_broker_configs self-creates in app/services/broker/registry.py, but the
# account/live read path races ahead of that _ensure(). Included here verbatim
# (the app's own DDL, not a reconstruction) so the table always exists.
out.append("""CREATE TABLE IF NOT EXISTS `user_broker_configs` (
  `user_id` BIGINT UNSIGNED NOT NULL,
  `broker` VARCHAR(32) NOT NULL DEFAULT 'samco',
  `creds_encrypted` TEXT NULL,
  `status` VARCHAR(16) NOT NULL DEFAULT 'connected',
  `live_opt_in` TINYINT(1) NOT NULL DEFAULT 0,
  `account_name` VARCHAR(128) NULL,
  `updated_at` DATETIME NOT NULL,
  PRIMARY KEY (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;\n""")
print("\n".join(out))
