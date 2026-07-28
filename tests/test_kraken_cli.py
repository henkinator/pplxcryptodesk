"""Kraken CLI wrapper and broker — fully offline (subprocess is mocked)."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from desk.config import Settings
from desk.data import kraken_cli as kc
from desk.data.kraken_cli import (
    KrakenCli,
    KrakenCliBlockedCommandError,
    KrakenCliError,
    KrakenCliGateway,
    parse_cli_output,
    to_ccxt_symbol,
    to_cli_symbol,
)
from desk.execution.base import OrderSide, OrderStatus
from desk.execution.kraken_cli_broker import KrakenCliBroker
from desk.execution.live import LiveTradingNotConfirmedError


def _fake_run(stdout: str = "{}", returncode: int = 0, stderr: str = ""):
    """Return a monkeypatchable subprocess.run replacement capturing argv."""
    captured: dict[str, list[str]] = {}

    def _run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    return _run, captured


@pytest.fixture
def cli(monkeypatch) -> KrakenCli:
    monkeypatch.setattr(kc.shutil, "which", lambda _name: "/usr/local/bin/kraken")
    return KrakenCli()


# --- symbol normalisation ------------------------------------------------


@pytest.mark.parametrize(
    ("ccxt_symbol", "cli_symbol"),
    [("BTC/USD", "BTCUSD"), ("ETH/USDT", "ETHUSDT"), ("sol/eur", "SOLEUR")],
)
def test_to_cli_symbol(ccxt_symbol: str, cli_symbol: str) -> None:
    assert to_cli_symbol(ccxt_symbol) == cli_symbol


@pytest.mark.parametrize(
    ("cli_symbol", "ccxt_symbol"),
    [("BTCUSD", "BTC/USD"), ("ETHUSDT", "ETH/USDT"), ("SOLEUR", "SOL/EUR")],
)
def test_to_ccxt_symbol(cli_symbol: str, ccxt_symbol: str) -> None:
    assert to_ccxt_symbol(cli_symbol) == ccxt_symbol


def test_symbol_round_trip() -> None:
    assert to_ccxt_symbol(to_cli_symbol("BTC/USDT")) == "BTC/USDT"


def test_to_ccxt_symbol_prefers_longest_quote_match() -> None:
    """BTCUSDT must not resolve to BTC/USD with a dangling T."""
    assert to_ccxt_symbol("BTCUSDT") == "BTC/USDT"


# --- output parsing ------------------------------------------------------


def test_parse_plain_json_object() -> None:
    assert parse_cli_output('{"a": 1}') == {"a": 1}


def test_parse_json_array() -> None:
    assert parse_cli_output('[{"a": 1}, {"a": 2}]') == [{"a": 1}, {"a": 2}]


def test_parse_ndjson_lines() -> None:
    assert parse_cli_output('{"a": 1}\n{"a": 2}\n') == [{"a": 1}, {"a": 2}]


def test_parse_ndjson_skips_unparseable_lines() -> None:
    assert parse_cli_output('noise\n{"a": 1}\nmore noise') == [{"a": 1}]


def test_parse_empty_output_raises() -> None:
    with pytest.raises(KrakenCliError):
        parse_cli_output("   ")


def test_parse_garbage_raises() -> None:
    with pytest.raises(KrakenCliError):
        parse_cli_output("not json at all")


# --- allowlist / blocklist -----------------------------------------------


@pytest.mark.parametrize("command", ["withdraw", "transfer", "deposit", "stake", "subaccount"])
def test_funding_commands_are_permanently_blocked(cli: KrakenCli, command: str) -> None:
    with pytest.raises(KrakenCliBlockedCommandError):
        cli.run([command, "BTC"])


def test_non_allowlisted_command_is_rejected(cli: KrakenCli) -> None:
    with pytest.raises(KrakenCliBlockedCommandError):
        cli.run(["rm-rf", "everything"])


def test_empty_args_rejected(cli: KrakenCli) -> None:
    with pytest.raises(KrakenCliBlockedCommandError):
        cli.run([])


def test_allowlisted_command_appends_json_flag(cli: KrakenCli, monkeypatch) -> None:
    run, captured = _fake_run('{"ok": true}')
    monkeypatch.setattr(kc.subprocess, "run", run)
    cli.run(["ticker", "BTCUSD"])
    assert captured["cmd"][-2:] == ["-o", "json"]


# --- process handling ----------------------------------------------------


def test_missing_binary_raises_with_install_hint(monkeypatch) -> None:
    monkeypatch.setattr(kc.shutil, "which", lambda _name: None)
    with pytest.raises(KrakenCliError, match="kraken-cli-installer.sh"):
        KrakenCli().run(["status"])


def test_is_available_false_when_binary_missing(monkeypatch) -> None:
    monkeypatch.setattr(kc.shutil, "which", lambda _name: None)
    assert KrakenCli().is_available() is False


def test_nonzero_exit_raises(cli: KrakenCli, monkeypatch) -> None:
    run, _ = _fake_run(stdout="", returncode=2, stderr="boom")
    monkeypatch.setattr(kc.subprocess, "run", run)
    with pytest.raises(KrakenCliError, match="exited 2"):
        cli.run(["status"])


def test_timeout_raises(cli: KrakenCli, monkeypatch) -> None:
    def _raise(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd="kraken", timeout=1.0)

    monkeypatch.setattr(kc.subprocess, "run", _raise)
    with pytest.raises(KrakenCliError, match="timed out"):
        cli.run(["status"])


def test_status_returns_none_on_failure(cli: KrakenCli, monkeypatch) -> None:
    run, _ = _fake_run(stdout="", returncode=1)
    monkeypatch.setattr(kc.subprocess, "run", run)
    assert cli.status() is None


# --- gateway -------------------------------------------------------------


def test_gateway_ticker_normalisation(cli: KrakenCli, monkeypatch) -> None:
    run, _ = _fake_run('{"last": "101.5", "bid": "101.0", "ask": "102.0", "volume": "12"}')
    monkeypatch.setattr(kc.subprocess, "run", run)
    ticker = KrakenCliGateway(cli=cli).fetch_ticker("BTC/USD")
    assert ticker is not None
    assert ticker["last"] == 101.5
    assert ticker["symbol"] == "BTC/USD"


def test_gateway_ticker_returns_none_on_error(cli: KrakenCli, monkeypatch) -> None:
    run, _ = _fake_run(stdout="", returncode=1)
    monkeypatch.setattr(kc.subprocess, "run", run)
    assert KrakenCliGateway(cli=cli).fetch_ticker("BTC/USD") is None


def test_gateway_ohlcv_returns_expected_columns(cli: KrakenCli, monkeypatch) -> None:
    payload = (
        '{"candles": [{"time": 1, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10},'
        ' {"time": 2, "open": 1.5, "high": 2.5, "low": 1, "close": 2, "volume": 12}]}'
    )
    run, _ = _fake_run(payload)
    monkeypatch.setattr(kc.subprocess, "run", run)
    frame = KrakenCliGateway(cli=cli).fetch_ohlcv("BTC/USD", "1h", 100)
    assert list(frame.columns) == ["timestamp", "open", "high", "low", "close", "volume"]
    assert len(frame) == 2


def test_gateway_ohlcv_empty_on_failure(cli: KrakenCli, monkeypatch) -> None:
    run, _ = _fake_run(stdout="", returncode=1)
    monkeypatch.setattr(kc.subprocess, "run", run)
    assert KrakenCliGateway(cli=cli).fetch_ohlcv("BTC/USD").empty


def test_gateway_order_book_and_spread(cli: KrakenCli, monkeypatch) -> None:
    run, _ = _fake_run('{"bids": [[99.0, 1.0]], "asks": [[101.0, 1.0]]}')
    monkeypatch.setattr(kc.subprocess, "run", run)
    gateway = KrakenCliGateway(cli=cli)
    assert gateway.fetch_order_book("BTC/USD")["bids"] == [[99.0, 1.0]]
    assert gateway.spread_bps("BTC/USD") == pytest.approx(200.0)


def test_gateway_is_never_authenticated(cli: KrakenCli) -> None:
    assert KrakenCliGateway(cli=cli).is_authenticated() is False


# --- broker --------------------------------------------------------------


def test_broker_paper_mode_uses_paper_subcommand(cli, store, monkeypatch) -> None:
    run, captured = _fake_run('{"txid": "T1", "price": "100", "volume": "1"}')
    monkeypatch.setattr(kc.subprocess, "run", run)
    broker = KrakenCliBroker(cli=cli, settings=Settings(TRADE_MODE="paper"), store=store)
    order = broker.create_order("BTC/USD", OrderSide.BUY, 1.0, 100.0)
    assert captured["cmd"][1] == "paper"
    assert "order" not in captured["cmd"]
    assert order.status == OrderStatus.FILLED
    assert order.venue == "kraken_cli_paper"


def test_broker_live_mode_uses_order_subcommand(cli, store, monkeypatch) -> None:
    run, captured = _fake_run('{"txid": "T2", "price": "100", "volume": "1"}')
    monkeypatch.setattr(kc.subprocess, "run", run)
    settings = Settings(TRADE_MODE="live", LIVE_TRADING_CONFIRM="I_UNDERSTAND_THE_RISK")
    broker = KrakenCliBroker(cli=cli, settings=settings, store=store)
    broker.create_order("BTC/USD", OrderSide.BUY, 1.0, 100.0)
    assert captured["cmd"][1] == "order"
    assert captured["cmd"][2] == "buy"


def test_broker_live_refused_without_confirmation(cli, store) -> None:
    with pytest.raises(LiveTradingNotConfirmedError):
        KrakenCliBroker(cli=cli, settings=Settings(TRADE_MODE="live"), store=store)


def test_broker_refuses_when_binary_missing(store, monkeypatch) -> None:
    monkeypatch.setattr(kc.shutil, "which", lambda _name: None)
    with pytest.raises(KrakenCliError):
        KrakenCliBroker(cli=KrakenCli(), settings=Settings(TRADE_MODE="paper"), store=store)


def test_broker_records_rejected_order_on_cli_failure(cli, store, monkeypatch) -> None:
    run, _ = _fake_run(stdout="", returncode=1)
    monkeypatch.setattr(kc.subprocess, "run", run)
    broker = KrakenCliBroker(cli=cli, settings=Settings(TRADE_MODE="paper"), store=store)
    order = broker.create_order("BTC/USD", OrderSide.BUY, 1.0, 100.0)
    assert order.status == OrderStatus.REJECTED


def test_broker_order_is_persisted(cli, store, monkeypatch) -> None:
    run, _ = _fake_run('{"txid": "T3", "price": "100", "volume": "1"}')
    monkeypatch.setattr(kc.subprocess, "run", run)
    broker = KrakenCliBroker(cli=cli, settings=Settings(TRADE_MODE="paper"), store=store)
    broker.create_order("BTC/USD", OrderSide.BUY, 1.0, 100.0)
    assert len(store.list_orders("BTC/USD")) == 1
