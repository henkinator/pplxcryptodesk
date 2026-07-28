"""Broker behaviour, safety gates, and router backend selection."""

from __future__ import annotations

import pytest

from desk.config import AppConfig, ExecutionConfig, PaperExecutionConfig, Settings
from desk.execution.base import OrderSide, OrderStatus
from desk.execution.live import LiveBroker, LiveTradingNotConfirmedError
from desk.execution.paper import PaperBroker
from desk.execution.router import get_broker

# --- paper broker --------------------------------------------------------


def test_paper_buy_fills_above_reference_price(store) -> None:
    broker = PaperBroker(store=store, slippage_bps=10.0, taker_fee_bps=0.0)
    order = broker.create_order("BTC/USD", OrderSide.BUY, 1.0, 100.0)
    assert order.status == OrderStatus.FILLED
    assert order.price == pytest.approx(100.10)


def test_paper_sell_fills_below_reference_price(store) -> None:
    broker = PaperBroker(store=store, slippage_bps=10.0, taker_fee_bps=0.0)
    order = broker.create_order("BTC/USD", OrderSide.SELL, 1.0, 100.0)
    assert order.price == pytest.approx(99.90)


def test_paper_fee_is_bps_of_notional(store) -> None:
    broker = PaperBroker(store=store, slippage_bps=0.0, taker_fee_bps=7.0)
    order = broker.create_order("BTC/USD", OrderSide.BUY, 2.0, 100.0)
    assert order.fee_usd == pytest.approx(200.0 * 0.0007)


def test_paper_order_is_persisted(store) -> None:
    broker = PaperBroker(store=store)
    broker.create_order("ETH/USD", OrderSide.BUY, 1.0, 50.0)
    assert len(store.list_orders("ETH/USD")) == 1


def test_paper_zero_slippage_fills_at_reference(store) -> None:
    broker = PaperBroker(store=store, slippage_bps=0.0, taker_fee_bps=0.0)
    assert broker.create_order("BTC/USD", OrderSide.BUY, 1.0, 100.0).price == pytest.approx(100.0)


# --- live gating ---------------------------------------------------------


def test_live_broker_refuses_in_paper_mode() -> None:
    settings = Settings(TRADE_MODE="paper", LIVE_TRADING_CONFIRM="I_UNDERSTAND_THE_RISK")
    with pytest.raises(LiveTradingNotConfirmedError):
        LiveBroker(gateways={}, settings=settings)


def test_live_broker_refuses_without_confirmation_phrase() -> None:
    settings = Settings(TRADE_MODE="live", LIVE_TRADING_CONFIRM="")
    with pytest.raises(LiveTradingNotConfirmedError):
        LiveBroker(gateways={}, settings=settings)


def test_live_broker_refuses_with_wrong_confirmation_phrase() -> None:
    settings = Settings(TRADE_MODE="live", LIVE_TRADING_CONFIRM="yes please")
    with pytest.raises(LiveTradingNotConfirmedError):
        LiveBroker(gateways={}, settings=settings)


def test_live_broker_refuses_when_no_authenticated_venues() -> None:
    """Both gates satisfied but zero usable venues must still refuse."""
    settings = Settings(TRADE_MODE="live", LIVE_TRADING_CONFIRM="I_UNDERSTAND_THE_RISK")
    with pytest.raises(LiveTradingNotConfirmedError):
        LiveBroker(gateways={}, settings=settings)


def test_unknown_trade_mode_normalises_to_paper() -> None:
    assert Settings(TRADE_MODE="LIVE_PLEASE").normalized_trade_mode == "paper"


def test_trade_mode_live_is_case_insensitive() -> None:
    assert Settings(TRADE_MODE="LIVE").normalized_trade_mode == "live"


def test_live_trading_allowed_requires_both_gates() -> None:
    assert not Settings(TRADE_MODE="live").live_trading_allowed
    assert not Settings(LIVE_TRADING_CONFIRM="I_UNDERSTAND_THE_RISK").live_trading_allowed
    assert Settings(
        TRADE_MODE="live", LIVE_TRADING_CONFIRM="I_UNDERSTAND_THE_RISK"
    ).live_trading_allowed


# --- router --------------------------------------------------------------


def _config(backend: str) -> AppConfig:
    return AppConfig(execution=ExecutionConfig(backend=backend, paper=PaperExecutionConfig()))


def test_router_defaults_to_paper_broker(store, paper_settings) -> None:
    broker = get_broker(paper_settings, _config("paper"), store)
    assert isinstance(broker, PaperBroker)


def test_router_ccxt_backend_in_paper_mode_returns_paper(store, paper_settings) -> None:
    broker = get_broker(paper_settings, _config("ccxt"), store)
    assert isinstance(broker, PaperBroker)


def test_router_falls_back_to_paper_when_live_unconfirmed(store) -> None:
    settings = Settings(TRADE_MODE="live", LIVE_TRADING_CONFIRM="")
    broker = get_broker(settings, _config("ccxt"), store)
    assert isinstance(broker, PaperBroker)


def test_router_falls_back_when_kraken_cli_missing(store, paper_settings, monkeypatch) -> None:
    monkeypatch.setenv("PATH", "")
    broker = get_broker(paper_settings, _config("kraken_cli"), store)
    assert isinstance(broker, PaperBroker)


def test_router_unknown_backend_returns_paper(store, paper_settings) -> None:
    assert isinstance(get_broker(paper_settings, _config("nonsense"), store), PaperBroker)
