"""Broker backed by the official Kraken CLI binary.

Command mapping:

* ``TRADE_MODE=paper`` -> ``kraken paper buy|sell ...`` (Kraken's own sandbox)
* ``TRADE_MODE=live``  -> ``kraken order buy|sell ...`` (REAL money)

The live path is subject to exactly the same double gate as
:class:`desk.execution.live.LiveBroker`: ``TRADE_MODE=live`` **and**
``LIVE_TRADING_CONFIRM=I_UNDERSTAND_THE_RISK``. There is no bypass. The
underlying :class:`~desk.data.kraken_cli.KrakenCli` wrapper additionally
hard-blocks every funding-movement subcommand.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from desk.config import Settings
from desk.costs.protocol import CostRecorder
from desk.data.kraken_cli import KrakenCli, KrakenCliError
from desk.execution.base import Order, OrderSide, OrderStatus
from desk.execution.live import LiveTradingNotConfirmedError
from desk.logging_setup import get_logger
from desk.portfolio.store import Store

logger = get_logger("execution.kraken_cli")

VENUE_PAPER = "kraken_cli_paper"
VENUE_LIVE = "kraken_cli_live"


@dataclass
class KrakenCliBroker:
    """Execute orders through the Kraken CLI, paper or live."""

    cli: KrakenCli
    settings: Settings
    store: Store
    cost_meter: CostRecorder | None = None
    taker_fee_bps: float = 26.0
    _live: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        requested_live = self.settings.normalized_trade_mode == "live"
        if requested_live and not self.settings.live_confirmed:
            raise LiveTradingNotConfirmedError(
                "Kraken CLI live trading requires TRADE_MODE=live AND "
                "LIVE_TRADING_CONFIRM=I_UNDERSTAND_THE_RISK."
            )
        self._live = requested_live
        if not self.cli.is_available():
            raise KrakenCliError(
                "Kraken CLI binary not found; cannot use the kraken_cli execution backend."
            )
        if self._live:
            logger.warning(
                "kraken_cli_live_enabled",
                extra={
                    "extra_fields": {
                        "warning": "LIVE Kraken CLI orders are enabled. Withdrawal "
                        "permissions must remain disabled on the Kraken API key."
                    }
                },
            )

    @property
    def venue(self) -> str:
        """Venue label recorded against each order."""
        return VENUE_LIVE if self._live else VENUE_PAPER

    def _order_args(self, symbol: str, side: OrderSide, quantity: float) -> list[str]:
        """Build the argv for a market order in the current trade mode."""
        from desk.data.kraken_cli import to_cli_symbol

        base = ["order"] if self._live else ["paper", "buy" if side == OrderSide.BUY else "sell"]
        if self._live:
            base.append(side.value)
        return [*base, to_cli_symbol(symbol), "--volume", str(quantity), "--type", "market"]

    def create_order(self, symbol: str, side: OrderSide, quantity: float, price: float) -> Order:
        """Submit a market order via the Kraken CLI and record the result."""
        args = self._order_args(symbol, side, quantity)
        try:
            raw = self.cli.run(args)
        except KrakenCliError as exc:
            logger.error(
                "kraken_cli_order_failed",
                extra={"extra_fields": {"symbol": symbol, "error": str(exc)}},
            )
            return Order(
                id=str(uuid.uuid4()),
                symbol=symbol,
                side=side,
                quantity=quantity,
                price=price,
                status=OrderStatus.REJECTED,
                venue=self.venue,
                created_at=datetime.now(UTC),
            )

        payload = raw[0] if isinstance(raw, list) and raw else raw
        payload = payload if isinstance(payload, dict) else {}
        fill_price = float(payload.get("price") or payload.get("average") or price)
        filled_qty = float(payload.get("volume") or payload.get("filled") or quantity)
        fee_usd = float(payload.get("fee") or filled_qty * fill_price * self.taker_fee_bps / 10_000)

        order = Order(
            id=str(payload.get("txid") or payload.get("id") or uuid.uuid4()),
            symbol=symbol,
            side=side,
            quantity=filled_qty,
            price=round(fill_price, 8),
            status=OrderStatus.FILLED,
            venue=self.venue,
            fee_usd=round(fee_usd, 8),
            created_at=datetime.now(UTC),
            filled_at=datetime.now(UTC),
        )
        self.store.record_order(order)
        if self.cost_meter is not None and order.fee_usd:
            self.cost_meter.record_trading_fee(symbol, order.fee_usd, self.venue)
        logger.info(
            "kraken_cli_order_filled",
            extra={
                "extra_fields": {
                    "symbol": symbol,
                    "side": side.value,
                    "venue": self.venue,
                    "quantity": order.quantity,
                    "price": order.price,
                }
            },
        )
        return order

    def cancel_order(self, order_id: str) -> bool:
        """Cancel an order by id. Returns True on success."""
        try:
            self.cli.run(["cancel", order_id])
        except KrakenCliError as exc:
            logger.warning(
                "kraken_cli_cancel_failed",
                extra={"extra_fields": {"order_id": order_id, "error": str(exc)}},
            )
            return False
        return True

    def fetch_open_orders(self) -> list[Order]:
        """Return open orders recorded in the local store for this venue.

        The Kraken CLI paper sandbox has no queryable open-order endpoint that
        is stable across versions, so the local audit trail is authoritative.
        """
        return [
            o
            for o in self.store.list_orders()
            if o.venue == self.venue and o.status == OrderStatus.OPEN
        ]
