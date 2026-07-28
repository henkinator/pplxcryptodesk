"""Structural type for the cost meter.

Execution backends need to report trading fees without importing
:class:`desk.costs.meter.CostMeter` directly — that would create an import
cycle (meter -> store -> execution.base -> ...). A Protocol gives full type
safety with zero coupling.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class CostRecorder(Protocol):
    """Anything able to record an exchange trading fee."""

    def record_trading_fee(self, symbol: str, fee_usd: float, venue: str) -> None:
        """Record an exchange trading fee paid on a fill."""
        ...
