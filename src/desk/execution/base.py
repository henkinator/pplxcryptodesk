"""Broker protocol shared by paper and live execution backends."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderStatus(StrEnum):
    OPEN = "open"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"


@dataclass
class Order:
    """A single order record, uniform across paper and live brokers."""

    id: str
    symbol: str
    side: OrderSide
    quantity: float
    price: float
    status: OrderStatus
    venue: str = "paper"
    fee_usd: float = 0.0
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    filled_at: datetime | None = None


class Broker(Protocol):
    """Protocol every execution backend (paper/live) must satisfy."""

    def create_order(self, symbol: str, side: OrderSide, quantity: float, price: float) -> Order:
        """Submit a new order and return the resulting record."""
        ...

    def cancel_order(self, order_id: str) -> bool:
        """Cancel an open order. Returns True if canceled."""
        ...

    def fetch_open_orders(self) -> list[Order]:
        """Return all currently open orders."""
        ...
