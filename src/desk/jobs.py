"""Named pipeline jobs, wired to the scheduler and invoked from the CLI.

Each job is defensive: individual symbol/API failures are logged and
skipped rather than aborting the whole run.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from desk.config import AppConfig, Settings
from desk.costs.meter import CostMeter
from desk.data.coinmarketcap import CoinMarketCapClient
from desk.data.exchanges import build_gateways
from desk.data.universe import UniverseEntry, build_universe
from desk.execution.base import OrderSide
from desk.execution.router import get_broker
from desk.logging_setup import get_logger
from desk.portfolio.manager import PortfolioManager
from desk.portfolio.store import Store
from desk.reporting.notifier import build_default_fanout
from desk.reporting.report import ReportGenerator
from desk.reporting.slack_blocks import (
    high_conviction_signal_blocks,
    kill_switch_state_change_blocks,
    position_closed_blocks,
    position_opened_blocks,
    risk_gate_rejection_blocks,
)
from desk.risk import kill_switch
from desk.risk.engine import RiskEngine
from desk.signals.aggregate import Action, aggregate_scores
from desk.signals.indicators import atr as atr_fn
from desk.signals.qualitative import SonarClient
from desk.signals.technical import compute_technical_signal

logger = get_logger("jobs")


@dataclass
class JobContext:
    """Bundles the shared services every job needs."""

    settings: Settings
    config: AppConfig
    store: Store
    cost_meter: CostMeter

    @property
    def notifier(self):  # type: ignore[no-untyped-def]
        return build_default_fanout(self.settings)


def scan_market(ctx: JobContext) -> list[UniverseEntry]:
    """Rebuild today's universe from CoinMarketCap + tradable venues."""
    cmc = CoinMarketCapClient(
        api_key=ctx.settings.coinmarketcap_api_key,
        cache_dir=Path(ctx.settings.desk_cache_dir) / "cmc",
        cost_meter=ctx.cost_meter,
    )
    gateways = build_gateways(ctx.settings, ctx.config.venues.enabled)
    universe = build_universe(ctx.config, ctx.settings, cmc, gateways)
    logger.info("scan_market_complete", extra={"extra_fields": {"universe_size": len(universe)}})
    return universe


def run_signals(ctx: JobContext, symbols: list[str] | None = None) -> list[dict]:
    """Compute technical + qualitative signals for the given symbols (or
    today's universe if not provided), record them, and notify on ACT."""
    gateways = build_gateways(ctx.settings, ctx.config.venues.enabled)
    if symbols is None:
        universe = scan_market(ctx)
        symbols = [entry.symbol for entry in universe]

    sonar = SonarClient(
        api_key=ctx.settings.perplexity_api_key,
        model=ctx.settings.perplexity_model,
        timeout_seconds=ctx.config.qualitative.timeout_seconds,
        max_retries=ctx.config.qualitative.max_retries,
        neutral_score=ctx.config.qualitative.neutral_score,
        cost_per_request_usd=ctx.config.qualitative.cost_per_request_usd,
        cache_dir=Path(ctx.settings.desk_cache_dir) / "sonar",
        cache_ttl_seconds=ctx.config.qualitative.cache_ttl_seconds,
        cost_meter=ctx.cost_meter,
    )

    results = []
    quote = ctx.config.universe.quote_currency
    for symbol in symbols:
        market_symbol = f"{symbol}/{quote}"
        ohlcv = None
        for gateway in gateways.values():
            frame = gateway.fetch_ohlcv(
                market_symbol,
                timeframe=ctx.config.venues.ohlcv_timeframe,
                limit=ctx.config.venues.ohlcv_limit,
            )
            if not frame.empty:
                ohlcv = frame
                break

        technical = compute_technical_signal(
            symbol,
            ohlcv if ohlcv is not None else pd.DataFrame(),
            ctx.config.indicators,
            ctx.config.technical_weights,
        )
        qualitative = sonar.get_signal(symbol)
        decision = aggregate_scores(technical, qualitative, ctx.config.aggregate)

        ctx.store.record_signal(
            symbol=decision.symbol,
            technical_score=decision.technical_score,
            qualitative_score=decision.qualitative_score,
            final_score=decision.final_score,
            action=decision.action.value,
            direction=decision.direction.value,
            reasons=decision.reasons,
        )

        if decision.action == Action.ACT:
            ctx.notifier.send(
                f"High-conviction signal: {symbol} {decision.direction.value} "
                f"({decision.final_score:.1f}/10)",
                high_conviction_signal_blocks(
                    symbol, decision.direction.value, decision.final_score, decision.reasons
                ),
            )

        results.append(
            {
                "symbol": decision.symbol,
                "technical_score": decision.technical_score,
                "qualitative_score": decision.qualitative_score,
                "final_score": decision.final_score,
                "action": decision.action.value,
                "direction": decision.direction.value,
                "reasons": decision.reasons,
            }
        )

    ctx.cost_meter.maybe_alert_soft_threshold()
    return results


def manage_positions(ctx: JobContext) -> list[int]:
    """Monitor open positions for SL/TP triggers and close as needed."""
    manager = PortfolioManager(
        store=ctx.store, starting_equity_usd=ctx.config.execution.paper.starting_equity_usd
    )
    broker = get_broker(ctx.settings, ctx.config, ctx.store, cost_meter=ctx.cost_meter)
    gateways = build_gateways(ctx.settings, ctx.config.venues.enabled)
    quote = ctx.config.universe.quote_currency

    last_prices: dict[str, float] = {}
    open_positions = ctx.store.list_positions(status="open")
    for position in open_positions:
        market_symbol = f"{position.symbol}/{quote}"
        for gateway in gateways.values():
            ticker = gateway.fetch_ticker(market_symbol)
            if ticker and ticker.get("last"):
                last_prices[position.symbol] = float(ticker["last"])
                break

    closed_ids = manager.check_exits(broker, last_prices)
    for position in open_positions:
        if position.id in closed_ids:
            updated = next(
                (p for p in ctx.store.list_positions(status="closed") if p.id == position.id), None
            )
            if updated is not None:
                ctx.notifier.send(
                    f"Position closed: {updated.symbol}",
                    position_closed_blocks(
                        updated.symbol,
                        updated.exit_price or 0.0,
                        updated.pnl_usd or 0.0,
                        updated.r_multiple or 0.0,
                    ),
                )
    return closed_ids


def execute_signal(ctx: JobContext, decision: dict) -> int | None:
    """Attempt to open a position for an ACT decision, subject to the risk
    gate. Returns the new position id, or None if blocked/skipped."""
    if decision.get("action") != Action.ACT.value:
        return None

    manager = PortfolioManager(
        store=ctx.store, starting_equity_usd=ctx.config.execution.paper.starting_equity_usd
    )
    risk_engine = RiskEngine(config=ctx.config.risk, trade_mode=ctx.settings.normalized_trade_mode)
    state = manager.build_portfolio_state(
        last_data_timestamp_by_symbol={decision["symbol"]: datetime.now(UTC)}
    )
    gate = risk_engine.check_entry(decision["symbol"], state)
    if not gate.allowed:
        ctx.notifier.send(
            f"Risk gate blocked entry: {decision['symbol']}",
            risk_gate_rejection_blocks(decision["symbol"], gate.reasons),
        )
        logger.info(
            "entry_blocked",
            extra={"extra_fields": {"symbol": decision["symbol"], "reasons": gate.reasons}},
        )
        return None

    gateways = build_gateways(ctx.settings, ctx.config.venues.enabled)
    quote = ctx.config.universe.quote_currency
    market_symbol = f"{decision['symbol']}/{quote}"
    price = None
    atr_value = 0.0
    for gateway in gateways.values():
        ticker = gateway.fetch_ticker(market_symbol)
        if ticker and ticker.get("last"):
            price = float(ticker["last"])
            frame = gateway.fetch_ohlcv(
                market_symbol, timeframe=ctx.config.venues.ohlcv_timeframe, limit=50
            )
            if not frame.empty:
                atr_series = atr_fn(
                    frame["high"], frame["low"], frame["close"], ctx.config.indicators.atr_period
                )
                if not atr_series.empty and atr_series.iloc[-1] == atr_series.iloc[-1]:
                    atr_value = float(atr_series.iloc[-1])
            break
    if price is None:
        logger.warning(
            "execute_signal_no_price", extra={"extra_fields": {"symbol": decision["symbol"]}}
        )
        return None

    sizing = risk_engine.position_size(
        equity_usd=manager.current_equity(), entry_price=price, atr_value=atr_value
    )
    if sizing.quantity <= 0:
        logger.info(
            "execute_signal_zero_size", extra={"extra_fields": {"symbol": decision["symbol"]}}
        )
        return None

    broker = get_broker(ctx.settings, ctx.config, ctx.store, gateways, cost_meter=ctx.cost_meter)
    side = OrderSide.BUY if decision["direction"] == "BUY" else OrderSide.SELL
    position_id = manager.open_position(
        broker,
        decision["symbol"],
        side,
        sizing.quantity,
        price,
        sizing.stop_loss_price,
        sizing.take_profit_price,
    )
    ctx.notifier.send(
        f"Position opened: {decision['symbol']}",
        position_opened_blocks(
            decision["symbol"],
            side.value,
            sizing.quantity,
            price,
            sizing.stop_loss_price,
            sizing.take_profit_price,
        ),
    )
    return position_id


def daily_report(ctx: JobContext) -> str:
    """Generate and send the daily performance digest."""
    manager = PortfolioManager(
        store=ctx.store, starting_equity_usd=ctx.config.execution.paper.starting_equity_usd
    )
    generator = ReportGenerator(manager=manager, cost_meter=ctx.cost_meter)
    report_text = generator.daily_report()
    ctx.notifier.send(report_text)
    return report_text


def weekly_research(ctx: JobContext) -> str:
    """Generate and send the weekly performance report."""
    manager = PortfolioManager(
        store=ctx.store, starting_equity_usd=ctx.config.execution.paper.starting_equity_usd
    )
    generator = ReportGenerator(manager=manager, cost_meter=ctx.cost_meter)
    report_text = generator.weekly_report()
    ctx.notifier.send(report_text)
    return report_text


def heartbeat(ctx: JobContext) -> dict:
    """Emit a liveness heartbeat with kill-switch state."""
    active = kill_switch.is_active(control_dir="control")
    payload = {"timestamp": datetime.now(UTC).isoformat(), "kill_switch_active": active}
    logger.info("heartbeat", extra={"extra_fields": payload})
    return payload


def notify_kill_switch_change(ctx: JobContext, active: bool) -> None:
    """Send a kill-switch state-change notification (read-only detection;
    never toggles the file itself)."""
    ctx.notifier.send(
        f"Kill switch {'ACTIVATED' if active else 'CLEARED'}",
        kill_switch_state_change_blocks(active, str(kill_switch.kill_switch_path("control"))),
    )
