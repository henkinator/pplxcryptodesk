"""Portfolio management: open/close positions, SL/TP monitoring, and
performance metrics (PnL, R-multiple, win rate, profit factor, expectancy,
daily Sharpe ratio)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from desk.execution.base import Broker, OrderSide
from desk.logging_setup import get_logger
from desk.portfolio.store import Position, Store
from desk.risk.engine import PortfolioState

logger = get_logger("portfolio.manager")


@dataclass(frozen=True)
class PerformanceMetrics:
    """Aggregate performance metrics computed from closed positions.

    Cost fields make API spend and exchange fees visible alongside trading
    performance, so a strategy that is profitable before costs but loses
    money after intelligence + trading costs is never hidden.
    """

    total_trades: int
    win_rate: float
    profit_factor: float
    expectancy_r: float
    total_pnl_usd: float
    sharpe_daily: float
    avg_r_multiple: float
    total_trading_fees_usd: float = 0.0
    total_intelligence_cost_usd: float = 0.0
    intelligence_cost_per_signal_usd: float = 0.0
    intelligence_cost_per_closed_trade_usd: float = 0.0
    net_pnl_after_costs_usd: float = 0.0


@dataclass
class PortfolioManager:
    """Coordinates position lifecycle and portfolio-level metrics."""

    store: Store
    starting_equity_usd: float = 10_000.0

    def current_equity(self) -> float:
        """Starting equity + realized PnL from all closed positions.

        Note: this reflects realized PnL only (paper/live fills), not
        unrealized mark-to-market of open positions, keeping the metric
        deterministic and dependent only on completed trades.
        """
        closed = [p for p in self.store.list_positions(status="closed") if p.pnl_usd is not None]
        realized = sum(p.pnl_usd for p in closed if p.pnl_usd is not None)
        return self.starting_equity_usd + realized

    def peak_equity(self) -> float:
        """Highest equity value ever recorded on the equity curve (or the
        current equity if the curve is empty)."""
        curve = self.store.equity_curve()
        if not curve:
            return self.current_equity()
        return max(value for _, value in curve)

    def equity_at_start_of_day(self) -> float:
        """Equity value as of the most recent snapshot from a prior UTC day,
        falling back to starting equity if there is no earlier snapshot."""
        curve = self.store.equity_curve()
        today = datetime.now(UTC).date()
        prior = [value for ts, value in curve if ts.date() < today]
        if prior:
            return prior[-1]
        return self.starting_equity_usd

    def trades_today(self) -> int:
        """Count of positions opened on the current UTC calendar day."""
        today = datetime.now(UTC).date()
        return sum(1 for p in self.store.list_positions() if p.opened_at.date() == today)

    def open_position_count(self) -> int:
        return len(self.store.list_positions(status="open"))

    def last_entry_time_by_symbol(self) -> dict[str, datetime]:
        latest: dict[str, datetime] = {}
        for p in self.store.list_positions():
            if p.symbol not in latest or p.opened_at > latest[p.symbol]:
                latest[p.symbol] = p.opened_at
        return latest

    def build_portfolio_state(
        self, last_data_timestamp_by_symbol: dict[str, datetime] | None = None
    ) -> PortfolioState:
        """Snapshot current portfolio state for consumption by RiskEngine."""
        return PortfolioState(
            equity_usd=self.current_equity(),
            peak_equity_usd=max(self.peak_equity(), self.current_equity()),
            starting_equity_today_usd=self.equity_at_start_of_day(),
            open_position_count=self.open_position_count(),
            trades_today=self.trades_today(),
            last_entry_time_by_symbol=self.last_entry_time_by_symbol(),
            last_data_timestamp_by_symbol=last_data_timestamp_by_symbol or {},
        )

    def open_position(
        self,
        broker: Broker,
        symbol: str,
        side: OrderSide,
        quantity: float,
        entry_price: float,
        stop_loss_price: float,
        take_profit_price: float,
    ) -> int:
        """Submit the entry order via ``broker`` and record the position."""
        broker.create_order(symbol, side, quantity, entry_price)
        position_id = self.store.open_position(
            symbol=symbol,
            side=side.value,
            quantity=quantity,
            entry_price=entry_price,
            stop_loss_price=stop_loss_price,
            take_profit_price=take_profit_price,
        )
        logger.info(
            "position_opened",
            extra={
                "extra_fields": {
                    "symbol": symbol,
                    "side": side.value,
                    "quantity": quantity,
                    "entry_price": entry_price,
                    "position_id": position_id,
                }
            },
        )
        self.store.record_equity(self.current_equity())
        return position_id

    def close_position(self, broker: Broker, position: Position, exit_price: float) -> None:
        """Submit the exit order via ``broker`` and close out the position."""
        exit_side = OrderSide.SELL if position.side == "buy" else OrderSide.BUY
        broker.create_order(position.symbol, exit_side, position.quantity, exit_price)
        self.store.close_position(position.id, exit_price)
        logger.info(
            "position_closed",
            extra={
                "extra_fields": {
                    "symbol": position.symbol,
                    "position_id": position.id,
                    "exit_price": exit_price,
                }
            },
        )
        self.store.record_equity(self.current_equity())

    def check_exits(self, broker: Broker, last_price_by_symbol: dict[str, float]) -> list[int]:
        """Close any open position whose stop-loss or take-profit has been
        hit given the latest prices. Returns the list of closed position ids.
        """
        closed_ids: list[int] = []
        for position in self.store.list_positions(status="open"):
            price = last_price_by_symbol.get(position.symbol)
            if price is None:
                continue
            is_long = position.side == "buy"
            hit_stop = (
                price <= position.stop_loss_price if is_long else price >= position.stop_loss_price
            )
            hit_target = (
                price >= position.take_profit_price
                if is_long
                else price <= position.take_profit_price
            )
            if hit_stop or hit_target:
                self.close_position(broker, position, price)
                closed_ids.append(position.id)
        return closed_ids

    def performance_metrics(self) -> PerformanceMetrics:
        """Compute win rate, profit factor, expectancy (in R), total PnL,
        and a simple daily Sharpe ratio from the equity curve."""
        closed = [p for p in self.store.list_positions(status="closed") if p.pnl_usd is not None]
        total_trades = len(closed)
        if total_trades == 0:
            return PerformanceMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        wins = [p for p in closed if (p.pnl_usd or 0.0) > 0]
        losses = [p for p in closed if (p.pnl_usd or 0.0) < 0]
        win_rate = len(wins) / total_trades

        gross_profit = sum(p.pnl_usd for p in wins if p.pnl_usd is not None)
        gross_loss = abs(sum(p.pnl_usd for p in losses if p.pnl_usd is not None))
        profit_factor = (
            (gross_profit / gross_loss)
            if gross_loss > 0
            else float("inf") if gross_profit > 0 else 0.0
        )

        r_multiples = [p.r_multiple for p in closed if p.r_multiple is not None]
        avg_r_multiple = sum(r_multiples) / len(r_multiples) if r_multiples else 0.0
        avg_win_r = (
            sum(p.r_multiple for p in wins if p.r_multiple is not None) / len(wins) if wins else 0.0
        )
        avg_loss_r = (
            sum(p.r_multiple for p in losses if p.r_multiple is not None) / len(losses)
            if losses
            else 0.0
        )
        expectancy_r = win_rate * avg_win_r + (1 - win_rate) * avg_loss_r

        total_pnl_usd = sum(p.pnl_usd for p in closed if p.pnl_usd is not None)

        sharpe_daily = self._daily_sharpe()

        api_costs = self.store.list_api_costs()
        total_trading_fees = sum(
            row["cost_usd"] for row in api_costs if row.get("provider") == "exchange"
        )
        total_intelligence_cost = sum(
            row["cost_usd"]
            for row in api_costs
            if row.get("provider") in ("perplexity", "coinmarketcap")
        )
        signal_count = len(self.store.list_signals(limit=10_000_000))
        cost_per_signal = total_intelligence_cost / signal_count if signal_count else 0.0
        cost_per_closed_trade = total_intelligence_cost / total_trades if total_trades else 0.0
        net_pnl_after_costs = total_pnl_usd - total_trading_fees - total_intelligence_cost

        return PerformanceMetrics(
            total_trades=total_trades,
            win_rate=round(win_rate, 4),
            profit_factor=(
                round(profit_factor, 4) if math.isfinite(profit_factor) else profit_factor
            ),
            expectancy_r=round(expectancy_r, 4),
            total_pnl_usd=round(total_pnl_usd, 2),
            sharpe_daily=round(sharpe_daily, 4),
            avg_r_multiple=round(avg_r_multiple, 4),
            total_trading_fees_usd=round(total_trading_fees, 4),
            total_intelligence_cost_usd=round(total_intelligence_cost, 4),
            intelligence_cost_per_signal_usd=round(cost_per_signal, 6),
            intelligence_cost_per_closed_trade_usd=round(cost_per_closed_trade, 4),
            net_pnl_after_costs_usd=round(net_pnl_after_costs, 2),
        )

    def _daily_sharpe(self) -> float:
        """Sharpe ratio (annualization-free, per-day) from the equity curve's
        daily returns. Returns 0.0 if there is insufficient history."""
        curve = self.store.equity_curve()
        if len(curve) < 2:
            return 0.0
        daily_last: dict[str, float] = {}
        for ts, value in curve:
            daily_last[ts.date().isoformat()] = value
        values = list(daily_last.values())
        if len(values) < 2:
            return 0.0
        returns = [
            (values[i] - values[i - 1]) / values[i - 1]
            for i in range(1, len(values))
            if values[i - 1] != 0
        ]
        if len(returns) < 2:
            return 0.0
        mean_return = sum(returns) / len(returns)
        variance = sum((r - mean_return) ** 2 for r in returns) / (len(returns) - 1)
        std_dev = math.sqrt(variance)
        if std_dev == 0:
            return 0.0
        return mean_return / std_dev

    def stale_positions_needing_cooldown_cleanup(self, cooldown_minutes: int) -> list[Position]:
        """Positions opened more recently than ``cooldown_minutes`` ago."""
        cutoff = datetime.now(UTC) - timedelta(minutes=cooldown_minutes)
        return [p for p in self.store.list_positions() if p.opened_at > cutoff]
