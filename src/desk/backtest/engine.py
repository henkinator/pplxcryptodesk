"""Event-loop backtester over historical OHLCV data.

Reuses `signals.indicators` + `signals.technical` + `risk.engine` sizing.
Deliberately makes NO Sonar calls (qualitative score is fixed at neutral),
so backtests are fast, free, offline, and reproducible. Outputs an equity
curve, summary metrics, a trade list, and a buy & hold comparison.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from desk.config import IndicatorsConfig, RiskConfig, TechnicalWeightsConfig
from desk.risk.engine import RiskEngine
from desk.signals.technical import Direction, compute_technical_signal


@dataclass(frozen=True)
class BacktestTrade:
    """A single simulated round-trip trade."""

    symbol: str
    side: str
    entry_index: int
    exit_index: int
    entry_price: float
    exit_price: float
    quantity: float
    pnl_usd: float
    r_multiple: float
    exit_reason: str


@dataclass(frozen=True)
class BacktestResult:
    """Full backtest output."""

    symbol: str
    equity_curve: list[float]
    trades: list[BacktestTrade]
    final_equity: float
    total_return_pct: float
    buy_hold_return_pct: float
    win_rate: float
    profit_factor: float
    max_drawdown_pct: float
    total_trades: int


@dataclass
class BacktestEngine:
    """Simple long/flat/short-signal-aware backtester driven by the same
    technical rules and risk sizing used in live/paper trading."""

    indicators_cfg: IndicatorsConfig
    weights_cfg: TechnicalWeightsConfig
    risk_cfg: RiskConfig
    starting_equity_usd: float = 10_000.0
    slippage_bps: float = 5.0
    taker_fee_bps: float = 7.0
    warmup_bars: int = field(init=False, default=0)

    def __post_init__(self) -> None:
        self.warmup_bars = (
            max(
                self.indicators_cfg.rsi_period,
                self.indicators_cfg.macd_slow + self.indicators_cfg.macd_signal,
                self.indicators_cfg.bollinger_period,
                self.indicators_cfg.ema_slow,
                self.indicators_cfg.atr_period,
                self.indicators_cfg.volume_zscore_period,
            )
            + 2
        )

    def run(self, symbol: str, ohlcv: pd.DataFrame) -> BacktestResult:
        """Run the backtest over ``ohlcv`` (columns: timestamp, open, high,
        low, close, volume, indexed/ordered oldest-to-newest)."""
        if ohlcv is None or ohlcv.empty or len(ohlcv) <= self.warmup_bars + 1:
            return BacktestResult(
                symbol=symbol,
                equity_curve=[self.starting_equity_usd],
                trades=[],
                final_equity=self.starting_equity_usd,
                total_return_pct=0.0,
                buy_hold_return_pct=0.0,
                win_rate=0.0,
                profit_factor=0.0,
                max_drawdown_pct=0.0,
                total_trades=0,
            )

        risk_engine = RiskEngine(config=self.risk_cfg, trade_mode="paper")

        equity = self.starting_equity_usd
        equity_curve: list[float] = [equity]
        trades: list[BacktestTrade] = []

        open_side: str | None = None
        entry_price = 0.0
        entry_index = 0
        stop_loss = 0.0
        take_profit = 0.0
        quantity = 0.0

        closes = ohlcv["close"].reset_index(drop=True)
        first_close = float(closes.iloc[self.warmup_bars])

        for i in range(self.warmup_bars, len(ohlcv)):
            window = ohlcv.iloc[: i + 1]
            signal = compute_technical_signal(symbol, window, self.indicators_cfg, self.weights_cfg)
            price = float(closes.iloc[i])
            atr_value = signal.indicators.get("atr", float("nan"))
            if atr_value != atr_value:  # NaN check without importing math
                atr_value = price * 0.02

            if open_side is not None:
                hit_stop = price <= stop_loss if open_side == "buy" else price >= stop_loss
                hit_target = price >= take_profit if open_side == "buy" else price <= take_profit
                reversed_signal = (open_side == "buy" and signal.direction == Direction.SELL) or (
                    open_side == "sell" and signal.direction == Direction.BUY
                )
                if hit_stop or hit_target or reversed_signal:
                    direction_mult = 1 if open_side == "buy" else -1
                    exit_price = price * (1 - self.slippage_bps / 10_000 * direction_mult)
                    fee = abs(quantity * exit_price) * (self.taker_fee_bps / 10_000)
                    pnl = (exit_price - entry_price) * quantity * direction_mult - fee
                    risk_per_unit = abs(entry_price - stop_loss) or 1e-9
                    r_multiple = ((exit_price - entry_price) * direction_mult) / risk_per_unit
                    equity += pnl
                    reason = (
                        "stop_loss"
                        if hit_stop
                        else "take_profit" if hit_target else "signal_reversal"
                    )
                    trades.append(
                        BacktestTrade(
                            symbol=symbol,
                            side=open_side,
                            entry_index=entry_index,
                            exit_index=i,
                            entry_price=entry_price,
                            exit_price=exit_price,
                            quantity=quantity,
                            pnl_usd=pnl,
                            r_multiple=r_multiple,
                            exit_reason=reason,
                        )
                    )
                    open_side = None

            if open_side is None and signal.direction in (Direction.BUY, Direction.SELL):
                sizing = risk_engine.position_size(
                    equity_usd=equity, entry_price=price, atr_value=atr_value
                )
                if sizing.quantity > 0:
                    open_side = "buy" if signal.direction == Direction.BUY else "sell"
                    entry_price = price
                    entry_index = i
                    quantity = sizing.quantity if open_side == "buy" else -sizing.quantity
                    stop_loss = sizing.stop_loss_price
                    take_profit = sizing.take_profit_price
                    if open_side == "sell":
                        # Mirror stop/target around entry for short exposure.
                        stop_distance = entry_price - sizing.stop_loss_price
                        stop_loss = entry_price + stop_distance
                        take_profit = (
                            entry_price - stop_distance * self.risk_cfg.take_profit_r_multiple
                        )

            equity_curve.append(equity)

        final_equity = equity
        total_return_pct = (final_equity - self.starting_equity_usd) / self.starting_equity_usd
        last_close = float(closes.iloc[-1])
        buy_hold_return_pct = (last_close - first_close) / first_close if first_close else 0.0

        wins = [t for t in trades if t.pnl_usd > 0]
        losses = [t for t in trades if t.pnl_usd < 0]
        win_rate = len(wins) / len(trades) if trades else 0.0
        gross_profit = sum(t.pnl_usd for t in wins)
        gross_loss = abs(sum(t.pnl_usd for t in losses))
        profit_factor = (
            (gross_profit / gross_loss)
            if gross_loss > 0
            else (float("inf") if gross_profit > 0 else 0.0)
        )

        peak = equity_curve[0]
        max_dd = 0.0
        for value in equity_curve:
            peak = max(peak, value)
            if peak > 0:
                max_dd = max(max_dd, (peak - value) / peak)

        return BacktestResult(
            symbol=symbol,
            equity_curve=equity_curve,
            trades=trades,
            final_equity=round(final_equity, 2),
            total_return_pct=round(total_return_pct, 4),
            buy_hold_return_pct=round(buy_hold_return_pct, 4),
            win_rate=round(win_rate, 4),
            profit_factor=(
                round(profit_factor, 4) if profit_factor != float("inf") else profit_factor
            ),
            max_drawdown_pct=round(max_dd, 4),
            total_trades=len(trades),
        )
