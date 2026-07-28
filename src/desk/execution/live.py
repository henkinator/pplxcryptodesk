"""Live broker via CCXT — double-gated behind TRADE_MODE and an explicit
confirmation phrase, per the hard safety invariants.

`LiveBroker.__init__` raises `LiveTradingNotConfirmedError` unless BOTH:
  1. `settings.normalized_trade_mode == "live"`
  2. `settings.live_confirmed` (LIVE_TRADING_CONFIRM == "I_UNDERSTAND_THE_RISK")

There is no code path that bypasses this check, and this module never calls
any withdrawal endpoint.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from desk.config import Settings
from desk.costs.protocol import CostRecorder
from desk.data.exchanges import ExchangeGateway
from desk.execution.base import Order, OrderSide, OrderStatus
from desk.logging_setup import get_logger

logger = get_logger("execution.live")


class LiveTradingNotConfirmedError(RuntimeError):
    """Raised when live trading is attempted without both required gates."""


@dataclass
class LiveBroker:
    """Routes orders to the venue with the tightest spread among the
    provided, authenticated exchange gateways.

    Never calls any withdrawal endpoint. Requires explicit double
    confirmation at construction time.
    """

    gateways: dict[str, ExchangeGateway]
    settings: Settings
    cost_meter: CostRecorder | None = None

    def __post_init__(self) -> None:
        if not self.settings.live_trading_allowed:
            raise LiveTradingNotConfirmedError(
                "Live trading requires TRADE_MODE=live AND "
                "LIVE_TRADING_CONFIRM=I_UNDERSTAND_THE_RISK. "
                "Falling back to paper trading is the caller's responsibility."
            )
        authenticated = {k: v for k, v in self.gateways.items() if v.is_authenticated}
        if not authenticated:
            raise LiveTradingNotConfirmedError(
                "Live trading confirmed but no authenticated exchange gateways are "
                "available (missing API keys for all enabled venues)."
            )
        self._authenticated_gateways = authenticated
        logger.warning(
            "live_broker_initialized",
            extra={
                "extra_fields": {
                    "venues": sorted(authenticated.keys()),
                    "warning": "LIVE TRADING IS ACTIVE. Withdrawal permissions must remain "
                    "disabled on every exchange API key. This code never calls a "
                    "withdrawal endpoint, but you are responsible for the exchange-side "
                    "key permissions.",
                }
            },
        )

    def _best_venue(self, symbol: str) -> str:
        """Pick the authenticated venue with the tightest spread for ``symbol``."""
        best_venue = next(iter(self._authenticated_gateways))
        best_spread = float("inf")
        for venue, gateway in self._authenticated_gateways.items():
            spread = gateway.spread_bps(symbol)
            if spread is not None and spread < best_spread:
                best_spread = spread
                best_venue = venue
        return best_venue

    def create_order(self, symbol: str, side: OrderSide, quantity: float, price: float) -> Order:
        """Route and submit a real order via CCXT to the tightest-spread venue.

        This never calls a withdrawal endpoint. On any exchange error the
        order is marked REJECTED rather than raising, so the caller's
        pipeline can continue safely.
        """
        venue = self._best_venue(symbol)
        gateway = self._authenticated_gateways[venue]
        try:
            raw = gateway.client.create_order(symbol, "market", side.value, quantity)
        except Exception as exc:  # noqa: BLE001 - ccxt raises many exception types
            logger.error(
                "live_order_failed",
                extra={"extra_fields": {"symbol": symbol, "venue": venue, "error": str(exc)}},
            )
            return Order(
                id=str(uuid.uuid4()),
                symbol=symbol,
                side=side,
                quantity=quantity,
                price=price,
                status=OrderStatus.REJECTED,
                venue=venue,
                created_at=datetime.now(UTC),
            )
        fill_price = float(raw.get("average") or raw.get("price") or price)
        fee_info = raw.get("fee") or {}
        fee_usd = float(fee_info.get("cost") or 0.0)
        order = Order(
            id=str(raw.get("id") or uuid.uuid4()),
            symbol=symbol,
            side=side,
            quantity=float(raw.get("filled") or quantity),
            price=fill_price,
            status=OrderStatus.FILLED if raw.get("status") == "closed" else OrderStatus.OPEN,
            venue=venue,
            fee_usd=fee_usd,
            created_at=datetime.now(UTC),
            filled_at=datetime.now(UTC) if raw.get("status") == "closed" else None,
        )
        if self.cost_meter is not None and order.fee_usd:
            self.cost_meter.record_trading_fee(symbol, order.fee_usd, venue)
        logger.warning(
            "live_order_submitted",
            extra={
                "extra_fields": {
                    "symbol": symbol,
                    "side": side.value,
                    "venue": venue,
                    "quantity": order.quantity,
                    "price": order.price,
                }
            },
        )
        return order

    def cancel_order(self, order_id: str) -> bool:
        """Attempt to cancel an order on every authenticated venue until one
        succeeds. Never touches withdrawal endpoints."""
        for gateway in self._authenticated_gateways.values():
            try:
                gateway.client.cancel_order(order_id)
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def fetch_open_orders(self) -> list[Order]:
        """Aggregate open orders across all authenticated venues."""
        orders: list[Order] = []
        for venue, gateway in self._authenticated_gateways.items():
            try:
                raw_orders = gateway.client.fetch_open_orders()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "fetch_open_orders_failed",
                    extra={"extra_fields": {"venue": venue, "error": str(exc)}},
                )
                continue
            for raw in raw_orders:
                orders.append(
                    Order(
                        id=str(raw.get("id")),
                        symbol=str(raw.get("symbol")),
                        side=OrderSide(raw.get("side", "buy")),
                        quantity=float(raw.get("amount") or 0.0),
                        price=float(raw.get("price") or 0.0),
                        status=OrderStatus.OPEN,
                        venue=venue,
                    )
                )
        return orders
