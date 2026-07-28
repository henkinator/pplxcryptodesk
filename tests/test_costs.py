"""Cost estimation, budgets, and the SQLite cost ledger."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from desk.config import DataConfig
from desk.costs.meter import CostMeter
from desk.costs.pricing import BudgetConfig, load_pricing_table


@pytest.fixture
def pricing():
    return load_pricing_table("config")


@pytest.fixture
def meter(store, pricing) -> CostMeter:
    return CostMeter(store=store, pricing=pricing)


# --- pricing math --------------------------------------------------------


def test_sonar_token_cost_is_one_dollar_per_million(pricing) -> None:
    """Sonar is $1/1M in and $1/1M out, so 1M+1M = $2.00."""
    cost = pricing.estimate("perplexity_sonar", input_tokens=1_000_000, output_tokens=1_000_000)
    assert cost == pytest.approx(2.0, rel=1e-3)


def test_sonar_pro_output_is_fifteen_per_million(pricing) -> None:
    cost = pricing.estimate("perplexity_sonar_pro", input_tokens=0, output_tokens=1_000_000)
    assert cost == pytest.approx(15.0, rel=1e-3)


def test_finance_search_is_half_a_cent_per_invocation(pricing) -> None:
    assert pricing.estimate("agent_api_finance_search", requests=1) == pytest.approx(0.005)


def test_finance_search_scales_with_requests(pricing) -> None:
    assert pricing.estimate("agent_api_finance_search", requests=200) == pytest.approx(1.0)


def test_web_search_matches_finance_search_price(pricing) -> None:
    assert pricing.estimate("agent_api_web_search", requests=10) == pytest.approx(0.05)


def test_code_sandbox_is_three_cents_per_session(pricing) -> None:
    assert pricing.estimate("agent_api_code_sandbox", requests=1) == pytest.approx(0.03)


def test_unknown_service_costs_zero(pricing) -> None:
    assert pricing.estimate("not_a_real_service", requests=5) == 0.0


def test_pricing_rows_carry_an_as_of_date(pricing) -> None:
    assert pricing.row("perplexity_sonar").as_of


def test_pricing_falls_back_to_defaults_when_file_missing(tmp_path) -> None:
    table = load_pricing_table(tmp_path)
    assert table.estimate("agent_api_finance_search", requests=1) == pytest.approx(0.005)


def test_notion_reference_baseline_is_available(pricing) -> None:
    assert pricing.reference_baseline.notion_plan_monthly_usd_low == 215.0
    assert pricing.reference_baseline.notion_plan_monthly_usd_high == 255.0


# --- ledger --------------------------------------------------------------


def test_recorded_cost_appears_in_total(meter, store) -> None:
    meter.record("perplexity", "perplexity_sonar", "analyze", 0.25, symbol="BTC/USD")
    assert store.total_api_cost() == pytest.approx(0.25)


def test_cache_hit_is_recorded_at_zero_cost(meter, store) -> None:
    meter.record("perplexity", "perplexity_sonar", "analyze", 0.25, cache_hit=True)
    assert store.total_api_cost() == pytest.approx(0.0)


def test_totals_can_be_filtered_by_provider(meter, store) -> None:
    meter.record("perplexity", "perplexity_sonar", "analyze", 0.10)
    meter.record("coinmarketcap", "coinmarketcap", "listings", 0.00)
    assert store.total_api_cost(provider="perplexity") == pytest.approx(0.10)


def test_trading_fees_are_metered(meter, store) -> None:
    meter.record_trading_fee("BTC/USD", 1.40, "paper")
    assert store.total_api_cost(provider="exchange") == pytest.approx(1.40)


def test_meter_never_raises_on_store_failure(pricing, store) -> None:
    """Accounting must never break trading."""
    store.close()
    CostMeter(store=store, pricing=pricing).record("perplexity", "s", "op", 1.0)


# --- budgets -------------------------------------------------------------


def _meter_with_budget(store, pricing, monthly: float, daily: float) -> CostMeter:
    budgets = BudgetConfig(
        monthly_usd_budget=monthly,
        daily_usd_budget=daily,
        cmc_monthly_credit_budget=10_000,
        soft_threshold_pct=0.80,
        hard_threshold_pct=1.00,
    )
    return CostMeter(store=store, pricing=replace(pricing, budgets=budgets))


def test_budget_untouched_is_not_breached(store, pricing) -> None:
    status = _meter_with_budget(store, pricing, 100.0, 10.0).budget_status()
    assert status.is_soft_breached is False
    assert status.is_hard_breached is False


def test_soft_threshold_breach_detected(store, pricing) -> None:
    meter = _meter_with_budget(store, pricing, 100.0, 1_000.0)
    meter.record("perplexity", "perplexity_sonar", "analyze", 85.0)
    status = meter.budget_status()
    assert status.is_soft_breached is True
    assert status.is_hard_breached is False


def test_hard_threshold_breach_detected(store, pricing) -> None:
    meter = _meter_with_budget(store, pricing, 100.0, 1_000.0)
    meter.record("perplexity", "perplexity_sonar", "analyze", 120.0)
    assert meter.budget_status().is_hard_breached is True


def test_hard_breach_degrades_sonar(store, pricing) -> None:
    meter = _meter_with_budget(store, pricing, 100.0, 1_000.0)
    meter.record("perplexity", "perplexity_sonar", "analyze", 120.0)
    assert meter.should_degrade_sonar() is True


def test_hard_breach_does_not_stop_trading(store, pricing) -> None:
    """Budget exhaustion degrades intelligence, it must never halt execution."""
    meter = _meter_with_budget(store, pricing, 1.0, 1.0)
    meter.record("perplexity", "perplexity_sonar", "analyze", 50.0)
    from desk.config import AppConfig, Settings
    from desk.execution.paper import PaperBroker
    from desk.execution.router import get_broker

    broker = get_broker(Settings(TRADE_MODE="paper"), AppConfig(), store, cost_meter=meter)
    assert isinstance(broker, PaperBroker)


def test_monthly_pct_used_math(store, pricing) -> None:
    meter = _meter_with_budget(store, pricing, 200.0, 1_000.0)
    meter.record("perplexity", "perplexity_sonar", "analyze", 50.0)
    assert meter.budget_status().monthly_pct_used == pytest.approx(0.25, rel=1e-3)


def test_run_rate_projection_scales_to_full_month(store, pricing) -> None:
    meter = _meter_with_budget(store, pricing, 200.0, 1_000.0)
    meter.record("perplexity", "perplexity_sonar", "analyze", 10.0)
    projection = meter.run_rate_projection(now=datetime(2026, 7, 10, 12, 0, tzinfo=UTC))
    assert projection > 10.0


def test_soft_alert_fires_at_most_once_per_day(store, pricing) -> None:
    meter = _meter_with_budget(store, pricing, 100.0, 1_000.0)
    meter.record("perplexity", "perplexity_sonar", "analyze", 85.0)
    now = datetime(2026, 7, 10, 12, 0, tzinfo=UTC)
    assert meter.maybe_alert_soft_threshold(now) is True
    assert meter.maybe_alert_soft_threshold(now) is False


# --- data transport selection -------------------------------------------


def test_auto_market_source_prefers_kraken_cli_when_available() -> None:
    assert DataConfig(market_source="auto").resolved_source(True) == "kraken_cli"


def test_auto_market_source_falls_back_to_ccxt() -> None:
    assert DataConfig(market_source="auto").resolved_source(False) == "ccxt"


def test_explicit_ccxt_source_ignores_kraken_availability() -> None:
    assert DataConfig(market_source="ccxt").resolved_source(True) == "ccxt"


def test_unknown_market_source_defaults_to_ccxt() -> None:
    assert DataConfig(market_source="banana").resolved_source(True) == "ccxt"
