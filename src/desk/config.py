"""Application configuration: environment settings + YAML config loading.

All secrets (API keys, tokens) come from environment variables or a local
``.env`` file — never from the YAML config files, and never logged.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

TRADE_MODE_PAPER = "paper"
TRADE_MODE_LIVE = "live"
LIVE_CONFIRM_PHRASE = "I_UNDERSTAND_THE_RISK"


class Settings(BaseSettings):
    """Environment-derived settings.

    Secrets are stored here but must never be logged. Use
    :func:`redact` when displaying anything derived from this object.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- safety / trade mode -------------------------------------------------
    trade_mode: str = Field(default=TRADE_MODE_PAPER, alias="TRADE_MODE")
    live_trading_confirm: str = Field(default="", alias="LIVE_TRADING_CONFIRM")

    # --- perplexity sonar ------------------------------------------------------
    perplexity_api_key: str = Field(default="", alias="PERPLEXITY_API_KEY")
    perplexity_model: str = Field(default="sonar", alias="PERPLEXITY_MODEL")

    # --- coinmarketcap -----------------------------------------------------
    coinmarketcap_api_key: str = Field(default="", alias="COINMARKETCAP_API_KEY")

    # --- exchanges -----------------------------------------------------------
    cryptocom_api_key: str = Field(default="", alias="CRYPTOCOM_API_KEY")
    cryptocom_api_secret: str = Field(default="", alias="CRYPTOCOM_API_SECRET")
    binance_api_key: str = Field(default="", alias="BINANCE_API_KEY")
    binance_api_secret: str = Field(default="", alias="BINANCE_API_SECRET")
    bybit_api_key: str = Field(default="", alias="BYBIT_API_KEY")
    bybit_api_secret: str = Field(default="", alias="BYBIT_API_SECRET")
    okx_api_key: str = Field(default="", alias="OKX_API_KEY")
    okx_api_secret: str = Field(default="", alias="OKX_API_SECRET")
    okx_api_password: str = Field(default="", alias="OKX_API_PASSWORD")
    kraken_api_key: str = Field(default="", alias="KRAKEN_API_KEY")
    kraken_api_secret: str = Field(default="", alias="KRAKEN_API_SECRET")

    # --- kraken cli (optional transport) -------------------------------------
    kraken_cli_bin: str = Field(default="", alias="KRAKEN_CLI_BIN")

    # --- notifications (outbound only) --------------------------------------
    telegram_bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")
    telegram_chat_id: str = Field(default="", alias="TELEGRAM_CHAT_ID")
    slack_webhook_url: str = Field(default="", alias="SLACK_WEBHOOK_URL")
    slack_bot_token: str = Field(default="", alias="SLACK_BOT_TOKEN")
    slack_channel_id: str = Field(default="", alias="SLACK_CHANNEL_ID")

    # --- app / runtime -------------------------------------------------------
    desk_config_dir: str = Field(default="config", alias="DESK_CONFIG_DIR")
    desk_db_path: str = Field(default="data/desk.sqlite3", alias="DESK_DB_PATH")
    desk_cache_dir: str = Field(default="data/cache", alias="DESK_CACHE_DIR")
    desk_log_level: str = Field(default="INFO", alias="DESK_LOG_LEVEL")
    desk_log_json: bool = Field(default=True, alias="DESK_LOG_JSON")

    @property
    def normalized_trade_mode(self) -> str:
        """Return ``"live"`` only if explicitly set, else ``"paper"``.

        Any value other than the two recognised modes silently falls back
        to paper trading, per the hard safety invariant.
        """
        mode = (self.trade_mode or "").strip().lower()
        if mode == TRADE_MODE_LIVE:
            return TRADE_MODE_LIVE
        return TRADE_MODE_PAPER

    @property
    def live_confirmed(self) -> bool:
        """True only if the exact live-trading confirmation phrase is set."""
        return self.live_trading_confirm.strip() == LIVE_CONFIRM_PHRASE

    @property
    def live_trading_allowed(self) -> bool:
        """Both gates must be satisfied for live trading to be permitted."""
        return self.normalized_trade_mode == TRADE_MODE_LIVE and self.live_confirmed

    def configured_exchanges(self) -> list[str]:
        """Return exchange ids that have both a key and secret present."""
        pairs = {
            "cryptocom": (self.cryptocom_api_key, self.cryptocom_api_secret),
            "binance": (self.binance_api_key, self.binance_api_secret),
            "bybit": (self.bybit_api_key, self.bybit_api_secret),
            "okx": (self.okx_api_key, self.okx_api_secret),
            "kraken": (self.kraken_api_key, self.kraken_api_secret),
        }
        return [name for name, (key, secret) in pairs.items() if key and secret]


def redact(value: str, keep: int = 4) -> str:
    """Return a redacted preview of a secret, safe for logs/CLI display."""
    if not value:
        return "<not set>"
    if len(value) <= keep:
        return "*" * len(value)
    return f"{value[:keep]}{'*' * max(len(value) - keep, 4)}"


@dataclass(frozen=True)
class UniverseConfig:
    top_n: int = 30
    watchlist: tuple[str, ...] = ("BTC", "ETH", "SOL")
    blocklist: tuple[str, ...] = ("USDT", "USDC", "DAI", "BUSD", "TUSD", "FDUSD")
    quote_currency: str = "USD"


@dataclass(frozen=True)
class VenuesConfig:
    enabled: tuple[str, ...] = ("cryptocom", "binance", "bybit", "okx", "kraken")
    ohlcv_timeframe: str = "1h"
    ohlcv_limit: int = 300


@dataclass(frozen=True)
class DataConfig:
    """Market-data transport selection.

    ``ccxt``       -- always use the CCXT multi-venue gateways.
    ``kraken_cli`` -- always use the Kraken CLI binary.
    ``auto``       -- use the Kraken CLI when the binary is present and
                      healthy (needs no API keys), else fall back to CCXT.
    """

    market_source: str = "ccxt"

    def resolved_source(self, kraken_cli_available: bool) -> str:
        """Return the concrete transport to use given host capabilities."""
        source = (self.market_source or "ccxt").strip().lower()
        if source == "kraken_cli":
            return "kraken_cli"
        if source == "auto":
            return "kraken_cli" if kraken_cli_available else "ccxt"
        return "ccxt"


@dataclass(frozen=True)
class IndicatorsConfig:
    rsi_period: int = 14
    rsi_overbought: float = 70.0
    rsi_oversold: float = 30.0
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    bollinger_period: int = 20
    bollinger_std: float = 2.0
    ema_fast: int = 9
    ema_slow: int = 21
    atr_period: int = 14
    volume_zscore_period: int = 20


@dataclass(frozen=True)
class TechnicalWeightsConfig:
    rsi: float = 0.20
    macd: float = 0.25
    bollinger: float = 0.15
    ema_cross: float = 0.20
    volume: float = 0.20


@dataclass(frozen=True)
class AggregateConfig:
    """Score-blending and veto configuration.

    The qualitative layer is veto-only and hard-capped at
    ``desk.signals.aggregate.MAX_QUALITATIVE_WEIGHT`` (0.15). Values above the
    cap are clamped at runtime and logged; they are not honoured.
    """

    technical_weight: float = 0.85
    qualitative_weight: float = 0.15
    act_threshold: float = 7.0
    watch_threshold: float = 4.0

    # --- hard veto triggers (never fire on a neutral fallback signal) -------
    #: Sonar confidence at or below this forces SKIP.
    veto_confidence_at_or_below: float = 3.0
    #: Regulatory-risk labels that force SKIP.
    veto_regulatory_risk_levels: tuple[str, ...] = ("high", "severe", "critical")
    #: Wash-trading labels that force SKIP.
    veto_wash_trading_levels: tuple[str, ...] = ("high", "likely", "suspected", "confirmed")


@dataclass(frozen=True)
class QualitativeConfig:
    model: str = "sonar"
    timeout_seconds: int = 30
    max_retries: int = 3
    cache_ttl_seconds: int = 3600
    neutral_score: float = 5.0
    cost_per_request_usd: float = 0.005


@dataclass(frozen=True)
class PaperExecutionConfig:
    starting_equity_usd: float = 10_000.0
    slippage_bps: float = 5.0
    taker_fee_bps: float = 7.0


@dataclass(frozen=True)
class LiveExecutionConfig:
    prefer_tight_spread: bool = True


@dataclass(frozen=True)
class ExecutionConfig:
    #: ``paper`` | ``ccxt`` | ``kraken_cli``. Crossed with TRADE_MODE; see README.
    backend: str = "paper"
    paper: PaperExecutionConfig = field(default_factory=PaperExecutionConfig)
    live: LiveExecutionConfig = field(default_factory=LiveExecutionConfig)


@dataclass(frozen=True)
class ReportingConfig:
    timezone: str = "UTC"
    daily_report_hour_utc: int = 22
    weekly_report_weekday: str = "sun"
    weekly_report_hour_utc: int = 23


@dataclass(frozen=True)
class RiskConfig:
    daily_loss_cap_pct: float = 0.05
    max_drawdown_pct: float = 0.15
    max_concurrent_positions: int = 5
    max_trades_per_day: int = 10
    risk_per_trade_pct_min: float = 0.01
    risk_per_trade_pct_max: float = 0.02
    atr_stop_multiple: float = 1.5
    take_profit_r_multiple: float = 2.0
    symbol_allowlist: tuple[str, ...] = ()
    cooldown_minutes_per_symbol: int = 60
    min_notional_usd: float = 10.0
    max_position_notional_usd: float = 2000.0
    max_data_staleness_minutes: int = 30


@dataclass(frozen=True)
class ScheduleJobConfig:
    enabled: bool
    cron: dict[str, str]
    description: str = ""


@dataclass(frozen=True)
class AppConfig:
    """Fully parsed application configuration (non-secret)."""

    universe: UniverseConfig = field(default_factory=UniverseConfig)
    venues: VenuesConfig = field(default_factory=VenuesConfig)
    data: DataConfig = field(default_factory=DataConfig)
    indicators: IndicatorsConfig = field(default_factory=IndicatorsConfig)
    technical_weights: TechnicalWeightsConfig = field(default_factory=TechnicalWeightsConfig)
    aggregate: AggregateConfig = field(default_factory=AggregateConfig)
    qualitative: QualitativeConfig = field(default_factory=QualitativeConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    reporting: ReportingConfig = field(default_factory=ReportingConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    schedule: dict[str, ScheduleJobConfig] = field(default_factory=dict)


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        return {}
    return data


def load_app_config(config_dir: str | Path = "config") -> AppConfig:
    """Load and merge YAML config files from ``config_dir`` into an AppConfig.

    Missing files or missing keys silently fall back to dataclass defaults,
    so the app can run with zero configuration present.
    """
    config_dir = Path(config_dir)
    main = _read_yaml(config_dir / "config.yaml")
    risk_raw = _read_yaml(config_dir / "risk_rules.yaml").get("risk", {})
    schedule_raw = _read_yaml(config_dir / "schedule.yaml").get("jobs", {})

    universe = UniverseConfig(
        **{
            **UniverseConfig().__dict__,
            **{
                k: (tuple(v) if isinstance(v, list) else v)
                for k, v in main.get("universe", {}).items()
            },
        }
    )
    venues = VenuesConfig(
        **{
            **VenuesConfig().__dict__,
            **{
                k: (tuple(v) if isinstance(v, list) else v)
                for k, v in main.get("venues", {}).items()
            },
        }
    )
    indicators = IndicatorsConfig(**{**IndicatorsConfig().__dict__, **main.get("indicators", {})})
    technical_weights = TechnicalWeightsConfig(
        **{**TechnicalWeightsConfig().__dict__, **main.get("technical_weights", {})}
    )
    aggregate = AggregateConfig(
        **{
            **AggregateConfig().__dict__,
            **{
                k: (tuple(str(i).lower() for i in v) if isinstance(v, list) else v)
                for k, v in main.get("aggregate", {}).items()
            },
        }
    )
    qualitative = QualitativeConfig(
        **{**QualitativeConfig().__dict__, **main.get("qualitative", {})}
    )

    data_cfg = DataConfig(**{**DataConfig().__dict__, **main.get("data", {})})

    exec_raw = main.get("execution", {})
    paper = PaperExecutionConfig(**{**PaperExecutionConfig().__dict__, **exec_raw.get("paper", {})})
    live = LiveExecutionConfig(**{**LiveExecutionConfig().__dict__, **exec_raw.get("live", {})})
    execution = ExecutionConfig(
        backend=str(exec_raw.get("backend", ExecutionConfig().backend)),
        paper=paper,
        live=live,
    )

    reporting = ReportingConfig(**{**ReportingConfig().__dict__, **main.get("reporting", {})})

    risk_defaults = RiskConfig().__dict__
    risk_merged = {
        k: (tuple(v) if isinstance(v, list) else v)
        for k, v in risk_raw.items()
        if k in risk_defaults
    }
    risk = RiskConfig(**{**risk_defaults, **risk_merged})

    schedule = {
        name: ScheduleJobConfig(
            enabled=bool(job.get("enabled", True)),
            cron={k: str(v) for k, v in job.get("cron", {}).items()},
            description=str(job.get("description", "")),
        )
        for name, job in schedule_raw.items()
    }

    return AppConfig(
        universe=universe,
        venues=venues,
        data=data_cfg,
        indicators=indicators,
        technical_weights=technical_weights,
        aggregate=aggregate,
        qualitative=qualitative,
        execution=execution,
        reporting=reporting,
        risk=risk,
        schedule=schedule,
    )


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached process-wide Settings instance."""
    return Settings()


def get_app_config(settings: Settings | None = None) -> AppConfig:
    """Load AppConfig using the configured (or default) config directory."""
    settings = settings or get_settings()
    return load_app_config(settings.desk_config_dir)
