"""Pydantic models for YAML-based application configuration.

Mirrors `samco-team/llm-gateway-api/config/models/config.py` — each top-level
section maps to a key in `config/<env>.yaml`. Secrets (passwords, HMAC keys,
API keys) are NOT loaded from YAML; they come from env vars or k8s Secrets
and are layered in by `config_loader.py`.
"""

from __future__ import annotations

from pydantic import BaseModel


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 3031
    debug: bool = False
    log_level: str = "info"


class DatabaseConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 3306
    database: str = "india_trade_brain"
    user: str = "itb"
    password: str = ""


class CorsConfig(BaseModel):
    enabled: bool = True
    origins: list[str] = []
    allow_credentials: bool = True
    allow_methods: list[str] = ["*"]
    allow_headers: list[str] = ["*"]


class AuthConfig(BaseModel):
    """Cookie HMAC + samco-session AES-256-GCM seed.

    Sourced from YAML (config/<env>.yaml ``auth.*``) OR the SESSION_SECRET
    and DB_ENCRYPTION_KEY env vars — env vars override YAML at load time.
    Either source must supply non-empty values for beta/prod or boot
    fails. Treat ``db_encryption_key`` as durable forever; rotating it
    makes existing samco_sessions encrypted rows unreadable.
    """
    session_secret: str = ""
    db_encryption_key: str = ""


class LlmConfig(BaseModel):
    gateway_url: str = "https://api.openai.com/v1"   # any OpenAI-compatible endpoint
    gateway_key: str = ""
    default_model: str = "gpt-4o-mini"
    inr_per_usd: float = 88.0
    daily_budget_inr: float = 100.0
    cache_ttl_ms: int = 24 * 3600 * 1000
    timeout_ms: int = 30000
    news_enabled: bool = True
    daily_summary: bool = True


class TradingConfig(BaseModel):
    dry_run: bool = False
    starting_corpus: float = 100000
    max_trades_per_day: int = 20
    max_concurrent_positions: int = 5
    risk_per_trade_pct: float = 35
    sl_pct: float = 30
    target_pct: float = 50
    max_vix: float = 22
    min_dte: int = 0
    bounce_drop_pct: float = 1.5
    bounce_rally_pct: float = 1.5
    paper_slippage_pct: float = 0.5
    sell_margin_mult: float = 5
    daily_loss_pct: float = 20
    weekly_loss_pct: float = 35
    monthly_loss_pct: float = 50
    # Per-symbol max quantity — safety net against rule bugs that fire huge
    # quantities. Effective only on BUYs (SELLs reduce exposure).
    max_qty_per_symbol: int = 10000
    # Per-segment gross-exposure cap as % of corpus. equity_cash + equity_etf
    # + equity_mis + fno are each capped independently.
    max_segment_exposure_pct: float = 60
    # Per-sector cap; advisory_pass if symbol isn't in the sector map.
    max_sector_exposure_pct: float = 40
    # Portfolio-wide gross-exposure cap as % of corpus — sum across all
    # segments. Default 90% leaves a 10% buffer for slippage + margin
    # variation. Hard reject when breached.
    max_portfolio_exposure_pct: float = 90
    # Per-strategy max drawdown — when a strategy's peak-to-trough
    # equity-curve drawdown breaches this, the drawdown monitor
    # auto-pauses it (BRD 4.5.3 "Max drawdown circuit"). User can
    # resume after reviewing.
    # Raised 2026-05-25 25 → 80 → 300 over the same session. Real
    # intraday options PnL can give back >2× peak on a single bad cluster
    # of fills (observed 275.81% dd in a 10-min window). Below 300 the
    # circuit re-pauses constantly and the user has to manually resume.
    # Per-trade SL (sl_pct=30) and the day_peak_lock (arms at ₹10k peak)
    # are the meaningful risk caps now; the strategy-DD circuit only
    # catches truly extreme runaway losses.
    #
    # RESET TO 30 (2026-08-12), because the METRIC changed underneath it.
    # Every number above — 80, 300, "275.81% in a 10-min window" — came from
    # the old formula, which divided the loss by the strategy's own PEAK
    # PROFIT rather than by its capital. That ratio is unbounded as the peak
    # approaches zero, which is why three-digit "drawdowns" looked normal and
    # why the ceiling kept being raised to escape them. strategy_stats now
    # measures drawdown against the capital envelope, the standard definition,
    # so the readings are 1-2 orders of magnitude smaller and 300 would never
    # trip — leaving the account with NO strategy-level circuit at all.
    # 30% of allocated capital is a real breaker again. Do not raise this
    # without checking which denominator produced the number you are reacting
    # to. See memory/strategy-dd-circuit-false-pause.
    max_strategy_drawdown_pct: float = 30
    # Day-peak P&L lock (BRD 4.5.3, extension 2026-05-25).
    # Tracks realised+unrealised intraday total against its high-water mark.
    # Arms only after the day's peak crosses ``day_peak_arm_inr`` so routine
    # morning fluctuations don't trip it. Once armed, trips when the bleed
    # from peak exceeds the LARGER of:
    #   - ``day_peak_drop_pct`` of peak (percentage envelope), or
    #   - ``day_peak_drop_abs_inr`` (absolute floor in INR).
    # Profile-overridable via dayPeakArmInr / dayPeakDropPct /
    # dayPeakDropAbsInr; see app/services/day_peak_lock.py.
    day_peak_arm_inr: float = 10000
    day_peak_drop_pct: float = 40
    day_peak_drop_abs_inr: float = 15000
    # Symbol-fanout batch size — caps peak concurrent Samco calls per
    # wave during signal generation / quote refresh. Lowered when Samco
    # returns 429s; raised when scans take too long. See
    # app/utils/batching.py — every fan-out reads this. 2026-05-25.
    scan_batch_size: int = 100
    # Index-reversal threshold (pp). monitor._tick_for_uid closes a
    # position with reason INDEX_REVERSAL when NIFTY's changePct has
    # moved this many percentage points against the position's
    # directional thesis since open. Tighten for faster bailouts, loosen
    # to tolerate intraday noise. Built 2026-06-01 after the 2026-05-27
    # -₹108k bleed that day_peak_lock missed (peak never armed).
    index_reversal_threshold_pct: float = 0.5
    blackout_min: int = 30
    max_consec_losses: int = 2
    iv_spike_pct: float = 20
    auto_min_entry_mins: int = 9 * 60 + 20
    auto_max_entry_mins: int = 15 * 60


class LogConfig(BaseModel):
    dir: str = "./logs"


class Samco3Config(BaseModel):
    """Samco 3.0 adapter — calls Samco GraphQL microservices directly.

    URL resolution per microservice: ``https://{prefix}{ms}.{domain}/graphql``.
    For prod the user confirmed ``prefix=""``, ``domain`` (unused here).

    Auth: ~95% of authenticated endpoints take ``userid`` + ``sessionid``
    (header case varies per op — adapter normalises both). A handful add
    ``device`` and ``appid`` (Global Search, etc.). Pre-login OTP gen
    uses an entirely different header model — adapter handles that
    branch internally.
    """

    enabled: bool = False
    prefix: str = ""
    domain: str = ""
    app_id: str = ""                    # Samco app id (some endpoints require it)
    device: str = "server"              # arbitrary device label — Samco logs it
    timeout_s: int = 15
    request_log: bool = False           # log every GraphQL POST when debugging
    # Hard outbound rate cap, enforced by app.utils.rate_limiter via
    # samco3._graphql. Default 10 r/s is well under any documented Samco
    # ceiling and absorbs the 09:15–11:00 IST signal-generation spike
    # that triggered the 2026-06-01 escalation. Raise cautiously and
    # only after watching ``rate_limiter_throttled`` log volume.
    max_requests_per_second: int = 10


class AryaConfig(BaseModel):
    """arya — our in-memory market-data replica, over gRPC. Replaces the live-quote
    path of the Samco GraphQL middleware (quotes, multi-quote, option chain, market
    data). Search / expiry / historical candles are NOT served by arya and stay on
    the samco3 GraphQL path.

    When ``enabled`` is true, ``samco3.get_quote`` / ``multi_quote`` /
    ``get_market_data`` / ``get_option_chain`` route to arya instead of GraphQL.
    """

    enabled: bool = False
    grpc_host: str = "127.0.0.1"
    grpc_port: int = 50051
    tls: bool = False                   # arya is plaintext h2c locally; TLS at the edge in prod
    tls_ca_cert: str = ""               # PEM bundle when tls=True; empty = system trust
    deadline_s: float = 5.0             # per-RPC timeout
    # If arya errors/unreachable and ``fallback_graphql`` is true, the call falls back
    # to the samco3 GraphQL path (when that is also enabled). Off by default —
    # "replace entirely": surface arya failures rather than silently dual-source.
    fallback_graphql: bool = False


class Config(BaseModel):
    """Top-level config loaded from `config/<APP_PROFILE>.yaml`."""

    app_profile: str = "dev"
    server: ServerConfig = ServerConfig()
    database: DatabaseConfig = DatabaseConfig()
    cors: CorsConfig = CorsConfig()
    auth: AuthConfig = AuthConfig()
    llm: LlmConfig = LlmConfig()
    trading: TradingConfig = TradingConfig()
    samco3: Samco3Config = Samco3Config()
    arya: AryaConfig = AryaConfig()
    log: LogConfig = LogConfig()
