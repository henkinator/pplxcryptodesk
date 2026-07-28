"""Simulated paper-trading broker: fills at last price + slippage/fees.

Persists every order to SQLite via :mod:`desk.portfolio.store` so paper
trading produces the exact same audit trail as live trading would.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from desk.costs.protocol import CostRecorder
from desk.execution.base import Order, OrderSide, OrderStatus
from desk.logging_setup import get_logger
from desk.portfolio.store import Store

logger = get_logger("execution.paper")


@dataclass
class PaperBroker:
    """Fills orders instantly at the provided reference price, adjusted for
    configurable slippage and taker fees, and records them to SQLite."""

    store: Store
    slippage_bps: float = 5.0
    taker_fee_bps: float = 7.0
    venue: str = "paper"
    cost_meter: CostRecorder | None = None

    def _apply_slippage(self, side: OrderSide, price: float) -> float:
        slip = price * (self.slippage_bps / 10_000)
        return price + slip if side == OrderSide.BUY else price - slip

    def create_order(self, symbol: str, side: OrderSide, quantity: float, price: float) -> Order:
        """Create and immediately fill a simulated order at ``price`` plus
        slippage, charging a taker fee. Records the fill to SQLite."""
        fill_price = self._apply_slippage(side, price)
        notional = quantity * fill_price
        fee_usd = notional * (self.taker_fee_bps / 10_000)

        order = Order(
            id=str(uuid.uuid4()),
            symbol=symbol,
            side=side,
            quantity=quantity,
            price=round(fill_price, 8),
            status=OrderStatus.FILLED,
            venue=self.venue,
            fee_usd=round(fee_usd, 8),
            created_at=datetime.now(UTC),
            filled_at=datetime.now(UTC),
        )
        self.store.record_order(order)
        if self.cost_meter is not None:
            self.cost_meter.record_trading_fee(symbol, order.fee_usd, self.venue)
        logger.info(
            "paper_order_filled",
            extra={
                "extra_fields": {
                    "symbol": symbol,
                    "side": side.value,
                    "quantity": quantity,
                    "fill_price": order.price,
                    "fee_usd": order.fee_usd,
                }
            },
        )
        return order

    def cancel_order(self, order_id: str) -> bool:
        """Paper orders fill instantly, so there is never anything open to
        cancel; always returns False."""
        logger.info("paper_cancel_noop", extra={"extra_fields": {"order_id": order_id}})
        return False

    def fetch_open_orders(self) -> list[Order]:
        """Paper orders fill instantly; there are never open orders."""
        return []
