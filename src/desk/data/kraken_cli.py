"""Thin, safety-constrained wrapper around the official Kraken CLI.

The Kraken CLI (https://github.com/krakenfx/kraken-cli) is a single
zero-dependency Rust binary exposing Kraken market data, account operations,
and a first-party paper-trading sandbox. Public market data requires no API
keys, which makes it a useful zero-credential quick-start transport.

Design rules enforced here:

* Every invocation appends ``-o json`` and parses JSON **or** NDJSON.
* Only subcommands on :data:`ALLOWED_COMMANDS` may run. Anything else raises.
* Funding-movement commands (``withdraw``, ``transfer``, ...) are hard-blocked
  at this layer regardless of trade mode — the desk must never be able to move
  funds off the exchange.
* Secrets are never passed as CLI arguments (argv is world-readable in the
  process table). Credentials come from the Kraken CLI's own credential store
  or its environment variables.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from desk.logging_setup import get_logger

logger = get_logger("data.kraken_cli")

DEFAULT_BINARY_NAME = "kraken"
DEFAULT_TIMEOUT = 30.0

#: Subcommands this project is permitted to invoke.
ALLOWED_COMMANDS: frozenset[str] = frozenset(
    {
        "status",
        "version",
        "ticker",
        "ohlc",
        "orderbook",
        "trades",
        "balance",
        "positions",
        "paper",
        "order",
        "cancel",
    }
)

#: Subcommands that are *never* allowed, even if added to the allowlist by
#: mistake. Checked first, so this always wins.
BLOCKED_COMMANDS: frozenset[str] = frozenset(
    {
        "withdraw",
        "withdrawal",
        "transfer",
        "send",
        "fund",
        "funding",
        "deposit",
        "subaccount",
        "earn",
        "stake",
        "unstake",
    }
)

#: Kraken CLI OHLC ``--interval`` values are minutes.
_TIMEFRAME_MINUTES: dict[str, int] = {
    "1m": 1,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "4h": 240,
    "1d": 1440,
    "1w": 10080,
}


class KrakenCliError(RuntimeError):
    """Raised when the Kraken CLI is missing, fails, or returns bad output."""


class KrakenCliBlockedCommandError(KrakenCliError):
    """Raised when a blocked or non-allowlisted subcommand is attempted."""


def to_cli_symbol(symbol: str) -> str:
    """Convert a CCXT-style symbol (``BTC/USD``) to Kraken CLI style (``BTCUSD``)."""
    return symbol.replace("/", "").replace("-", "").upper()


def to_ccxt_symbol(
    symbol: str,
    quote_currencies: tuple[str, ...] = ("USDT", "USDC", "USD", "EUR", "GBP", "BTC", "ETH"),
) -> str:
    """Convert a Kraken CLI symbol (``BTCUSD``) back to CCXT style (``BTC/USD``).

    Longer quote currencies are tested first so ``BTCUSDT`` resolves to
    ``BTC/USDT`` rather than ``BTCUSD`` + a stray ``T``.
    """
    upper = symbol.replace("/", "").replace("-", "").upper()
    for quote in sorted(quote_currencies, key=len, reverse=True):
        if upper.endswith(quote) and len(upper) > len(quote):
            return f"{upper[: -len(quote)]}/{quote}"
    return upper


def parse_cli_output(raw: str) -> Any:
    """Parse Kraken CLI stdout, accepting either a JSON document or NDJSON.

    Returns the parsed object for plain JSON, or a list of objects for NDJSON.
    Raises :class:`KrakenCliError` when nothing parseable is found.
    """
    text = (raw or "").strip()
    if not text:
        raise KrakenCliError("Kraken CLI returned empty output")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    records: list[Any] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if not records:
        raise KrakenCliError(f"Kraken CLI output was not valid JSON or NDJSON: {text[:200]!r}")
    return records


@dataclass
class KrakenCli:
    """Locate and invoke the Kraken CLI binary."""

    binary: str | None = None
    timeout: float = DEFAULT_TIMEOUT

    def resolve_binary(self) -> str | None:
        """Return the path to the Kraken CLI binary, or None if not found."""
        if self.binary:
            candidate = Path(self.binary)
            if candidate.exists():
                return str(candidate)
            found = shutil.which(self.binary)
            if found:
                return found
            return None
        return shutil.which(DEFAULT_BINARY_NAME)

    def is_available(self) -> bool:
        """True if the binary can be located on this host."""
        return self.resolve_binary() is not None

    def run(self, args: list[str], timeout: float | None = None) -> Any:
        """Run ``kraken <args> -o json`` and return the parsed output.

        Raises :class:`KrakenCliBlockedCommandError` for disallowed subcommands
        and :class:`KrakenCliError` for missing binaries, non-zero exits,
        timeouts, or unparseable output.
        """
        if not args:
            raise KrakenCliBlockedCommandError("No Kraken CLI subcommand supplied")

        subcommand = args[0].lower()
        if subcommand in BLOCKED_COMMANDS:
            raise KrakenCliBlockedCommandError(
                f"Kraken CLI subcommand {subcommand!r} is permanently blocked: "
                "this application must never move funds."
            )
        if subcommand not in ALLOWED_COMMANDS:
            raise KrakenCliBlockedCommandError(
                f"Kraken CLI subcommand {subcommand!r} is not on the allowlist "
                f"({', '.join(sorted(ALLOWED_COMMANDS))})"
            )

        binary = self.resolve_binary()
        if binary is None:
            raise KrakenCliError(
                "Kraken CLI binary not found. Install it with:\n"
                "  curl --proto '=https' --tlsv1.2 -LsSf "
                "https://github.com/krakenfx/kraken-cli/releases/latest/download/"
                "kraken-cli-installer.sh | sh"
            )

        cmd = [binary, *args, "-o", "json"]
        logger.debug("kraken_cli_exec", extra={"extra_fields": {"cmd": " ".join(cmd)}})
        try:
            proc = subprocess.run(  # noqa: S603 - argv list, no shell, allowlisted subcommand
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout or self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise KrakenCliError(f"Kraken CLI timed out after {timeout or self.timeout}s") from exc
        except OSError as exc:
            raise KrakenCliError(f"Failed to execute Kraken CLI: {exc}") from exc

        if proc.returncode != 0:
            raise KrakenCliError(
                f"Kraken CLI exited {proc.returncode} for {subcommand!r}: "
                f"{(proc.stderr or '').strip()[:300]}"
            )
        return parse_cli_output(proc.stdout)

    # --- introspection -----------------------------------------------------

    def version(self) -> str | None:
        """Return the CLI version string, or None if unavailable."""
        try:
            data = self.run(["version"])
        except KrakenCliError:
            return None
        if isinstance(data, dict):
            for key in ("version", "cli_version", "app_version"):
                if key in data:
                    return str(data[key])
        return str(data)

    def status(self) -> dict[str, Any] | None:
        """Return ``kraken status`` output, or None if the call fails."""
        try:
            data = self.run(["status"])
        except KrakenCliError as exc:
            logger.warning("kraken_cli_status_failed", extra={"extra_fields": {"error": str(exc)}})
            return None
        return data if isinstance(data, dict) else {"result": data}


def _first_record(data: Any) -> dict[str, Any]:
    if isinstance(data, list) and data:
        head = data[0]
        return head if isinstance(head, dict) else {}
    return data if isinstance(data, dict) else {}


def _coerce_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@dataclass
class KrakenCliGateway:
    """Market-data gateway backed by the Kraken CLI.

    Mirrors the surface of :class:`desk.data.exchanges.ExchangeGateway` so the
    two transports are interchangeable for the signal layer.
    """

    cli: KrakenCli
    name: str = "kraken_cli"

    def is_authenticated(self) -> bool:
        """Public market data needs no credentials, so this is always False."""
        return False

    def fetch_ticker(self, symbol: str) -> dict[str, Any] | None:
        """Return a normalised ticker dict, or None on failure."""
        try:
            data = _first_record(self.cli.run(["ticker", to_cli_symbol(symbol)]))
        except KrakenCliError as exc:
            logger.warning(
                "kraken_cli_ticker_failed",
                extra={"extra_fields": {"symbol": symbol, "error": str(exc)}},
            )
            return None
        last = _coerce_float(data.get("last") or data.get("price") or data.get("close"))
        return {
            "symbol": symbol,
            "last": last,
            "bid": _coerce_float(data.get("bid")),
            "ask": _coerce_float(data.get("ask")),
            "baseVolume": _coerce_float(data.get("volume") or data.get("base_volume")),
        }

    def fetch_ohlcv(self, symbol: str, timeframe: str = "1h", limit: int = 300) -> pd.DataFrame:
        """Return an OHLCV DataFrame with the same columns as the CCXT path."""
        columns = ["timestamp", "open", "high", "low", "close", "volume"]
        interval = _TIMEFRAME_MINUTES.get(timeframe, 60)
        try:
            data = self.cli.run(["ohlc", to_cli_symbol(symbol), "--interval", str(interval)])
        except KrakenCliError as exc:
            logger.warning(
                "kraken_cli_ohlc_failed",
                extra={"extra_fields": {"symbol": symbol, "error": str(exc)}},
            )
            return pd.DataFrame(columns=columns)

        rows: list[dict[str, Any]] = []
        candles = data.get("candles") if isinstance(data, dict) else data
        if not isinstance(candles, list):
            return pd.DataFrame(columns=columns)
        for candle in candles:
            if isinstance(candle, dict):
                rows.append(
                    {
                        "timestamp": candle.get("time") or candle.get("timestamp"),
                        "open": _coerce_float(candle.get("open")),
                        "high": _coerce_float(candle.get("high")),
                        "low": _coerce_float(candle.get("low")),
                        "close": _coerce_float(candle.get("close")),
                        "volume": _coerce_float(candle.get("volume")),
                    }
                )
            elif isinstance(candle, list | tuple) and len(candle) >= 6:
                rows.append(
                    {
                        "timestamp": candle[0],
                        "open": _coerce_float(candle[1]),
                        "high": _coerce_float(candle[2]),
                        "low": _coerce_float(candle[3]),
                        "close": _coerce_float(candle[4]),
                        "volume": _coerce_float(candle[5]),
                    }
                )
        if not rows:
            return pd.DataFrame(columns=columns)
        frame = pd.DataFrame(rows, columns=columns).dropna(subset=["close"])
        return frame.tail(limit).reset_index(drop=True)

    def fetch_order_book(self, symbol: str, limit: int = 20) -> dict[str, Any] | None:
        """Return ``{"bids": [[price, size], ...], "asks": [...]}`` or None."""
        try:
            data = _first_record(
                self.cli.run(["orderbook", to_cli_symbol(symbol), "--count", str(limit)])
            )
        except KrakenCliError as exc:
            logger.warning(
                "kraken_cli_orderbook_failed",
                extra={"extra_fields": {"symbol": symbol, "error": str(exc)}},
            )
            return None

        def _levels(key: str) -> list[list[float]]:
            out: list[list[float]] = []
            for level in data.get(key, []) or []:
                if isinstance(level, dict):
                    price = _coerce_float(level.get("price"))
                    size = _coerce_float(
                        level.get("volume") or level.get("size") or level.get("qty")
                    )
                elif isinstance(level, list | tuple) and len(level) >= 2:
                    price, size = _coerce_float(level[0]), _coerce_float(level[1])
                else:
                    continue
                if price is not None and size is not None:
                    out.append([price, size])
            return out

        return {"symbol": symbol, "bids": _levels("bids"), "asks": _levels("asks")}

    def spread_bps(self, symbol: str) -> float | None:
        """Return the top-of-book spread in basis points, or None."""
        book = self.fetch_order_book(symbol, limit=1)
        if not book or not book["bids"] or not book["asks"]:
            return None
        bid, ask = book["bids"][0][0], book["asks"][0][0]
        mid = (bid + ask) / 2
        if mid <= 0:
            return None
        return (ask - bid) / mid * 10_000
