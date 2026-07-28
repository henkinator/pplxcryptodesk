"""Pre-trade risk gate and position sizing.

`RiskEngine.check_entry` is the single choke point every new position must
pass through before an order is created (paper or live). It never mutates
the kill switch file and always returns a structured, explainable result.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from desk.config import RiskConfig
from desk.risk import kill_switch


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class GateResult:
    """Outcome of a pre-trade risk check."""

    allowed: bool
    reasons: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PositionSizeResult:
    """Outcome of position sizing for an approved entry."""

    quantity: float
    notional_usd: float
    stop_loss_price: float
    take_profit_price: float
    risk_usd: float


@dataclass(frozen=True)
class PortfolioState:
    """Snapshot of portfolio state the risk engine needs to evaluate gates.

    Constructed by the caller (typically `portfolio.manager`) from the
    current SQLite state; the risk engine itself holds no persistent state.
    """

    equity_usd: float
    peak_equity_usd: float
    starting_equity_today_usd: float
    open_position_count: int
    trades_today: int
    last_entry_time_by_symbol: dict[str, datetime] = field(default_factory=dict)
    last_data_timestamp_by_symbol: dict[str, datetime] = field(default_factory=dict)


def _round_to_precision(value: float, precision: float) -> float:
    """Round ``value`` down to the nearest multiple of ``precision`` (a step size)."""
    if precision <= 0:
        return value
    steps = math.floor(value / precision)
    return round(steps * precision, 12)


@dataclass
class RiskEngine:
    """Deterministic, side-effect-free (except reading the kill switch file)
    pre-trade risk gate and position sizing calculator."""

    config: RiskConfig
    trade_mode: str
    control_dir: str = "control"
    now_fn: Callable[[], datetime] = field(default=_utc_now)

    def _now(self) -> datetime:
        return self.now_fn()

    def check_entry(
        self,
        symbol: str,
        state: PortfolioState,
        universe_symbols: set[str] | None = None,
        is_exit: bool = False,
    ) -> GateResult:
        """Evaluate whether a NEW entry (or exit) for ``symbol`` is allowed.

        Exits are always allowed through this gate except when explicitly
        blocked elsewhere (the kill switch never blocks exits, per the hard
        safety invariant); pass ``is_exit=True`` to skip entry-only checks.
        """
        reasons: list[str] = []

        # 1. External kill switch: blocks entries only, never exits.
        if not is_exit and kill_switch.is_active(self.control_dir):
            reasons.append(
                f"Kill switch active at {kill_switch.kill_switch_path(self.control_dir)} — "
                "new entries blocked (exits still allowed)"
            )

        if is_exit:
            return GateResult(allowed=True, reasons=["Exit order: risk gate bypassed for exits"])

        # 2. Trade mode sanity (paper/live normalisation already happened
        #    upstream in Settings; this is a defense-in-depth re-check).
        if self.trade_mode not in ("paper", "live"):
            reasons.append(
                f"Unknown trade mode {self.trade_mode!r}, defaulting to paper-safe block"
            )

        # 3. Daily loss cap.
        if state.starting_equity_today_usd > 0:
            daily_pnl_pct = (
                state.equity_usd - state.starting_equity_today_usd
            ) / state.starting_equity_today_usd
            if daily_pnl_pct <= -abs(self.config.daily_loss_cap_pct):
                reasons.append(
                    f"Daily loss cap breached: {daily_pnl_pct:.2%} <= "
                    f"-{self.config.daily_loss_cap_pct:.2%}"
                )

        # 4. Max drawdown from peak equity.
        if state.peak_equity_usd > 0:
            drawdown_pct = (state.peak_equity_usd - state.equity_usd) / state.peak_equity_usd
            if drawdown_pct >= abs(self.config.max_drawdown_pct):
                reasons.append(
                    f"Max drawdown breached: {drawdown_pct:.2%} >= "
                    f"{self.config.max_drawdown_pct:.2%}"
                )

        # 5. Max concurrent positions.
        if state.open_position_count >= self.config.max_concurrent_positions:
            reasons.append(
                f"Max concurrent positions reached: {state.open_position_count} >= "
                f"{self.config.max_concurrent_positions}"
            )

        # 6. Max trades per day.
        if state.trades_today >= self.config.max_trades_per_day:
            reasons.append(
                f"Max trades/day reached: {state.trades_today} >= {self.config.max_trades_per_day}"
            )

        # 7. Symbol allowlist (empty allowlist means "derive from universe").
        allowlist = set(self.config.symbol_allowlist) or (universe_symbols or set())
        if allowlist and symbol not in allowlist:
            reasons.append(f"Symbol {symbol} not in allowlist/universe")

        # 8. Cooldown per symbol.
        last_entry = state.last_entry_time_by_symbol.get(symbol)
        if last_entry is not None:
            elapsed = self._now() - last_entry
            cooldown = timedelta(minutes=self.config.cooldown_minutes_per_symbol)
            if elapsed < cooldown:
                remaining = cooldown - elapsed
                reasons.append(
                    f"Cooldown active for {symbol}: "
                    f"{remaining.total_seconds() / 60:.1f} min remaining"
                )

        # 9. Stale data check.
        last_data = state.last_data_timestamp_by_symbol.get(symbol)
        if last_data is not None:
            staleness = self._now() - last_data
            max_staleness = timedelta(minutes=self.config.max_data_staleness_minutes)
            if staleness > max_staleness:
                reasons.append(
                    f"Market data for {symbol} stale: {staleness.total_seconds() / 60:.1f} min old "
                    f"> {self.config.max_data_staleness_minutes} min limit"
                )
        else:
            reasons.append(f"No market data timestamp available for {symbol}")

        return GateResult(allowed=len(reasons) == 0, reasons=reasons)

    def position_size(
        self,
        equity_usd: float,
        entry_price: float,
        atr_value: float,
        risk_fraction: float | None = None,
        precision: float = 1e-6,
    ) -> PositionSizeResult:
        """Compute quantity using a 1.5x-ATR stop and a risk fraction of equity.

        ``risk_fraction`` defaults to the midpoint of the configured
        min/max per-trade risk range. Take-profit is set at
        ``take_profit_r_multiple`` times the stop distance (R-multiple).
        """
        if entry_price <= 0:
            return PositionSizeResult(0.0, 0.0, 0.0, 0.0, 0.0)

        if risk_fraction is None:
            risk_fraction = (
                self.config.risk_per_trade_pct_min + self.config.risk_per_trade_pct_max
            ) / 2
        risk_fraction = max(
            self.config.risk_per_trade_pct_min,
            min(self.config.risk_per_trade_pct_max, risk_fraction),
        )

        stop_distance = max(atr_value, 0.0) * self.config.atr_stop_multiple
        if stop_distance <= 0:
            # Fall back to a conservative 1% stop distance if ATR is unavailable.
            stop_distance = entry_price * 0.01

        risk_usd = equity_usd * risk_fraction
        raw_quantity = risk_usd / stop_distance
        quantity = _round_to_precision(raw_quantity, precision)

        notional = quantity * entry_price
        # Cap by max position notional.
        if notional > self.config.max_position_notional_usd and entry_price > 0:
            quantity = _round_to_precision(
                self.config.max_position_notional_usd / entry_price, precision
            )
            notional = quantity * entry_price

        # Enforce minimum notional: if we can't meet it, return zero quantity
        # (the caller should treat this as "do not trade").
        if notional < self.config.min_notional_usd:
            return PositionSizeResult(0.0, 0.0, 0.0, 0.0, 0.0)

        stop_loss_price = entry_price - stop_distance
        take_profit_price = entry_price + stop_distance * self.config.take_profit_r_multiple

        return PositionSizeResult(
            quantity=quantity,
            notional_usd=round(notional, 8),
            stop_loss_price=round(max(stop_loss_price, 0.0), 8),
            take_profit_price=round(take_profit_price, 8),
            risk_usd=round(risk_usd, 8),
        )
