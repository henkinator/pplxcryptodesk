"""Broker factory — the only place that constructs a broker.

Backend selection is ``execution.backend`` in ``config/config.yaml``, crossed
with the ``TRADE_MODE`` environment variable:

===============  ==================  ==========================================
backend          TRADE_MODE=paper    TRADE_MODE=live
===============  ==================  ==========================================
``paper``        PaperBroker         PaperBroker (simulation only, by design)
``ccxt``         PaperBroker         LiveBroker (needs LIVE_TRADING_CONFIRM)
``kraken_cli``   KrakenCliBroker     KrakenCliBroker (needs LIVE_TRADING_CONFIRM)
                 (``kraken paper``)  (``kraken order`` — REAL money)
===============  ==================  ==========================================

Whenever live trading is requested but not fully confirmed, or a backend
fails to construct for any reason, this factory falls back to
:class:`~desk.execution.paper.PaperBroker` rather than crashing.
"""

from __future__ import annotations

from desk.config import AppConfig, Settings
from desk.costs.protocol import CostRecorder
from desk.data.exchanges import ExchangeGateway
from desk.data.kraken_cli import KrakenCli, KrakenCliError
from desk.execution.base import Broker
from desk.execution.kraken_cli_broker import KrakenCliBroker
from desk.execution.live import LiveBroker, LiveTradingNotConfirmedError
from desk.execution.paper import PaperBroker
from desk.logging_setup import get_logger
from desk.portfolio.store import Store

logger = get_logger("execution.router")


def _paper_broker(
    settings: Settings, config: AppConfig, store: Store, cost_meter: CostRecorder | None
) -> PaperBroker:
    return PaperBroker(
        store=store,
        slippage_bps=config.execution.paper.slippage_bps,
        taker_fee_bps=config.execution.paper.taker_fee_bps,
        cost_meter=cost_meter,
    )


def get_broker(
    settings: Settings,
    config: AppConfig,
    store: Store,
    gateways: dict[str, ExchangeGateway] | None = None,
    cost_meter: CostRecorder | None = None,
) -> Broker:
    """Return the appropriate broker for the current configuration.

    Always degrades to :class:`PaperBroker` instead of raising.
    """
    backend = (config.execution.backend or "paper").strip().lower()

    if backend == "kraken_cli":
        try:
            return KrakenCliBroker(
                cli=KrakenCli(binary=settings.kraken_cli_bin or None),
                settings=settings,
                store=store,
                cost_meter=cost_meter,
            )
        except (LiveTradingNotConfirmedError, KrakenCliError) as exc:
            logger.warning(
                "kraken_cli_broker_falling_back_to_paper",
                extra={"extra_fields": {"reason": str(exc)}},
            )
            return _paper_broker(settings, config, store, cost_meter)

    if backend == "ccxt" and settings.normalized_trade_mode == "live":
        try:
            return LiveBroker(gateways=gateways or {}, settings=settings, cost_meter=cost_meter)
        except LiveTradingNotConfirmedError as exc:
            logger.warning(
                "live_broker_falling_back_to_paper",
                extra={"extra_fields": {"reason": str(exc)}},
            )

    return _paper_broker(settings, config, store, cost_meter)
