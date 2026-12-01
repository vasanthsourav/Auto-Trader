/*!40103 SET @OLD_TIME_ZONE=@@TIME_ZONE */;
/*!40103 SET TIME_ZONE='+00:00' */;
/*!40014 SET @OLD_UNIQUE_CHECKS=@@UNIQUE_CHECKS, UNIQUE_CHECKS=0 */;
/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0 */;
/*!40101 SET @OLD_SQL_MODE=@@SQL_MODE, SQL_MODE='NO_AUTO_VALUE_ON_ZERO' */;
/*!40111 SET @OLD_SQL_NOTES=@@SQL_NOTES, SQL_NOTES=0 */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `active_trade_monitors` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `paper_position_id` bigint unsigned DEFAULT NULL,
  `monitor_key` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `symbol` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `exchange` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'NFO',
  `product` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'MIS',
  `side` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `qty` int NOT NULL,
  `thesis` text COLLATE utf8mb4_unicode_ci,
  `nifty_chg_pct_at_entry` decimal(10,4) DEFAULT NULL,
  `entry_price` decimal(18,4) NOT NULL,
  `sl` decimal(18,4) NOT NULL,
  `target` decimal(18,4) DEFAULT NULL,
  `trail_active` tinyint(1) NOT NULL DEFAULT '0',
  `trail_sl` decimal(18,4) DEFAULT NULL,
  `peak_ltp` decimal(18,4) DEFAULT NULL,
  `trail_target_active` tinyint(1) NOT NULL DEFAULT '0',
  `sl_loose_count` int NOT NULL DEFAULT '0',
  `sl_pct_effective` decimal(10,4) DEFAULT NULL,
  `status` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'OPEN',
  `entry_time` datetime NOT NULL,
  `exit_time` datetime DEFAULT NULL,
  `exit_price` decimal(18,4) DEFAULT NULL,
  `exit_reason` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `pnl` decimal(18,4) DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `partial_booked` tinyint NOT NULL DEFAULT '0',
  `generator` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_active_monitors_user_status` (`user_id`,`status`),
  KEY `idx_active_monitors_user_symbol` (`user_id`,`symbol`),
  KEY `fk_active_monitors_position` (`paper_position_id`),
  CONSTRAINT `fk_active_monitors_position` FOREIGN KEY (`paper_position_id`) REFERENCES `paper_positions` (`id`),
  CONSTRAINT `fk_active_monitors_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `agentic_ai_audit_events` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned DEFAULT NULL,
  `samco_uid` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `run_id` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `provider` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `model` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `event` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `payload_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_agentic_audit_run` (`run_id`),
  KEY `idx_agentic_audit_user_time` (`user_id`,`created_at`),
  KEY `idx_agentic_audit_event_time` (`event`,`created_at`),
  CONSTRAINT `fk_agentic_audit_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `agentic_ai_proposals` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned DEFAULT NULL,
  `run_id` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `kind` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `status` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'pending',
  `args_json` longtext COLLATE utf8mb4_unicode_ci NOT NULL,
  `result_json` longtext COLLATE utf8mb4_unicode_ci,
  `decided_by` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `decided_at` datetime DEFAULT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_agentic_proposals_user_status` (`user_id`,`status`),
  KEY `idx_agentic_proposals_run` (`run_id`),
  CONSTRAINT `fk_agentic_proposals_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `agentic_executions` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `event` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `run_id` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `iterations` int DEFAULT NULL,
  `llm_calls` int DEFAULT NULL,
  `cost_inr` decimal(18,6) DEFAULT NULL,
  `elapsed_ms` int DEFAULT NULL,
  `final_text_preview` text COLLATE utf8mb4_unicode_ci,
  `error_message` varchar(512) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `summary_json` longtext COLLATE utf8mb4_unicode_ci,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_agentic_exec_user_time` (`user_id`,`created_at`),
  KEY `idx_agentic_exec_run` (`run_id`),
  CONSTRAINT `fk_agentic_exec_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `alerts` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `alert_key` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `symbol` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `exchange` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'NFO',
  `direction` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `price` decimal(18,4) NOT NULL,
  `message` varchar(512) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `triggered` tinyint(1) NOT NULL DEFAULT '0',
  `triggered_at` datetime DEFAULT NULL,
  `triggered_ltp` decimal(18,4) DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_alerts_user_triggered` (`user_id`,`triggered`),
  KEY `idx_alerts_user_symbol` (`user_id`,`symbol`),
  CONSTRAINT `fk_alerts_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `analyst_digests` (
  `day` date NOT NULL,
  `user_id` bigint unsigned NOT NULL,
  `trades` int DEFAULT NULL,
  `wins` int DEFAULT NULL,
  `pnl` decimal(14,2) DEFAULT NULL,
  `skipped` int DEFAULT NULL,
  `narrative` mediumtext,
  `data` json DEFAULT NULL,
  `created_at` datetime DEFAULT NULL,
  PRIMARY KEY (`day`,`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `analyst_lessons` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `day` date NOT NULL,
  `grade` varchar(8) DEFAULT NULL,
  `trades` int DEFAULT NULL,
  `win_rate` decimal(6,2) DEFAULT NULL,
  `expectancy` decimal(12,2) DEFAULT NULL,
  `day_pnl` decimal(14,2) DEFAULT NULL,
  `summary` text,
  `metrics_json` longtext,
  `lessons_json` longtext,
  `created_at` datetime NOT NULL,
  `provisional` tinyint NOT NULL DEFAULT '0',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_user_day` (`user_id`,`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `analyst_proposals` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned DEFAULT NULL,
  `created_at` datetime DEFAULT NULL,
  `param` varchar(64) DEFAULT NULL,
  `current_value` varchar(64) DEFAULT NULL,
  `proposed_value` varchar(64) DEFAULT NULL,
  `rationale` text,
  `expected_impact` text,
  `status` varchar(16) NOT NULL DEFAULT 'pending',
  PRIMARY KEY (`id`),
  KEY `ix_status` (`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `app_secrets` (
  `secret_key` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `encrypted_value` longtext COLLATE utf8mb4_unicode_ci NOT NULL,
  `description` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`secret_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `app_settings` (
  `setting_key` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `setting_value` longtext COLLATE utf8mb4_unicode_ci NOT NULL,
  `value_type` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'json',
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`setting_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `audit_log` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned DEFAULT NULL,
  `action` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL,
  `target_type` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `target_id` bigint unsigned DEFAULT NULL,
  `details_json` longtext COLLATE utf8mb4_unicode_ci,
  `source` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `ts` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_audit_log_user_ts` (`user_id`,`ts`),
  KEY `idx_audit_log_action_ts` (`action`,`ts`),
  KEY `idx_audit_log_target` (`target_type`,`target_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `auth_events` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned DEFAULT NULL,
  `samco_uid` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `event_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `success` tinyint(1) NOT NULL DEFAULT '0',
  `message` varchar(512) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_auth_events_user_time` (`user_id`,`created_at`),
  KEY `idx_auth_events_uid_time` (`samco_uid`,`created_at`),
  CONSTRAINT `fk_auth_events_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `auto_executions` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `action` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `signal_external_id` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `symbol` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `conviction` decimal(10,4) DEFAULT NULL,
  `executed` tinyint(1) DEFAULT NULL,
  `skipped` varchar(512) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `result_json` longtext COLLATE utf8mb4_unicode_ci,
  `reasons_json` longtext COLLATE utf8mb4_unicode_ci,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_auto_exec_user_time` (`user_id`,`created_at`),
  KEY `idx_auto_exec_user_symbol` (`user_id`,`symbol`),
  KEY `idx_auto_exec_signal` (`signal_external_id`),
  CONSTRAINT `fk_auto_exec_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `auto_modes` (
  `user_id` bigint unsigned NOT NULL,
  `enabled` tinyint(1) NOT NULL DEFAULT '0',
  `armed_at` datetime DEFAULT NULL,
  `reason` varchar(512) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`user_id`),
  CONSTRAINT `fk_auto_modes_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `backtest_trades` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `backtest_id` bigint unsigned NOT NULL,
  `symbol` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `side` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL,
  `qty` int NOT NULL,
  `entry_price` decimal(18,4) NOT NULL,
  `exit_price` decimal(18,4) DEFAULT NULL,
  `entry_time` datetime NOT NULL,
  `exit_time` datetime DEFAULT NULL,
  `exit_reason` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `pnl` decimal(18,4) NOT NULL DEFAULT '0.0000',
  PRIMARY KEY (`id`),
  KEY `idx_backtest_trades_backtest_entry` (`backtest_id`,`entry_time`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `backtests` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `strategy_id` bigint unsigned NOT NULL,
  `strategy_name` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `strategy_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `rules_json` longtext COLLATE utf8mb4_unicode_ci,
  `start_date` date NOT NULL,
  `end_date` date NOT NULL,
  `timeframe` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '5m',
  `initial_capital` decimal(18,4) NOT NULL,
  `slippage_pct` decimal(10,4) NOT NULL DEFAULT '0.0000',
  `total_pnl` decimal(18,4) DEFAULT NULL,
  `total_pnl_pct` decimal(10,4) DEFAULT NULL,
  `cagr_pct` decimal(10,4) DEFAULT NULL,
  `sharpe` decimal(10,4) DEFAULT NULL,
  `max_drawdown_pct` decimal(10,4) DEFAULT NULL,
  `win_rate_pct` decimal(10,4) DEFAULT NULL,
  `trade_count` int NOT NULL DEFAULT '0',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'queued',
  `error_message` varchar(1024) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `started_at` datetime DEFAULT NULL,
  `finished_at` datetime DEFAULT NULL,
  `equity_curve_json` longtext COLLATE utf8mb4_unicode_ci,
  `meta_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_backtests_strategy_created` (`strategy_id`,`created_at`),
  KEY `idx_backtests_user_created` (`user_id`,`created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `calendar_events` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `event_key` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `name` varchar(512) COLLATE utf8mb4_unicode_ci NOT NULL,
  `event_time` datetime NOT NULL,
  `impact` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'High',
  `category` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'Macro',
  `source` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'user',
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `added_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_calendar_event_time` (`event_time`),
  KEY `idx_calendar_category_time` (`category`,`event_time`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `candle_history` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `symbol` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `timeframe` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL,
  `t` bigint NOT NULL,
  `o` decimal(18,4) NOT NULL,
  `h` decimal(18,4) NOT NULL,
  `l` decimal(18,4) NOT NULL,
  `c` decimal(18,4) NOT NULL,
  `vol` bigint NOT NULL DEFAULT '0',
  `source` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `loaded_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_candle_history_sym_tf_t` (`symbol`,`timeframe`,`t`),
  KEY `idx_candle_history_sym_tf_range` (`symbol`,`timeframe`,`t`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `cas_candidates` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `ts` datetime(3) NOT NULL,
  `day` date NOT NULL,
  `underlying` varchar(32) NOT NULL,
  `symbol` varchar(32) NOT NULL,
  `trading_sym` varchar(64) DEFAULT NULL,
  `side` varchar(2) NOT NULL,
  `strike` decimal(12,2) NOT NULL,
  `spot_ltp` decimal(14,2) DEFAULT NULL,
  `ind_cls` decimal(14,2) NOT NULL,
  `value_at_ind` decimal(14,2) NOT NULL,
  `ltp` decimal(14,2) DEFAULT NULL,
  `bid` decimal(14,2) DEFAULT NULL,
  `ask` decimal(14,2) DEFAULT NULL,
  `edge_ratio` decimal(10,3) DEFAULT NULL,
  `reason` varchar(32) DEFAULT NULL,
  `taken_by` varchar(64) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_day_sym` (`day`,`symbol`,`ts`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `cas_ticks` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `ts` datetime(3) NOT NULL,
  `day` date NOT NULL,
  `underlying` varchar(32) NOT NULL,
  `kind` varchar(8) NOT NULL,
  `symbol` varchar(32) NOT NULL,
  `trading_sym` varchar(64) DEFAULT NULL,
  `side` varchar(2) DEFAULT NULL,
  `strike` decimal(12,2) DEFAULT NULL,
  `ltp` decimal(14,2) DEFAULT NULL,
  `bid` decimal(14,2) DEFAULT NULL,
  `ask` decimal(14,2) DEFAULT NULL,
  `ind_cls` decimal(14,2) DEFAULT NULL,
  `imb_qty` bigint DEFAULT NULL,
  `ref_lmt` decimal(14,2) DEFAULT NULL,
  `cas_key` varchar(8) DEFAULT NULL,
  `ltt` varchar(40) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_day_und` (`day`,`underlying`,`ts`),
  KEY `idx_day_sym` (`day`,`symbol`,`ts`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `corporate_actions` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `symbol` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `exchange` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `action_type` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  `ex_date` date NOT NULL,
  `ratio_from` int DEFAULT NULL,
  `ratio_to` int DEFAULT NULL,
  `amount_per_share` decimal(18,4) DEFAULT NULL,
  `source` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `source_ref` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `applied` tinyint(1) NOT NULL DEFAULT '0',
  `applied_at` datetime DEFAULT NULL,
  `applied_holdings` int DEFAULT NULL,
  `notes` text COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_corporate_actions_ex_applied` (`ex_date`,`applied`),
  KEY `idx_corporate_actions_symbol` (`symbol`,`exchange`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `corpus_accounts` (
  `user_id` bigint unsigned NOT NULL,
  `starting_capital` decimal(18,4) NOT NULL,
  `current_corpus` decimal(18,4) NOT NULL,
  `peak_corpus` decimal(18,4) NOT NULL,
  `realised_pnl_today` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `peak_total_pnl_today` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `peak_total_pnl_at` datetime DEFAULT NULL,
  `day_peak_lock_tripped` tinyint(1) NOT NULL DEFAULT '0',
  `day_peak_lock_tripped_at` datetime DEFAULT NULL,
  `day_peak_lock_reason` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `day_peak_lock_dom_side` varchar(8) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `day_peak_lock_nifty_chg_pct` decimal(10,4) DEFAULT NULL,
  `realised_pnl_total` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `trades_today` int NOT NULL DEFAULT '0',
  `consecutive_losses` int NOT NULL DEFAULT '0',
  `last_rolled_date` date DEFAULT NULL,
  `last_updated` datetime NOT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`user_id`),
  CONSTRAINT `fk_corpus_accounts_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `corpus_ledger_entries` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `entry_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `amount` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `corpus_before` decimal(18,4) DEFAULT NULL,
  `corpus_after` decimal(18,4) DEFAULT NULL,
  `reference_type` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `reference_id` bigint unsigned DEFAULT NULL,
  `note` varchar(512) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_corpus_ledger_user_time` (`user_id`,`created_at`),
  KEY `idx_corpus_ledger_ref` (`reference_type`,`reference_id`),
  CONSTRAINT `fk_corpus_ledger_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `corpus_milestones` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `milestone_order` int NOT NULL,
  `target` decimal(18,4) NOT NULL,
  `label` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `achieved` tinyint(1) NOT NULL DEFAULT '0',
  `achieved_at` datetime DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_corpus_milestone_order` (`user_id`,`milestone_order`),
  KEY `idx_corpus_milestones_user_achieved` (`user_id`,`achieved`),
  CONSTRAINT `fk_corpus_milestones_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `daily_factor_scores` (
  `day` date NOT NULL,
  `symbol` varchar(64) NOT NULL,
  `n_factors` int NOT NULL DEFAULT '0',
  `scores_json` longtext NOT NULL,
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`day`,`symbol`),
  KEY `idx_symbol_day` (`symbol`,`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `day_loss_locks` (
  `user_id` bigint unsigned NOT NULL,
  `day` date NOT NULL,
  `locked_at` datetime DEFAULT NULL,
  `total_at_lock` decimal(14,2) DEFAULT NULL,
  `max_loss_inr` decimal(14,2) DEFAULT NULL,
  `positions_closed` int DEFAULT NULL,
  `spreads_closed` int DEFAULT NULL,
  PRIMARY KEY (`user_id`,`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `day_profit_locks` (
  `user_id` bigint unsigned NOT NULL,
  `day` date NOT NULL,
  `locked_at` datetime DEFAULT NULL,
  `total_at_lock` decimal(14,2) DEFAULT NULL,
  `target_inr` decimal(14,2) DEFAULT NULL,
  `positions_closed` int DEFAULT NULL,
  `spreads_closed` int DEFAULT NULL,
  PRIMARY KEY (`user_id`,`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `eod_logs` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `log_date` date NOT NULL,
  `log_time` datetime NOT NULL,
  `positions_closed` int NOT NULL DEFAULT '0',
  `realised_today` decimal(18,4) DEFAULT NULL,
  `corpus_after` decimal(18,4) DEFAULT NULL,
  `trades_today` int DEFAULT NULL,
  `squareoff_results_json` longtext COLLATE utf8mb4_unicode_ci,
  `push_result_json` longtext COLLATE utf8mb4_unicode_ci,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_eod_logs_user_date` (`user_id`,`log_date`),
  CONSTRAINT `fk_eod_logs_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `equity_curve_points` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `curve_date` date NOT NULL,
  `corpus` decimal(18,4) NOT NULL,
  `source` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'daily_rollover',
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_equity_curve_user_date_source` (`user_id`,`curve_date`,`source`),
  KEY `idx_equity_curve_user_date` (`user_id`,`curve_date`),
  CONSTRAINT `fk_equity_curve_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `error_log` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `ts` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `method` varchar(8) DEFAULT NULL,
  `path` varchar(255) DEFAULT NULL,
  `status` int DEFAULT NULL,
  `error_type` varchar(128) DEFAULT NULL,
  `message` text,
  `traceback` mediumtext,
  `correlation_id` varchar(64) DEFAULT NULL,
  `uid` varchar(64) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_error_ts` (`ts`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `expiry_rocket_signals` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `day` date NOT NULL,
  `symbol` varchar(32) NOT NULL,
  `trading_sym` varchar(48) NOT NULL,
  `underlying` varchar(24) NOT NULL,
  `side` varchar(2) NOT NULL,
  `strike` decimal(12,2) NOT NULL,
  `first_seen` datetime NOT NULL,
  `prev_close` decimal(12,2) NOT NULL,
  `ltp` decimal(12,2) NOT NULL,
  `mult` decimal(10,2) NOT NULL,
  `spot_dist_pct` decimal(8,3) NOT NULL,
  `und_move_pct` decimal(8,3) DEFAULT NULL,
  `oi_boost` decimal(8,3) DEFAULT NULL,
  `lot` int NOT NULL,
  `delivery_inr` decimal(14,2) DEFAULT NULL,
  `score` decimal(12,4) NOT NULL,
  `taken_by` varchar(64) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_day_sym` (`day`,`symbol`),
  KEY `idx_day` (`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `fno_universe` (
  `symbol` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `name` varchar(255) COLLATE utf8mb4_unicode_ci NOT NULL,
  `is_index` tinyint(1) NOT NULL DEFAULT '0',
  `generated_at` datetime NOT NULL,
  PRIMARY KEY (`symbol`),
  KEY `idx_fno_universe_index` (`is_index`),
  KEY `idx_fno_universe_generated` (`generated_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gap_fade_shadow` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `day` date NOT NULL,
  `symbol` varchar(32) NOT NULL,
  `side` varchar(8) NOT NULL,
  `gap_type` varchar(12) NOT NULL,
  `index_gap_pct` decimal(8,3) NOT NULL,
  `index_open` decimal(12,2) NOT NULL,
  `index_prev_cl` decimal(12,2) NOT NULL,
  `stock_gap_pct` decimal(8,3) NOT NULL,
  `rank_in_side` int NOT NULL,
  `open_price` decimal(12,2) NOT NULL,
  `entry_ltp` decimal(12,2) DEFAULT NULL,
  `qty` int NOT NULL,
  `close_price` decimal(12,2) DEFAULT NULL,
  `gross_inr` decimal(14,2) DEFAULT NULL,
  `net_inr` decimal(14,2) DEFAULT NULL,
  `status` varchar(12) NOT NULL DEFAULT 'open',
  `created_at` datetime NOT NULL,
  `resolved_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_day_symbol` (`day`,`symbol`),
  KEY `idx_day` (`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `health_checks` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `user_id` int NOT NULL,
  `book` varchar(8) NOT NULL DEFAULT 'paper',
  `overall` varchar(12) NOT NULL,
  `total` int NOT NULL,
  `ok_count` int NOT NULL,
  `warnings` int NOT NULL,
  `critical` int NOT NULL,
  `market_open` tinyint NOT NULL DEFAULT '0',
  `failing_json` text,
  `ran_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_user_ran` (`user_id`,`ran_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `holdings` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `strategy_id` bigint unsigned DEFAULT NULL,
  `symbol` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `token` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `exchange` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `isin` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `settled_qty` int NOT NULL DEFAULT '0',
  `t1_qty` int NOT NULL DEFAULT '0',
  `avg_buy_price` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `ltp` decimal(18,4) DEFAULT NULL,
  `invested_value` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'OPEN',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_holdings_user_status` (`user_id`,`status`),
  KEY `idx_holdings_user_symbol` (`user_id`,`symbol`),
  KEY `idx_holdings_symbol_status` (`symbol`,`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `holdings_movements` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `holding_id` bigint unsigned NOT NULL,
  `user_id` bigint unsigned NOT NULL,
  `movement_type` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  `qty_delta` int NOT NULL,
  `price` decimal(18,4) DEFAULT NULL,
  `cash_delta` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `paper_order_id` bigint unsigned DEFAULT NULL,
  `reason` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `ts` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_holdings_movements_holding` (`holding_id`,`ts`),
  KEY `idx_holdings_movements_user` (`user_id`,`ts`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `index_bounce_shadow` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `day` date NOT NULL,
  `symbol` varchar(32) NOT NULL,
  `side` varchar(4) NOT NULL,
  `setup_type` varchar(32) DEFAULT NULL,
  `conviction` decimal(6,2) DEFAULT NULL,
  `ref_level` decimal(18,2) NOT NULL,
  `current_px` decimal(18,2) DEFAULT NULL,
  `stretch_pct` decimal(8,3) DEFAULT NULL,
  `reversal_pct` decimal(8,3) DEFAULT NULL,
  `detail` varchar(255) DEFAULT NULL,
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_setup` (`day`,`symbol`,`side`,`ref_level`),
  KEY `idx_day` (`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `index_signal_log` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `ts` datetime NOT NULL,
  `trade_date` date NOT NULL,
  `symbol` varchar(32) NOT NULL,
  `side` varchar(4) NOT NULL,
  `generator` varchar(40) DEFAULT NULL,
  `conviction` decimal(10,4) DEFAULT NULL,
  `option_symbol` varchar(191) DEFAULT NULL,
  `spot` decimal(18,4) DEFAULT NULL,
  `chg_pct` decimal(10,4) DEFAULT NULL,
  `pivot` decimal(18,4) DEFAULT NULL,
  `r1` decimal(18,4) DEFAULT NULL,
  `s1` decimal(18,4) DEFAULT NULL,
  `cpr_low` decimal(18,4) DEFAULT NULL,
  `cpr_high` decimal(18,4) DEFAULT NULL,
  `outcome` varchar(24) NOT NULL,
  `block_reason` varchar(400) DEFAULT NULL,
  `thesis` varchar(500) DEFAULT NULL,
  `drivers_json` longtext,
  `r2` decimal(18,4) DEFAULT NULL,
  `s2` decimal(18,4) DEFAULT NULL,
  `r3` decimal(18,4) DEFAULT NULL,
  `s3` decimal(18,4) DEFAULT NULL,
  `cpr_width_pct` decimal(10,4) DEFAULT NULL,
  `prev_high` decimal(18,4) DEFAULT NULL,
  `prev_low` decimal(18,4) DEFAULT NULL,
  `prev_close` decimal(18,4) DEFAULT NULL,
  `strike` decimal(18,4) DEFAULT NULL,
  `expiry` varchar(24) DEFAULT NULL,
  `entry_price` decimal(18,4) DEFAULT NULL,
  `exit_price` decimal(18,4) DEFAULT NULL,
  `pnl` decimal(18,4) DEFAULT NULL,
  `exit_reason` varchar(64) DEFAULT NULL,
  `entry_at` datetime DEFAULT NULL,
  `exit_at` datetime DEFAULT NULL,
  `news_bearing` varchar(16) DEFAULT NULL,
  `news_net` decimal(10,4) DEFAULT NULL,
  `news_items_json` longtext,
  `event_blackout` tinyint(1) DEFAULT NULL,
  `event_reason` varchar(300) DEFAULT NULL,
  `desk_bias` varchar(16) DEFAULT NULL,
  `desk_summary` varchar(600) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_day` (`trade_date`,`ts`),
  KEY `idx_sym` (`symbol`,`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `iv_history` (
  `underlying` varchar(32) NOT NULL,
  `day` date NOT NULL,
  `atm_iv` decimal(8,4) DEFAULT NULL,
  `created_at` datetime DEFAULT NULL,
  PRIMARY KEY (`underlying`,`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `journal_entries` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `paper_trade_id` bigint unsigned DEFAULT NULL,
  `journal_key` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `trade_key` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `symbol` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `underlying` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `side` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `qty` int NOT NULL,
  `entry_price` decimal(18,4) NOT NULL,
  `exit_price` decimal(18,4) NOT NULL,
  `pnl` decimal(18,4) NOT NULL,
  `exit_reason` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `thesis` text COLLATE utf8mb4_unicode_ci,
  `entry_time` datetime DEFAULT NULL,
  `exit_time` datetime DEFAULT NULL,
  `hold_min` int DEFAULT NULL,
  `pct_move` decimal(12,4) DEFAULT NULL,
  `narrative` text COLLATE utf8mb4_unicode_ci,
  `news_json` longtext COLLATE utf8mb4_unicode_ci,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_journal_user_created` (`user_id`,`created_at`),
  KEY `idx_journal_user_symbol` (`user_id`,`symbol`),
  KEY `idx_journal_trade` (`paper_trade_id`),
  CONSTRAINT `fk_journal_trade` FOREIGN KEY (`paper_trade_id`) REFERENCES `paper_trades` (`id`),
  CONSTRAINT `fk_journal_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `journal_entry_news_items` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `journal_entry_id` bigint unsigned NOT NULL,
  `title` varchar(512) COLLATE utf8mb4_unicode_ci NOT NULL,
  `source` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `score` decimal(10,4) DEFAULT NULL,
  `published_at` datetime DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_journal_news_entry` (`journal_entry_id`),
  CONSTRAINT `fk_journal_news_entry` FOREIGN KEY (`journal_entry_id`) REFERENCES `journal_entries` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `journal_entry_tags` (
  `journal_entry_id` bigint unsigned NOT NULL,
  `tag` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`journal_entry_id`,`tag`),
  KEY `idx_journal_tags_tag` (`tag`),
  CONSTRAINT `fk_journal_tags_entry` FOREIGN KEY (`journal_entry_id`) REFERENCES `journal_entries` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `learning_daily` (
  `day` date NOT NULL,
  `scope` varchar(24) NOT NULL,
  `trades` int NOT NULL,
  `wins` int NOT NULL,
  `win_pct` decimal(6,2) DEFAULT NULL,
  `avg_win` decimal(14,2) DEFAULT NULL,
  `avg_loss` decimal(14,2) DEFAULT NULL,
  `rr` decimal(8,3) DEFAULT NULL,
  `breakeven_pct` decimal(6,2) DEFAULT NULL,
  `edge_pts` decimal(8,2) DEFAULT NULL,
  `net_pnl` decimal(16,2) DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`day`,`scope`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `live_approvals` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `token` char(40) NOT NULL,
  `symbol` varchar(96) DEFAULT NULL,
  `candidate_json` text NOT NULL,
  `strategy` varchar(64) DEFAULT NULL,
  `status` varchar(12) NOT NULL DEFAULT 'pending',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `expires_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `token` (`token`),
  KEY `idx_user` (`user_id`,`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `live_broker_tokens` (
  `user_id` bigint unsigned NOT NULL,
  `token_enc` text NOT NULL,
  `hint` varchar(16) DEFAULT NULL,
  `connected_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `api_key_enc` text,
  `api_secret_enc` text,
  PRIMARY KEY (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `live_day_truth` (
  `user_id` bigint unsigned NOT NULL,
  `day` date NOT NULL,
  `pnl_inr` decimal(14,2) NOT NULL,
  `source` varchar(24) NOT NULL DEFAULT 'broker',
  `recorded_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`user_id`,`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `live_orders` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `placed_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `sym` varchar(64) NOT NULL,
  `display` varchar(96) DEFAULT NULL,
  `side` varchar(8) NOT NULL,
  `qty` int NOT NULL,
  `product` varchar(24) NOT NULL,
  `order_type` varchar(8) NOT NULL,
  `price` decimal(12,2) DEFAULT NULL,
  `exchange` varchar(12) DEFAULT NULL,
  `segment` varchar(12) DEFAULT NULL,
  `ord_num` varchar(48) DEFAULT NULL,
  `status` varchar(48) DEFAULT NULL,
  `fill_price` decimal(12,2) DEFAULT NULL,
  `ok` tinyint NOT NULL DEFAULT '0',
  `reason` varchar(255) DEFAULT NULL,
  `strategy` varchar(64) DEFAULT NULL,
  `raw_json` text,
  PRIMARY KEY (`id`),
  KEY `idx_user_day` (`user_id`,`placed_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `live_positions` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `sym` varchar(64) NOT NULL,
  `display` varchar(96) DEFAULT NULL,
  `side` varchar(8) NOT NULL,
  `qty` int NOT NULL,
  `exchange` varchar(12) DEFAULT NULL,
  `entry_price` decimal(12,2) NOT NULL,
  `sl` decimal(12,2) DEFAULT NULL,
  `target` decimal(12,2) DEFAULT NULL,
  `trail_pct` decimal(6,3) NOT NULL DEFAULT '0.200',
  `peak_price` decimal(12,2) DEFAULT NULL,
  `stop_price` decimal(12,2) DEFAULT NULL,
  `status` varchar(12) NOT NULL DEFAULT 'OPEN',
  `exit_price` decimal(12,2) DEFAULT NULL,
  `exit_reason` varchar(32) DEFAULT NULL,
  `pnl` decimal(14,2) DEFAULT NULL,
  `ord_num` varchar(48) DEFAULT NULL,
  `opened_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `closed_at` datetime DEFAULT NULL,
  `why` varchar(500) DEFAULT NULL,
  `sl_breach_at` datetime DEFAULT NULL,
  `sl_alert_at` datetime DEFAULT NULL,
  `sl_widened` tinyint NOT NULL DEFAULT '0',
  `drivers_json` longtext,
  `generator` varchar(48) DEFAULT NULL,
  `conviction_pct` decimal(6,2) DEFAULT NULL,
  `partial_booked` tinyint NOT NULL DEFAULT '0',
  `trail_arm_price` decimal(12,2) DEFAULT NULL,
  `open_guard` varchar(80) GENERATED ALWAYS AS ((case when (`status` = _utf8mb4'OPEN') then concat(`user_id`,_utf8mb4':',`sym`) else NULL end)) STORED,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_live_open_per_sym` (`open_guard`),
  KEY `idx_user_status` (`user_id`,`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `live_refusals` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `ts` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `uid` varchar(24) NOT NULL,
  `sym` varchar(64) DEFAULT NULL,
  `gate` varchar(48) NOT NULL,
  `reason` varchar(300) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_ts` (`ts`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `live_settings` (
  `user_id` bigint unsigned NOT NULL,
  `enabled` tinyint NOT NULL DEFAULT '0',
  `per_trade_risk_inr` decimal(12,2) NOT NULL DEFAULT '2000.00',
  `max_orders_per_day` int NOT NULL DEFAULT '5',
  `day_loss_cap_inr` decimal(12,2) NOT NULL DEFAULT '3000.00',
  `day_profit_lock_inr` decimal(12,2) DEFAULT NULL,
  `goal_target_inr` decimal(14,2) DEFAULT NULL,
  `fund_segment` varchar(16) NOT NULL DEFAULT 'EQUITY',
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `max_consecutive_losses` int NOT NULL DEFAULT '3',
  `require_approval` tinyint NOT NULL DEFAULT '0',
  `fixed_lots` int NOT NULL DEFAULT '1',
  `enable_index_options` tinyint NOT NULL DEFAULT '0',
  `enable_stock_options` tinyint NOT NULL DEFAULT '1',
  `enable_mcx` tinyint NOT NULL DEFAULT '0',
  `sl_pct` decimal(6,2) DEFAULT NULL,
  `target_pct` decimal(6,2) DEFAULT NULL,
  `trail_activate_pct` decimal(6,2) DEFAULT NULL,
  `trail_buffer_pct` decimal(6,2) DEFAULT NULL,
  `trail_floor_pct` decimal(6,2) DEFAULT NULL,
  `index_threshold` decimal(6,2) DEFAULT NULL,
  `stock_threshold` decimal(6,2) DEFAULT NULL,
  `mcx_threshold` decimal(6,2) DEFAULT NULL,
  `max_index_trades_per_day` int DEFAULT NULL,
  `max_stock_trades_per_day` int DEFAULT NULL,
  `max_mcx_trades_per_day` int DEFAULT NULL,
  PRIMARY KEY (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `live_trade_toggle` (
  `user_id` bigint unsigned NOT NULL,
  `enabled` tinyint NOT NULL DEFAULT '0',
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `llm_cache_entries` (
  `cache_key` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `model` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `output_text` longtext COLLATE utf8mb4_unicode_ci NOT NULL,
  `created_at` datetime NOT NULL,
  `expires_at` datetime NOT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`cache_key`),
  KEY `idx_llm_cache_expires` (`expires_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `llm_usage_daily` (
  `usage_date` date NOT NULL,
  `spent_inr` decimal(18,6) NOT NULL DEFAULT '0.000000',
  `calls` int NOT NULL DEFAULT '0',
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`usage_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `macro_items` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `snapshot_id` bigint unsigned NOT NULL,
  `symbol` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `label` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `region` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `sign_type` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `price` decimal(18,4) DEFAULT NULL,
  `change_value` decimal(18,4) DEFAULT NULL,
  `change_pct` decimal(12,6) DEFAULT NULL,
  `bias_for_india` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_macro_items_snapshot` (`snapshot_id`),
  KEY `idx_macro_items_symbol` (`symbol`),
  CONSTRAINT `fk_macro_items_snapshot` FOREIGN KEY (`snapshot_id`) REFERENCES `macro_snapshots` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `macro_snapshots` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `fetched_at` datetime NOT NULL,
  `fetched_count` int DEFAULT NULL,
  `requested_count` int DEFAULT NULL,
  `stale` tinyint(1) NOT NULL DEFAULT '0',
  `raw_meta` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_macro_snapshots_fetched` (`fetched_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `mistake_ledger` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `pattern` varchar(96) NOT NULL,
  `segment` varchar(16) DEFAULT NULL,
  `underlying` varchar(48) DEFAULT NULL,
  `side` varchar(8) DEFAULT NULL,
  `regime` varchar(24) DEFAULT NULL,
  `time_window` varchar(24) DEFAULT NULL,
  `action` varchar(16) NOT NULL DEFAULT 'downsize',
  `severity` tinyint NOT NULL DEFAULT '1',
  `hits` int NOT NULL DEFAULT '1',
  `lesson` varchar(500) DEFAULT NULL,
  `param_hint` text,
  `active` tinyint NOT NULL DEFAULT '1',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `last_seen_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_user_pattern` (`user_id`,`pattern`),
  KEY `idx_user_active` (`user_id`,`active`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `news_analyst_cache` (
  `item_key` char(40) NOT NULL,
  `verdict` json NOT NULL,
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`item_key`),
  KEY `created_at` (`created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `news_items` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `refresh_batch_id` bigint unsigned DEFAULT NULL,
  `dedupe_key` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `source` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `region` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `title` varchar(512) COLLATE utf8mb4_unicode_ci NOT NULL,
  `url` varchar(1024) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `summary` text COLLATE utf8mb4_unicode_ci,
  `published_at` datetime NOT NULL,
  `symbol` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `impact` decimal(10,4) DEFAULT NULL,
  `sentiment` int DEFAULT NULL,
  `score` decimal(10,4) DEFAULT NULL,
  `llm_scored` tinyint(1) NOT NULL DEFAULT '0',
  `llm_reason` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_news_dedupe_key` (`dedupe_key`),
  KEY `idx_news_refresh_batch` (`refresh_batch_id`),
  KEY `idx_news_published` (`published_at`),
  KEY `idx_news_symbol_published` (`symbol`,`published_at`),
  KEY `idx_news_score_published` (`score`,`published_at`),
  CONSTRAINT `fk_news_refresh_batch` FOREIGN KEY (`refresh_batch_id`) REFERENCES `news_refresh_batches` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `news_refresh_batches` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `updated_at` datetime NOT NULL,
  `source_count` int DEFAULT NULL,
  `item_count` int DEFAULT NULL,
  `llm_enhanced_count` int DEFAULT NULL,
  `fetch_ms` int DEFAULT NULL,
  `raw_meta` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_news_refresh_updated` (`updated_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `orb_signals` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned DEFAULT NULL,
  `strategy_id` bigint unsigned DEFAULT NULL,
  `day` date NOT NULL,
  `symbol` varchar(64) NOT NULL,
  `side` varchar(8) NOT NULL,
  `entry` decimal(18,4) NOT NULL,
  `stop` decimal(18,4) NOT NULL,
  `target` decimal(18,4) NOT NULL,
  `shares` int NOT NULL,
  `notional` decimal(18,4) NOT NULL,
  `orh` decimal(18,4) DEFAULT NULL,
  `orl` decimal(18,4) DEFAULT NULL,
  `vwap` decimal(18,4) DEFAULT NULL,
  `vol_mult` decimal(10,3) DEFAULT NULL,
  `bias` varchar(8) DEFAULT NULL,
  `mode` varchar(12) NOT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_orb` (`user_id`,`day`,`symbol`,`side`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `orch_learned` (
  `user_id` bigint unsigned NOT NULL,
  `trade_key` varchar(96) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `learned_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`user_id`,`trade_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `orch_shadow` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `symbol` varchar(96) DEFAULT NULL,
  `underlying` varchar(48) DEFAULT NULL,
  `side` varchar(8) DEFAULT NULL,
  `segment` varchar(16) DEFAULT NULL,
  `would_place` tinyint NOT NULL DEFAULT '0',
  `size_mult` decimal(6,3) DEFAULT NULL,
  `conviction` decimal(6,2) DEFAULT NULL,
  `reason` varchar(255) DEFAULT NULL,
  `evaluated_json` text,
  PRIMARY KEY (`id`),
  KEY `idx_user_day` (`user_id`,`at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `paper_orders` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `strategy_id` bigint unsigned DEFAULT NULL,
  `order_number` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `symbol` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `exchange` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'NFO',
  `side` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `qty` int NOT NULL,
  `requested_price` decimal(18,4) DEFAULT NULL,
  `ref_ltp` decimal(18,4) DEFAULT NULL,
  `resolved_symbol` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `fill_price` decimal(18,4) NOT NULL,
  `order_type` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'LIMIT',
  `product` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'MIS',
  `status_message` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `paper` tinyint(1) NOT NULL DEFAULT '1',
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_paper_orders_order_number` (`order_number`),
  KEY `idx_paper_orders_user_time` (`user_id`,`created_at`),
  KEY `idx_paper_orders_user_symbol` (`user_id`,`symbol`),
  KEY `idx_paper_orders_strategy` (`strategy_id`),
  CONSTRAINT `fk_paper_orders_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `paper_positions` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `strategy_id` bigint unsigned DEFAULT NULL,
  `position_key` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `entry_order_id` bigint unsigned DEFAULT NULL,
  `last_order_id` bigint unsigned DEFAULT NULL,
  `symbol` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `exchange` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'NFO',
  `product` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'MIS',
  `side` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `qty` int NOT NULL,
  `lot_size` int DEFAULT NULL,
  `nifty_chg_pct_at_entry` decimal(10,4) DEFAULT NULL,
  `entry_price` decimal(18,4) NOT NULL,
  `ltp` decimal(18,4) DEFAULT NULL,
  `unrealised` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `thesis` text COLLATE utf8mb4_unicode_ci,
  `meta_json` longtext COLLATE utf8mb4_unicode_ci,
  `status` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'OPEN',
  `entry_time` datetime NOT NULL,
  `scale_up_eligible` tinyint(1) NOT NULL DEFAULT '0',
  `scale_up_conviction` decimal(10,4) DEFAULT NULL,
  `scale_up_default_lot` int DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `conviction_pct` decimal(10,4) DEFAULT NULL,
  `generator` varchar(40) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `underlying` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_paper_positions_user_status` (`user_id`,`status`),
  KEY `idx_paper_positions_user_symbol_status` (`user_id`,`symbol`,`status`),
  KEY `idx_paper_positions_entry_order` (`entry_order_id`),
  KEY `idx_paper_positions_last_order` (`last_order_id`),
  KEY `idx_paper_positions_strategy` (`strategy_id`),
  KEY `idx_paper_positions_undl` (`user_id`,`underlying`),
  CONSTRAINT `fk_paper_positions_entry_order` FOREIGN KEY (`entry_order_id`) REFERENCES `paper_orders` (`id`),
  CONSTRAINT `fk_paper_positions_last_order` FOREIGN KEY (`last_order_id`) REFERENCES `paper_orders` (`id`),
  CONSTRAINT `fk_paper_positions_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `paper_trades` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `strategy_id` bigint unsigned DEFAULT NULL,
  `paper_position_id` bigint unsigned DEFAULT NULL,
  `entry_order_id` bigint unsigned DEFAULT NULL,
  `exit_order_id` bigint unsigned DEFAULT NULL,
  `trade_key` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `symbol` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `exchange` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'NFO',
  `product` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'MIS',
  `side` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `qty` int NOT NULL,
  `lot_size` int DEFAULT NULL,
  `nifty_chg_pct_at_entry` decimal(10,4) DEFAULT NULL,
  `entry_price` decimal(18,4) NOT NULL,
  `exit_price` decimal(18,4) NOT NULL,
  `entry_time` datetime NOT NULL,
  `exit_time` datetime NOT NULL,
  `exit_reason` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `pnl` decimal(18,4) NOT NULL,
  `thesis` text COLLATE utf8mb4_unicode_ci,
  `meta_json` longtext COLLATE utf8mb4_unicode_ci,
  `trail_active` tinyint(1) DEFAULT NULL,
  `trail_sl` decimal(18,4) DEFAULT NULL,
  `target` decimal(18,4) DEFAULT NULL,
  `sl` decimal(18,4) DEFAULT NULL,
  `peak_ltp` decimal(18,4) DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  `conviction_pct` decimal(10,4) DEFAULT NULL,
  `generator` varchar(40) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `underlying` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `excluded_from_learning` tinyint(1) NOT NULL DEFAULT '0',
  `excluded_reason` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_paper_trades_user_trade_key` (`user_id`,`trade_key`),
  KEY `idx_paper_trades_user_exit_time` (`user_id`,`exit_time`),
  KEY `idx_paper_trades_user_symbol_exit` (`user_id`,`symbol`,`exit_time`),
  KEY `idx_paper_trades_exit_reason` (`exit_reason`),
  KEY `idx_paper_trades_position` (`paper_position_id`),
  KEY `idx_paper_trades_entry_order` (`entry_order_id`),
  KEY `idx_paper_trades_exit_order` (`exit_order_id`),
  KEY `idx_paper_trades_strategy` (`strategy_id`),
  KEY `idx_paper_trades_undl` (`user_id`,`underlying`),
  KEY `idx_paper_trades_excluded` (`excluded_from_learning`),
  CONSTRAINT `fk_paper_trades_entry_order` FOREIGN KEY (`entry_order_id`) REFERENCES `paper_orders` (`id`),
  CONSTRAINT `fk_paper_trades_exit_order` FOREIGN KEY (`exit_order_id`) REFERENCES `paper_orders` (`id`),
  CONSTRAINT `fk_paper_trades_position` FOREIGN KEY (`paper_position_id`) REFERENCES `paper_positions` (`id`),
  CONSTRAINT `fk_paper_trades_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `perf_daily` (
  `user_id` bigint unsigned NOT NULL,
  `day` date NOT NULL,
  `trades` int NOT NULL DEFAULT '0',
  `wins` int NOT NULL DEFAULT '0',
  `net_pnl` decimal(16,2) NOT NULL DEFAULT '0.00',
  `cum_pnl` decimal(16,2) NOT NULL DEFAULT '0.00',
  `win_rate` decimal(6,2) DEFAULT NULL,
  `ruleset_tag` varchar(16) DEFAULT NULL,
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`user_id`,`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `position_advice_batches` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `generated_at` datetime NOT NULL,
  `advice_count` int NOT NULL DEFAULT '0',
  `elapsed_ms` int DEFAULT NULL,
  `raw_meta` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_advice_batches_user_generated` (`user_id`,`generated_at`),
  CONSTRAINT `fk_advice_batches_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `position_advice_items` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `batch_id` bigint unsigned NOT NULL,
  `user_id` bigint unsigned NOT NULL,
  `paper_position_id` bigint unsigned DEFAULT NULL,
  `symbol` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `underlying` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `side` varchar(16) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `qty` int DEFAULT NULL,
  `entry_price` decimal(18,4) DEFAULT NULL,
  `ltp` decimal(18,4) DEFAULT NULL,
  `sl` decimal(18,4) DEFAULT NULL,
  `target` decimal(18,4) DEFAULT NULL,
  `verdict` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `confidence` decimal(10,4) DEFAULT NULL,
  `platform` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'paper',
  `averaging_json` longtext COLLATE utf8mb4_unicode_ci,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `evaluated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_advice_items_batch` (`batch_id`),
  KEY `idx_advice_items_user_symbol` (`user_id`,`symbol`),
  KEY `idx_advice_items_position` (`paper_position_id`),
  KEY `idx_advice_items_verdict` (`verdict`),
  CONSTRAINT `fk_advice_items_batch` FOREIGN KEY (`batch_id`) REFERENCES `position_advice_batches` (`id`),
  CONSTRAINT `fk_advice_items_position` FOREIGN KEY (`paper_position_id`) REFERENCES `paper_positions` (`id`),
  CONSTRAINT `fk_advice_items_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `position_advice_reasons` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `advice_item_id` bigint unsigned NOT NULL,
  `reason_order` int NOT NULL,
  `tone` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `reason_text` text COLLATE utf8mb4_unicode_ci NOT NULL,
  `source` varchar(512) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_advice_reasons_item` (`advice_item_id`),
  CONSTRAINT `fk_advice_reasons_item` FOREIGN KEY (`advice_item_id`) REFERENCES `position_advice_items` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `product_accounts` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `email` varchar(255) NOT NULL,
  `password_salt` varchar(64) NOT NULL,
  `password_hash` varchar(128) NOT NULL,
  `uid` varchar(32) NOT NULL,
  `display_name` varchar(128) DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `last_login_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_email` (`email`),
  UNIQUE KEY `uq_uid` (`uid`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `proposal_outcomes` (
  `proposal_id` bigint unsigned NOT NULL,
  `param` varchar(64) DEFAULT NULL,
  `applied_at` datetime DEFAULT NULL,
  `baseline_exp` decimal(12,2) DEFAULT NULL,
  `outcome_exp` decimal(12,2) DEFAULT NULL,
  `effective` tinyint DEFAULT NULL,
  `graded_at` datetime DEFAULT NULL,
  PRIMARY KEY (`proposal_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `push_configs` (
  `user_id` bigint unsigned NOT NULL,
  `enabled` tinyint(1) NOT NULL DEFAULT '0',
  `provider` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'whatsapp',
  `pushover_json` longtext COLLATE utf8mb4_unicode_ci,
  `telegram_json` longtext COLLATE utf8mb4_unicode_ci,
  `whatsapp_json` longtext COLLATE utf8mb4_unicode_ci,
  `muted_events_json` longtext COLLATE utf8mb4_unicode_ci,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`user_id`),
  CONSTRAINT `fk_push_configs_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `push_notification_events` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned DEFAULT NULL,
  `event_key` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `provider` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `title` varchar(512) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `message` text COLLATE utf8mb4_unicode_ci,
  `priority` int DEFAULT NULL,
  `sent` tinyint(1) NOT NULL DEFAULT '0',
  `reason` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `results_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_push_events_user_time` (`user_id`,`created_at`),
  KEY `idx_push_events_event_key` (`event_key`),
  CONSTRAINT `fk_push_events_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `readiness_checks` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `readiness_report_id` bigint unsigned NOT NULL,
  `check_order` int NOT NULL,
  `name` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `status` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  `message` text COLLATE utf8mb4_unicode_ci,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_readiness_checks_report` (`readiness_report_id`),
  KEY `idx_readiness_checks_status` (`status`),
  CONSTRAINT `fk_readiness_checks_report` FOREIGN KEY (`readiness_report_id`) REFERENCES `readiness_reports` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `readiness_reports` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `verdict` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `passes` int NOT NULL DEFAULT '0',
  `warns` int NOT NULL DEFAULT '0',
  `fails` int NOT NULL DEFAULT '0',
  `total` int NOT NULL DEFAULT '0',
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `generated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_readiness_user_generated` (`user_id`,`generated_at`),
  CONSTRAINT `fk_readiness_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `referrals` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `referrer_user_id` bigint unsigned NOT NULL,
  `referee_user_id` bigint unsigned NOT NULL,
  `reward_granted` tinyint NOT NULL DEFAULT '0',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_referee` (`referee_user_id`),
  KEY `idx_referrer` (`referrer_user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `regime_shadow` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `user_id` int NOT NULL,
  `trade_id` varchar(64) DEFAULT NULL,
  `symbol` varchar(40) DEFAULT NULL,
  `side` varchar(4) DEFAULT NULL,
  `regime` varchar(16) DEFAULT NULL,
  `alignment` varchar(12) DEFAULT NULL,
  `trend_pct` decimal(6,2) DEFAULT NULL,
  `fired_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_user_fired` (`user_id`,`fired_at`),
  KEY `idx_trade` (`trade_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `reversal_shadow` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `day` date NOT NULL,
  `symbol` varchar(96) NOT NULL,
  `underlying` varchar(48) DEFAULT NULL,
  `side` varchar(8) DEFAULT NULL,
  `entry_time` datetime DEFAULT NULL,
  `entry_order_id` varchar(64) DEFAULT NULL,
  `would_pass` tinyint DEFAULT NULL,
  `signals_json` longtext,
  `bar_open` decimal(18,4) DEFAULT NULL,
  `bar_close` decimal(18,4) DEFAULT NULL,
  `pnl` decimal(18,4) DEFAULT NULL,
  `reason` varchar(255) DEFAULT NULL,
  `captured_at_entry` tinyint NOT NULL DEFAULT '0',
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_trade` (`user_id`,`day`,`symbol`,`entry_time`),
  KEY `idx_user_day` (`user_id`,`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `samco_sessions` (
  `user_id` bigint unsigned NOT NULL,
  `secret_api_key_encrypted` longtext COLLATE utf8mb4_unicode_ci,
  `access_token_encrypted` longtext COLLATE utf8mb4_unicode_ci,
  `session_token_encrypted` longtext COLLATE utf8mb4_unicode_ci,
  `token_uid` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `has_secret_key` tinyint(1) NOT NULL DEFAULT '0',
  `authenticated` tinyint(1) NOT NULL DEFAULT '0',
  `revoked_at` timestamp NULL DEFAULT NULL,
  `last_login` datetime DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`user_id`),
  CONSTRAINT `fk_samco_sessions_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `segment_prefs` (
  `user_id` bigint unsigned NOT NULL,
  `segment` varchar(16) NOT NULL,
  `sl_pct` decimal(6,2) DEFAULT NULL,
  `target_pct` decimal(6,2) DEFAULT NULL,
  `lots` int DEFAULT NULL,
  `updated_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `trail_activate_pct` decimal(6,2) DEFAULT NULL,
  `trail_buffer_pct` decimal(6,2) DEFAULT NULL,
  `trail_floor_pct` decimal(6,2) DEFAULT NULL,
  PRIMARY KEY (`user_id`,`segment`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `shadow_trade_geometry` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `day` date NOT NULL,
  `symbol` varchar(96) NOT NULL,
  `generator` varchar(48) DEFAULT NULL,
  `entry_order_id` varchar(64) DEFAULT NULL,
  `entry_time` datetime DEFAULT NULL,
  `entry_price` decimal(18,4) NOT NULL,
  `lot_size` int DEFAULT NULL,
  `qty_actual` int DEFAULT NULL,
  `sl_actual` decimal(18,4) DEFAULT NULL,
  `target_actual` decimal(18,4) DEFAULT NULL,
  `noise` decimal(18,6) DEFAULT NULL,
  `noise_pct` decimal(10,4) DEFAULT NULL,
  `noise_method` varchar(24) NOT NULL,
  `noise_bars` int DEFAULT NULL,
  `k_stop` decimal(6,2) DEFAULT NULL,
  `m_target` decimal(6,2) DEFAULT NULL,
  `sl_shadow` decimal(18,4) DEFAULT NULL,
  `target_shadow` decimal(18,4) DEFAULT NULL,
  `qty_shadow` int DEFAULT NULL,
  `risk_rupees` decimal(14,2) DEFAULT NULL,
  `reason` varchar(255) DEFAULT NULL,
  `evaluated` tinyint NOT NULL DEFAULT '0',
  `outcome_json` longtext,
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_trade` (`user_id`,`day`,`symbol`,`entry_time`),
  KEY `idx_day` (`day`),
  KEY `idx_eval` (`evaluated`,`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `shadow_trades` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned DEFAULT NULL,
  `strategy_id` bigint unsigned DEFAULT NULL,
  `day` date DEFAULT NULL,
  `underlying` varchar(40) DEFAULT NULL,
  `option_sym` varchar(64) DEFAULT NULL,
  `side` varchar(4) DEFAULT NULL,
  `conviction` decimal(6,2) DEFAULT NULL,
  `regime` varchar(16) DEFAULT NULL,
  `nifty_chg` decimal(8,3) DEFAULT NULL,
  `entry_hour` int DEFAULT NULL,
  `taken` tinyint DEFAULT '0',
  `entry_premium` decimal(12,2) DEFAULT NULL,
  `sl_price` decimal(12,2) DEFAULT NULL,
  `target_price` decimal(12,2) DEFAULT NULL,
  `low_seen` decimal(12,2) DEFAULT NULL,
  `high_seen` decimal(12,2) DEFAULT NULL,
  `status` varchar(10) DEFAULT 'open',
  `exit_premium` decimal(12,2) DEFAULT NULL,
  `exit_reason` varchar(12) DEFAULT NULL,
  `win` tinyint DEFAULT NULL,
  `pnl_pct` decimal(8,2) DEFAULT NULL,
  `created_at` datetime DEFAULT NULL,
  `resolved_at` datetime DEFAULT NULL,
  `gate` varchar(32) DEFAULT NULL,
  `news_sources` tinyint DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_day_sym` (`user_id`,`day`,`option_sym`),
  KEY `ix_status` (`user_id`,`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `signal_batches` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `generated_at` datetime NOT NULL,
  `signal_count` int NOT NULL DEFAULT '0',
  `elapsed_ms` int DEFAULT NULL,
  `halts_blocked` tinyint(1) NOT NULL DEFAULT '0',
  `raw_meta` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_signal_batches_generated` (`generated_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `signal_drivers` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `signal_id` bigint unsigned NOT NULL,
  `driver_order` int NOT NULL,
  `title` varchar(512) COLLATE utf8mb4_unicode_ci NOT NULL,
  `source` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `score` decimal(10,4) DEFAULT NULL,
  `published_at` datetime DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_signal_drivers_signal` (`signal_id`),
  CONSTRAINT `fk_signal_drivers_signal` FOREIGN KEY (`signal_id`) REFERENCES `signals` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `signal_gates` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `signal_id` bigint unsigned NOT NULL,
  `gate_id` int DEFAULT NULL,
  `gate_name` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `passed` tinyint(1) NOT NULL DEFAULT '0',
  `reason` text COLLATE utf8mb4_unicode_ci,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_signal_gates_signal` (`signal_id`),
  KEY `idx_signal_gates_passed` (`passed`),
  CONSTRAINT `fk_signal_gates_signal` FOREIGN KEY (`signal_id`) REFERENCES `signals` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `signal_notes` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `signal_id` bigint unsigned NOT NULL,
  `note_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `note_text` text COLLATE utf8mb4_unicode_ci NOT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_signal_notes_signal_type` (`signal_id`,`note_type`),
  CONSTRAINT `fk_signal_notes_signal` FOREIGN KEY (`signal_id`) REFERENCES `signals` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `signals` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `batch_id` bigint unsigned NOT NULL,
  `signal_external_id` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `symbol` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `side` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `sector` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `strike` decimal(18,4) DEFAULT NULL,
  `option_symbol` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `expiry_date` date DEFAULT NULL,
  `dte` int DEFAULT NULL,
  `underlying_ltp` decimal(18,4) DEFAULT NULL,
  `est_premium` decimal(18,4) DEFAULT NULL,
  `lot_size` int DEFAULT NULL,
  `entry_price` decimal(18,4) DEFAULT NULL,
  `sl` decimal(18,4) DEFAULT NULL,
  `target` decimal(18,4) DEFAULT NULL,
  `trade_cost` decimal(18,4) DEFAULT NULL,
  `conviction` decimal(12,4) DEFAULT NULL,
  `conviction_pct` decimal(10,4) DEFAULT NULL,
  `success_pct` decimal(10,4) DEFAULT NULL,
  `stale` tinyint(1) NOT NULL DEFAULT '0',
  `pcr` decimal(12,6) DEFAULT NULL,
  `iv` decimal(12,6) DEFAULT NULL,
  `iv_rank_json` longtext COLLATE utf8mb4_unicode_ci,
  `source` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_signals_batch_external` (`batch_id`,`signal_external_id`),
  KEY `idx_signals_symbol_created` (`symbol`,`created_at`),
  KEY `idx_signals_option_created` (`option_symbol`,`created_at`),
  KEY `idx_signals_conviction` (`conviction_pct`),
  CONSTRAINT `fk_signals_batch` FOREIGN KEY (`batch_id`) REFERENCES `signal_batches` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `signals_cache` (
  `user_id` bigint unsigned NOT NULL,
  `generated_at` datetime NOT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci NOT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`user_id`),
  CONSTRAINT `fk_signals_cache_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `sl_hold_shadow` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `day` date NOT NULL,
  `pos_id` bigint unsigned DEFAULT NULL,
  `display` varchar(96) DEFAULT NULL,
  `side` varchar(8) DEFAULT NULL,
  `entry_price` decimal(18,4) DEFAULT NULL,
  `stop_price` decimal(18,4) DEFAULT NULL,
  `ltp_at_trigger` decimal(18,4) DEFAULT NULL,
  `confident` tinyint DEFAULT NULL,
  `signals_json` longtext,
  `decision` varchar(16) DEFAULT NULL,
  `outcome_px` decimal(18,4) DEFAULT NULL,
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_user_day` (`user_id`,`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `spot_history_points` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `symbol` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `observed_at` datetime NOT NULL,
  `price_value` decimal(18,4) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_spot_history_symbol_time` (`symbol`,`observed_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `spread_positions` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned DEFAULT NULL,
  `strategy_id` bigint unsigned DEFAULT NULL,
  `spread_key` varchar(191) DEFAULT NULL,
  `underlying` varchar(32) DEFAULT NULL,
  `type` varchar(24) DEFAULT NULL,
  `expiry` varchar(16) DEFAULT NULL,
  `lots` int DEFAULT NULL,
  `lot_size` int DEFAULT NULL,
  `credit` decimal(12,2) DEFAULT NULL,
  `width` decimal(12,2) DEFAULT NULL,
  `max_loss` decimal(14,2) DEFAULT NULL,
  `max_profit` decimal(14,2) DEFAULT NULL,
  `legs_json` longtext,
  `breakevens` varchar(64) DEFAULT NULL,
  `current_value` decimal(12,2) DEFAULT NULL,
  `unrealised` decimal(14,2) DEFAULT NULL,
  `status` varchar(16) NOT NULL DEFAULT 'OPEN',
  `entry_time` datetime DEFAULT NULL,
  `exit_time` datetime DEFAULT NULL,
  `exit_value` decimal(12,2) DEFAULT NULL,
  `pnl` decimal(14,2) DEFAULT NULL,
  `exit_reason` varchar(24) DEFAULT NULL,
  `created_at` datetime DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_user_status` (`user_id`,`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `strategies` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `name` varchar(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `description` text COLLATE utf8mb4_unicode_ci,
  `type` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'manual',
  `segment` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'FNO',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'active',
  `allocation_mode` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'percent',
  `allocation_value` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `total_budget_inr` decimal(18,4) DEFAULT NULL,
  `current_capital` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `peak_capital` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `realised_pnl` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `unrealised_pnl` decimal(18,4) NOT NULL DEFAULT '0.0000',
  `max_drawdown_pct` decimal(10,4) NOT NULL DEFAULT '0.0000',
  `dd_baseline_at` datetime DEFAULT NULL,
  `rules_json` longtext COLLATE utf8mb4_unicode_ci,
  `rms_overrides_json` longtext COLLATE utf8mb4_unicode_ci,
  `source_prompt` text COLLATE utf8mb4_unicode_ci,
  `llm_version` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `paused_at` datetime DEFAULT NULL,
  `stopped_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_strategies_user_name` (`user_id`,`name`),
  KEY `idx_strategies_user_status` (`user_id`,`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `strategy_comments` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `strategy_id` bigint unsigned NOT NULL,
  `user_id` bigint unsigned NOT NULL,
  `body` text COLLATE utf8mb4_unicode_ci NOT NULL,
  `tag` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'note',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `deleted_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_strategy_comments_strategy` (`strategy_id`,`created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `strategy_signals` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `strategy_id` bigint unsigned NOT NULL,
  `user_id` bigint unsigned NOT NULL,
  `signal_id` bigint unsigned DEFAULT NULL,
  `symbol` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `side` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL,
  `conviction_pct` decimal(10,4) DEFAULT NULL,
  `decision` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  `reason_code` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `reason_text` varchar(500) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `resulting_trade_id` bigint unsigned DEFAULT NULL,
  `fired_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_strategy_signals_strategy_time` (`strategy_id`,`fired_at`),
  KEY `idx_strategy_signals_decision` (`strategy_id`,`decision`,`fired_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stream_health` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `ts` datetime NOT NULL,
  `market_open` tinyint(1) NOT NULL DEFAULT '0',
  `running` tinyint(1) NOT NULL DEFAULT '0',
  `tokens` int NOT NULL DEFAULT '0',
  `updates` bigint NOT NULL DEFAULT '0',
  `errors` bigint NOT NULL DEFAULT '0',
  `age_s` double DEFAULT NULL,
  `sampled` int NOT NULL DEFAULT '0',
  `moved` int NOT NULL DEFAULT '0',
  `still_streak` int NOT NULL DEFAULT '0',
  `verdict` varchar(12) NOT NULL DEFAULT 'ok',
  `fast_peak_tracked` int NOT NULL DEFAULT '-1',
  `fast_peak_ticks` bigint NOT NULL DEFAULT '-1',
  PRIMARY KEY (`id`),
  KEY `idx_stream_health_ts` (`ts`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `subscriptions` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `plan` varchar(16) NOT NULL,
  `status` varchar(16) NOT NULL DEFAULT 'active',
  `started_at` datetime NOT NULL,
  `expires_at` datetime DEFAULT NULL,
  `source` varchar(32) NOT NULL DEFAULT 'manual',
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_user` (`user_id`,`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `system_tuning` (
  `user_id` bigint unsigned NOT NULL DEFAULT '0',
  `param` varchar(64) NOT NULL,
  `value` varchar(64) DEFAULT NULL,
  `source` varchar(32) DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`user_id`,`param`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `tick_candles` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `token` varchar(64) NOT NULL,
  `bucket_ms` bigint NOT NULL,
  `o` decimal(18,4) NOT NULL,
  `h` decimal(18,4) NOT NULL,
  `l` decimal(18,4) NOT NULL,
  `c` decimal(18,4) NOT NULL,
  `ticks` int NOT NULL DEFAULT '0',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_tok_bucket` (`token`,`bucket_ms`),
  KEY `idx_tok_time` (`token`,`bucket_ms`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `track_seals` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `trade_count` int NOT NULL,
  `head_hash` char(64) NOT NULL,
  `sealed_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_user` (`user_id`,`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `trade_reasons` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `paper_order_id` bigint unsigned DEFAULT NULL,
  `paper_position_id` bigint unsigned DEFAULT NULL,
  `paper_trade_id` bigint unsigned DEFAULT NULL,
  `signal_external_id` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `reason_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `reason_text` text COLLATE utf8mb4_unicode_ci NOT NULL,
  `source_title` varchar(512) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `source_url` varchar(1024) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `source_score` decimal(10,4) DEFAULT NULL,
  `confidence_pct` decimal(10,4) DEFAULT NULL,
  `raw_payload` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_trade_reasons_user_time` (`user_id`,`created_at`),
  KEY `idx_trade_reasons_order` (`paper_order_id`),
  KEY `idx_trade_reasons_position` (`paper_position_id`),
  KEY `idx_trade_reasons_trade` (`paper_trade_id`),
  KEY `idx_trade_reasons_signal` (`signal_external_id`),
  CONSTRAINT `fk_trade_reasons_order` FOREIGN KEY (`paper_order_id`) REFERENCES `paper_orders` (`id`),
  CONSTRAINT `fk_trade_reasons_position` FOREIGN KEY (`paper_position_id`) REFERENCES `paper_positions` (`id`),
  CONSTRAINT `fk_trade_reasons_trade` FOREIGN KEY (`paper_trade_id`) REFERENCES `paper_trades` (`id`),
  CONSTRAINT `fk_trade_reasons_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `trade_signal_links` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `signal_id` bigint unsigned DEFAULT NULL,
  `signal_external_id` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `paper_order_id` bigint unsigned DEFAULT NULL,
  `paper_position_id` bigint unsigned DEFAULT NULL,
  `paper_trade_id` bigint unsigned DEFAULT NULL,
  `link_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_trade_signal_user_time` (`user_id`,`created_at`),
  KEY `idx_trade_signal_signal` (`signal_id`),
  KEY `idx_trade_signal_order` (`paper_order_id`),
  KEY `idx_trade_signal_position` (`paper_position_id`),
  KEY `idx_trade_signal_trade` (`paper_trade_id`),
  CONSTRAINT `fk_trade_signal_order` FOREIGN KEY (`paper_order_id`) REFERENCES `paper_orders` (`id`),
  CONSTRAINT `fk_trade_signal_position` FOREIGN KEY (`paper_position_id`) REFERENCES `paper_positions` (`id`),
  CONSTRAINT `fk_trade_signal_signal` FOREIGN KEY (`signal_id`) REFERENCES `signals` (`id`),
  CONSTRAINT `fk_trade_signal_trade` FOREIGN KEY (`paper_trade_id`) REFERENCES `paper_trades` (`id`),
  CONSTRAINT `fk_trade_signal_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `trend_orb_shadow` (
  `day` date NOT NULL,
  `underlying` varchar(16) NOT NULL,
  `side` varchar(2) NOT NULL,
  `or_high` decimal(12,2) DEFAULT NULL,
  `or_low` decimal(12,2) DEFAULT NULL,
  `entry_hm` char(5) DEFAULT NULL,
  `entry_spot` decimal(12,2) DEFAULT NULL,
  `stop_spot` decimal(12,2) DEFAULT NULL,
  `exit_hm` char(5) DEFAULT NULL,
  `exit_spot` decimal(12,2) DEFAULT NULL,
  `exit_how` varchar(16) DEFAULT NULL,
  `r_index` decimal(8,3) DEFAULT NULL,
  `option_sym` varchar(40) DEFAULT NULL,
  `opt_entry` decimal(12,2) DEFAULT NULL,
  `opt_exit` decimal(12,2) DEFAULT NULL,
  `opt_pnl_pct` decimal(8,2) DEFAULT NULL,
  `params` varchar(80) DEFAULT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`day`,`underlying`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `user_broker_configs` (
  `user_id` bigint unsigned NOT NULL,
  `broker` varchar(32) NOT NULL DEFAULT 'samco',
  `creds_encrypted` text,
  `status` varchar(16) NOT NULL DEFAULT 'connected',
  `live_opt_in` tinyint(1) NOT NULL DEFAULT '0',
  `updated_at` datetime NOT NULL,
  `account_name` varchar(128) DEFAULT NULL,
  PRIMARY KEY (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `user_llm_configs` (
  `user_id` bigint unsigned NOT NULL,
  `base_url` varchar(255) NOT NULL,
  `model` varchar(128) NOT NULL,
  `api_key_encrypted` text NOT NULL,
  `daily_budget_inr` decimal(10,2) NOT NULL DEFAULT '50.00',
  `spent_today` decimal(10,4) NOT NULL DEFAULT '0.0000',
  `spent_date` date DEFAULT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `user_profiles` (
  `user_id` bigint unsigned NOT NULL,
  `start_corpus` decimal(18,4) NOT NULL,
  `target_corpus` decimal(18,4) NOT NULL,
  `months` decimal(10,4) NOT NULL,
  `max_trades_per_day` int NOT NULL DEFAULT '3',
  `success_threshold` int NOT NULL DEFAULT '75',
  `index_threshold` int DEFAULT NULL,
  `sl_pct` decimal(10,4) NOT NULL,
  `target_pct` decimal(10,4) NOT NULL,
  `trail_activate_pct` decimal(10,4) NOT NULL,
  `trail_buffer_pct` decimal(10,4) NOT NULL,
  `trail_floor_pct` decimal(10,4) NOT NULL,
  `trail_target_buffer_pct` decimal(10,4) DEFAULT NULL,
  `trading_days` int NOT NULL,
  `total_return_pct` decimal(12,4) NOT NULL,
  `daily_target_pct` decimal(12,6) NOT NULL,
  `daily_target_inr` decimal(18,4) NOT NULL,
  `started_at` datetime NOT NULL,
  `deadline_date` date NOT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`user_id`),
  CONSTRAINT `fk_user_profiles_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `users` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `samco_uid` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `display_name` varchar(191) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `status` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'active',
  `onboarded` tinyint(1) NOT NULL DEFAULT '0',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_users_samco_uid` (`samco_uid`),
  KEY `idx_users_status` (`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `weekly_reviews` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `user_id` bigint unsigned NOT NULL,
  `generated_at` datetime NOT NULL,
  `trades` int NOT NULL DEFAULT '0',
  `wins` int NOT NULL DEFAULT '0',
  `losses` int NOT NULL DEFAULT '0',
  `win_rate` decimal(10,4) DEFAULT NULL,
  `week_pnl` decimal(18,4) DEFAULT NULL,
  `corpus` decimal(18,4) DEFAULT NULL,
  `multiplier` decimal(12,4) DEFAULT NULL,
  `milestones_achieved` int DEFAULT NULL,
  `raw_json` longtext COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `idx_weekly_reviews_user_generated` (`user_id`,`generated_at`),
  CONSTRAINT `fk_weekly_reviews_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40103 SET TIME_ZONE=@OLD_TIME_ZONE */;

/*!40101 SET SQL_MODE=@OLD_SQL_MODE */;
/*!40014 SET FOREIGN_KEY_CHECKS=@OLD_FOREIGN_KEY_CHECKS */;
/*!40014 SET UNIQUE_CHECKS=@OLD_UNIQUE_CHECKS */;
/*!40111 SET SQL_NOTES=@OLD_SQL_NOTES */;

