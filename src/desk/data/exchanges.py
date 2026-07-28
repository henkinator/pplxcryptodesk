"""CCXT wrapper for building exchange clients and fetching market data.

Reads API credentials from :class:`desk.config.Settings`. Exchanges with no
configured credentials are still usable in public (unauthenticated) mode for
market data such as tickers and OHLCV; only order/balance calls require keys.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd
from tenacity import retry, stop_after_attempt, wait_exponential

from desk.config import Settings
from desk.logging_setup import get_logger

logger = get_logger("data.exchanges")

SUPPORTED_EXCHANGES = ("cryptocom", "binance", "bybit", "okx", "kraken")

_CCXT_ID_OVERRIDES = {
    "cryptocom": "cryptocom",
}


def _credentials_for(settings: Settings, exchange_id: str) -> dict[str, str]:
    mapping = {
        "cryptocom": (settings.cryptocom_api_key, settings.cryptocom_api_secret, None),
        "binance": (settings.binance_api_key, settings.binance_api_secret, None),
        "bybit": (settings.bybit_api_key, settings.bybit_api_secret, None),
        "okx": (settings.okx_api_key, settings.okx_api_secret, settings.okx_api_password),
        "kraken": (settings.kraken_api_key, settings.kraken_api_secret, None),
    }
    key, secret, password = mapping.get(exchange_id, ("", "", None))
    creds: dict[str, str] = {}
    if key:
        creds["apiKey"] = key
    if secret:
        creds["secret"] = secret
    if password:
        creds["password"] = password
    return creds


def build_exchange(exchange_id: str, settings: Settings) -> Any:
    """Instantiate a CCXT exchange object for ``exchange_id``.

    Returns ``None`` (and logs a warning) if the ccxt id is unknown. Missing
    credentials are fine for public market-data endpoints.
    """
    import ccxt  # local import: keeps import time / test collection fast

    ccxt_id = _CCXT_ID_OVERRIDES.get(exchange_id, exchange_id)
    exchange_class = getattr(ccxt, ccxt_id, None)
    if exchange_class is None:
        logger.warning("unknown_exchange", extra={"extra_fields": {"exchange_id": exchange_id}})
        return None
    creds = _credentials_for(settings, exchange_id)
    exchange = exchange_class({**creds, "enableRateLimit": True})
    return exchange


@dataclass
class ExchangeGateway:
    """High-level, resilient façade over one CCXT exchange instance."""

    exchange_id: str
    client: Any

    @property
    def is_authenticated(self) -> bool:
        return bool(getattr(self.client, "apiKey", None))

    @retry(reraise=True, stop=stop_after_attempt(3), wait=wait_exponential(multiplier=0.5, max=4))
    def fetch_ticker(self, symbol: str) -> dict[str, Any] | None:
        """Fetch the latest ticker for ``symbol`` (e.g. ``BTC/USD``)."""
        try:
            ticker: dict[str, Any] = self.client.fetch_ticker(symbol)
            return ticker
        except Exception as exc:  # noqa: BLE001 - ccxt raises many exception types
            logger.warning(
                "fetch_ticker_failed",
                extra={
                    "extra_fields": {
                        "exchange": self.exchange_id,
                        "symbol": symbol,
                        "error": str(exc),
                    }
                },
            )
            return None

    @retry(reraise=True, stop=stop_after_attempt(3), wait=wait_exponential(multiplier=0.5, max=4))
    def fetch_ohlcv(self, symbol: str, timeframe: str = "1h", limit: int = 300) -> pd.DataFrame:
        """Fetch OHLCV candles as a DataFrame with columns
        [timestamp, open, high, low, close, volume]. Empty DataFrame on failure.
        """
        try:
            raw: list[list[float]] = self.client.fetch_ohlcv(
                symbol, timeframe=timeframe, limit=limit
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "fetch_ohlcv_failed",
                extra={
                    "extra_fields": {
                        "exchange": self.exchange_id,
                        "symbol": symbol,
                        "error": str(exc),
                    }
                },
            )
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])
        frame = pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"])
        if not frame.empty:
            frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
        return frame

    def fetch_order_book(self, symbol: str, limit: int = 20) -> dict[str, Any] | None:
        """Fetch the order book for ``symbol``. ``None`` on failure."""
        try:
            book: dict[str, Any] = self.client.fetch_order_book(symbol, limit=limit)
            return book
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "fetch_order_book_failed",
                extra={
                    "extra_fields": {
                        "exchange": self.exchange_id,
                        "symbol": symbol,
                        "error": str(exc),
                    }
                },
            )
            return None

    def fetch_balance(self) -> dict[str, Any] | None:
        """Fetch account balances. Requires authentication; ``None`` if not
        authenticated or on error."""
        if not self.is_authenticated:
            logger.warning(
                "fetch_balance_unauthenticated",
                extra={"extra_fields": {"exchange": self.exchange_id}},
            )
            return None
        try:
            balance: dict[str, Any] = self.client.fetch_balance()
            return balance
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "fetch_balance_failed",
                extra={"extra_fields": {"exchange": self.exchange_id, "error": str(exc)}},
            )
            return None

    def spread_bps(self, symbol: str) -> float | None:
        """Return the bid/ask spread in basis points, or ``None`` if unavailable."""
        book = self.fetch_order_book(symbol, limit=5)
        if not book:
            return None
        bids = book.get("bids") or []
        asks = book.get("asks") or []
        if not bids or not asks:
            return None
        best_bid = bids[0][0]
        best_ask = asks[0][0]
        if not best_bid or not best_ask:
            return None
        mid = (best_bid + best_ask) / 2
        if mid <= 0:
            return None
        return float((best_ask - best_bid) / mid * 10_000)


def build_gateways(
    settings: Settings, enabled: tuple[str, ...] | list[str]
) -> dict[str, ExchangeGateway]:
    """Build :class:`ExchangeGateway` objects for every enabled exchange id."""
    gateways: dict[str, ExchangeGateway] = {}
    for exchange_id in enabled:
        if exchange_id not in SUPPORTED_EXCHANGES:
            logger.warning(
                "unsupported_exchange", extra={"extra_fields": {"exchange_id": exchange_id}}
            )
            continue
        try:
            client = build_exchange(exchange_id, settings)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "exchange_build_failed",
                extra={"extra_fields": {"exchange_id": exchange_id, "error": str(exc)}},
            )
            continue
        if client is not None:
            gateways[exchange_id] = ExchangeGateway(exchange_id=exchange_id, client=client)
    return gateways
