"""Daily and weekly markdown report generation.

Reports cover portfolio performance, top signals, and a Costs section
(spend, budget remaining, cost per trade, net-of-all-costs PnL) so spend is
never buried in a separate document.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from desk.costs.meter import CostMeter
from desk.portfolio.manager import PortfolioManager


@dataclass
class ReportGenerator:
    """Builds markdown daily/weekly reports from portfolio + cost state."""

    manager: PortfolioManager
    cost_meter: CostMeter

    def daily_report(self, as_of: datetime | None = None) -> str:
        """Markdown daily digest: equity, PnL, open positions, top signals,
        and a Costs section."""
        as_of = as_of or datetime.now(UTC)
        metrics = self.manager.performance_metrics()
        equity = self.manager.current_equity()
        start_of_day_equity = self.manager.equity_at_start_of_day()
        daily_pnl = equity - start_of_day_equity
        open_positions = self.manager.open_position_count()
        trades_today = self.manager.trades_today()
        top_signals = self.manager.store.list_signals(limit=5)
        budget = self.cost_meter.budget_status(as_of)

        lines = [
            f"# Daily Report — {as_of.date().isoformat()}",
            "",
            "## Portfolio",
            f"- Equity: ${equity:,.2f}",
            f"- Daily PnL: ${daily_pnl:,.2f}",
            f"- Open positions: {open_positions}",
            f"- Trades today: {trades_today}",
            "",
            "## Top signals",
        ]
        if top_signals:
            for s in top_signals:
                lines.append(f"- **{s['symbol']}** — {s['action']} (score {s['final_score']:.1f})")
        else:
            lines.append("- No signals recorded yet.")

        lines += [
            "",
            "## Costs",
            f"- Spend today: ${budget.day_spend_usd:,.2f} / ${budget.daily_budget_usd:,.2f} "
            f"({budget.daily_pct_used:.0%})",
            f"- Spend this month: ${budget.month_spend_usd:,.2f} / "
            f"${budget.monthly_budget_usd:,.2f} "
            f"({budget.monthly_pct_used:.0%})",
            f"- CoinMarketCap credits used this month: {budget.cmc_credits_used_month:.0f} / "
            f"{budget.cmc_credit_budget:.0f} ({budget.cmc_pct_used:.0%})",
            f"- Intelligence cost per signal: ${metrics.intelligence_cost_per_signal_usd:,.6f}",
            f"- Intelligence cost per closed trade: "
            f"${metrics.intelligence_cost_per_closed_trade_usd:,.4f}",
            f"- Total trading fees paid: ${metrics.total_trading_fees_usd:,.2f}",
            f"- Net PnL after ALL costs (fees + API spend): "
            f"${metrics.net_pnl_after_costs_usd:,.2f}",
        ]
        return "\n".join(lines) + "\n"

    def weekly_report(self, as_of: datetime | None = None) -> str:
        """Markdown weekly performance report with a Costs section."""
        as_of = as_of or datetime.now(UTC)
        week_start = as_of - timedelta(days=7)
        metrics = self.manager.performance_metrics()
        budget = self.cost_meter.budget_status(as_of)
        projected = self.cost_meter.run_rate_projection(as_of)

        lines = [
            f"# Weekly Report — {week_start.date().isoformat()} to {as_of.date().isoformat()}",
            "",
            "## Performance",
            f"- Total closed trades: {metrics.total_trades}",
            f"- Win rate: {metrics.win_rate:.1%}",
            f"- Profit factor: {metrics.profit_factor}",
            f"- Expectancy: {metrics.expectancy_r:.2f}R",
            f"- Total PnL: ${metrics.total_pnl_usd:,.2f}",
            f"- Sharpe (daily): {metrics.sharpe_daily:.2f}",
            "",
            "## Costs",
            f"- Spend this month: ${budget.month_spend_usd:,.2f} / "
            f"${budget.monthly_budget_usd:,.2f} "
            f"({budget.monthly_pct_used:.0%})",
            f"- Projected month-end spend (run-rate): ${projected:,.2f}",
            f"- Total trading fees paid: ${metrics.total_trading_fees_usd:,.2f}",
            f"- Total intelligence (Sonar/CMC) cost: ${metrics.total_intelligence_cost_usd:,.2f}",
            f"- Intelligence cost per closed trade: "
            f"${metrics.intelligence_cost_per_closed_trade_usd:,.4f}",
            f"- **Net PnL after ALL costs: ${metrics.net_pnl_after_costs_usd:,.2f}**",
        ]
        return "\n".join(lines) + "\n"
