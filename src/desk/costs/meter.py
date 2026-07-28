"""CostMeter: records every billable (or cache-avoided) event to SQLite and
enforces soft/hard budget guardrails.

Design goals:
  * Every Sonar call, CMC call, and order placement goes through the meter.
  * Cache hits are recorded at $0 so savings are visible, not silently lost.
  * A metering/accounting failure must NEVER break trading — all public
    methods swallow their own internal errors and log loudly instead.
  * Hard-threshold breach degrades data providers (handled by callers via
    `should_degrade_sonar()` / `should_degrade_cmc()`); it never halts
    trading itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from desk.costs.pricing import PricingTable
from desk.logging_setup import get_logger
from desk.portfolio.store import Store
from desk.reporting.notifier import FanoutNotifier

logger = get_logger("costs.meter")


@dataclass(frozen=True)
class BudgetStatus:
    """Current spend vs. budget, for both the monthly USD budget and the
    CoinMarketCap monthly credit budget."""

    month_spend_usd: float
    monthly_budget_usd: float
    day_spend_usd: float
    daily_budget_usd: float
    cmc_credits_used_month: float
    cmc_credit_budget: float
    soft_threshold_pct: float
    hard_threshold_pct: float

    @property
    def monthly_pct_used(self) -> float:
        return (
            (self.month_spend_usd / self.monthly_budget_usd) if self.monthly_budget_usd > 0 else 0.0
        )

    @property
    def daily_pct_used(self) -> float:
        return (self.day_spend_usd / self.daily_budget_usd) if self.daily_budget_usd > 0 else 0.0

    @property
    def cmc_pct_used(self) -> float:
        return (
            (self.cmc_credits_used_month / self.cmc_credit_budget)
            if self.cmc_credit_budget > 0
            else 0.0
        )

    @property
    def is_soft_breached(self) -> bool:
        return (
            self.monthly_pct_used >= self.soft_threshold_pct
            or self.daily_pct_used >= self.soft_threshold_pct
            or self.cmc_pct_used >= self.soft_threshold_pct
        )

    @property
    def is_hard_breached(self) -> bool:
        return (
            self.monthly_pct_used >= self.hard_threshold_pct
            or self.daily_pct_used >= self.hard_threshold_pct
            or self.cmc_pct_used >= self.hard_threshold_pct
        )


@dataclass
class CostMeter:
    """Metering facade wrapping the SQLite ledger + pricing table."""

    store: Store
    pricing: PricingTable
    notifier: FanoutNotifier | None = None
    run_id: int | None = None
    _last_soft_alert_date: date | None = field(default=None, init=False, repr=False)

    def record(
        self,
        provider: str,
        service: str,
        operation: str,
        cost_usd: float,
        symbol: str | None = None,
        units: dict[str, Any] | None = None,
        unit_cost_usd: float = 0.0,
        cache_hit: bool = False,
    ) -> None:
        """Record a billable event. Never raises — logs and swallows any
        accounting failure so trading is never impacted."""
        try:
            self.store.record_api_cost(
                provider=provider,
                cost_usd=0.0 if cache_hit else cost_usd,
                symbol=symbol,
                service=service,
                operation=operation,
                units=units,
                unit_cost_usd=unit_cost_usd,
                run_id=self.run_id,
                cache_hit=cache_hit,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "cost_meter_record_failed",
                extra={
                    "extra_fields": {"provider": provider, "service": service, "error": str(exc)}
                },
            )

    def record_sonar_call(
        self,
        service: str,
        symbol: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_hit: bool = False,
    ) -> float:
        """Estimate and record a Sonar API call. Returns the estimated cost
        (0.0 if it was a cache hit)."""
        try:
            estimated = self.pricing.estimate(service, input_tokens, output_tokens, requests=1)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "cost_estimate_failed",
                extra={"extra_fields": {"service": service, "error": str(exc)}},
            )
            estimated = 0.0
        self.record(
            provider="perplexity",
            service=service,
            operation="chat_completions",
            cost_usd=estimated,
            symbol=symbol,
            units={"input_tokens": input_tokens, "output_tokens": output_tokens},
            unit_cost_usd=estimated,
            cache_hit=cache_hit,
        )
        return 0.0 if cache_hit else estimated

    def record_cmc_call(
        self, operation: str, credits: float = 1.0, cache_hit: bool = False
    ) -> None:
        """Record a CoinMarketCap call in credit units (cost_usd stays 0 —
        CMC is credit-based, not USD-metered, but we still track it)."""
        self.record(
            provider="coinmarketcap",
            service="coinmarketcap",
            operation=operation,
            cost_usd=0.0,
            units={"credits": 0.0 if cache_hit else credits},
            unit_cost_usd=0.0,
            cache_hit=cache_hit,
        )

    def record_trading_fee(self, symbol: str, fee_usd: float, venue: str) -> None:
        """Record an exchange trading fee paid on a fill."""
        self.record(
            provider="exchange",
            service=venue,
            operation="trade_fee",
            cost_usd=fee_usd,
            symbol=symbol,
            units={"fee_usd": fee_usd},
            unit_cost_usd=fee_usd,
            cache_hit=False,
        )

    # --- budget status -----------------------------------------------------
    def budget_status(self, now: datetime | None = None) -> BudgetStatus:
        """Compute current spend vs. configured budgets. Never raises;
        returns zeros on internal failure so callers can proceed safely."""
        now = now or datetime.now(UTC)
        month_start = datetime(now.year, now.month, 1, tzinfo=UTC)
        day_start = datetime(now.year, now.month, now.day, tzinfo=UTC)
        try:
            month_rows = self.store.list_api_costs(since=month_start)
            day_rows = self.store.list_api_costs(since=day_start)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "budget_status_query_failed", extra={"extra_fields": {"error": str(exc)}}
            )
            month_rows, day_rows = [], []

        month_spend = sum(row["cost_usd"] for row in month_rows)
        day_spend = sum(row["cost_usd"] for row in day_rows)
        cmc_credits = sum(
            row["units"].get("credits", 0.0)
            for row in month_rows
            if row.get("provider") == "coinmarketcap"
        )

        budgets = self.pricing.budgets
        return BudgetStatus(
            month_spend_usd=round(month_spend, 6),
            monthly_budget_usd=budgets.monthly_usd_budget,
            day_spend_usd=round(day_spend, 6),
            daily_budget_usd=budgets.daily_usd_budget,
            cmc_credits_used_month=cmc_credits,
            cmc_credit_budget=float(budgets.cmc_monthly_credit_budget),
            soft_threshold_pct=budgets.soft_threshold_pct,
            hard_threshold_pct=budgets.hard_threshold_pct,
        )

    def should_degrade_sonar(self) -> bool:
        """True if the hard budget threshold has been breached and the
        qualitative overlay should fall back to a neutral score."""
        try:
            return self.budget_status().is_hard_breached
        except Exception:  # noqa: BLE001
            return False

    def should_degrade_cmc(self) -> bool:
        """True if the hard budget threshold has been breached and CMC calls
        should be served from cache only."""
        try:
            return self.budget_status().is_hard_breached
        except Exception:  # noqa: BLE001
            return False

    def maybe_alert_soft_threshold(self, now: datetime | None = None) -> bool:
        """Send a one-per-UTC-day soft-threshold alert via the configured
        notifiers, if the soft threshold has been breached. Returns True if
        an alert was sent."""
        now = now or datetime.now(UTC)
        today = now.date()
        if self._last_soft_alert_date == today:
            return False
        try:
            status = self.budget_status(now)
        except Exception:  # noqa: BLE001
            return False
        if not status.is_soft_breached:
            return False
        message = (
            "Cost budget soft threshold reached: "
            f"monthly {status.monthly_pct_used:.0%} (${status.month_spend_usd:.2f}/"
            f"${status.monthly_budget_usd:.2f}), daily {status.daily_pct_used:.0%} "
            f"(${status.day_spend_usd:.2f}/${status.daily_budget_usd:.2f}), "
            f"CMC credits {status.cmc_pct_used:.0%}."
        )
        logger.warning("cost_budget_soft_threshold", extra={"extra_fields": {"message": message}})
        if self.notifier is not None:
            try:
                self.notifier.send(message)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "cost_alert_send_failed", extra={"extra_fields": {"error": str(exc)}}
                )
        self._last_soft_alert_date = today
        return True

    def run_rate_projection(self, now: datetime | None = None) -> float:
        """Project month-end USD spend from the current run-rate
        (month-to-date spend / days elapsed * days in month)."""
        now = now or datetime.now(UTC)
        status = self.budget_status(now)
        days_elapsed = now.day
        if days_elapsed <= 0:
            return status.month_spend_usd
        next_month = (now.replace(day=28) + timedelta(days=4)).replace(day=1)
        days_in_month = (next_month - now.replace(day=1)).days
        daily_rate = status.month_spend_usd / days_elapsed
        return round(daily_rate * days_in_month, 2)
