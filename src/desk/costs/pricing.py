"""Versioned pricing table for every metered provider/service.

Prices are data, not code: the defaults below mirror the Notion cost plan,
but `config/pricing.yaml` always takes precedence when present, so prices
can be updated without touching a single call site.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

# --- default pricing rows (Notion plan, as_of 2026-07-01) --------------------

DEFAULT_PRICING: dict[str, dict[str, Any]] = {
    "perplexity_sonar": {
        "as_of": "2026-07-01",
        "input_usd_per_million_tokens": 1.0,
        "output_usd_per_million_tokens": 1.0,
        "request_fee_usd_per_1k_low": 5.0,
        "request_fee_usd_per_1k_high": 12.0,
    },
    "perplexity_sonar_pro": {
        "as_of": "2026-07-01",
        "input_usd_per_million_tokens": 3.0,
        "output_usd_per_million_tokens": 15.0,
        "request_fee_usd_per_1k_low": 6.0,
        "request_fee_usd_per_1k_high": 14.0,
    },
    "perplexity_sonar_reasoning_pro": {
        "as_of": "2026-07-01",
        "input_usd_per_million_tokens": 2.0,
        "output_usd_per_million_tokens": 8.0,
        "request_fee_usd_per_1k_low": 6.0,
        "request_fee_usd_per_1k_high": 14.0,
    },
    "perplexity_sonar_deep_research": {
        "as_of": "2026-07-01",
        "input_usd_per_million_tokens": 2.0,
        "output_usd_per_million_tokens": 8.0,
        "per_search_query_usd": 5.0,
    },
    "agent_api_finance_search": {
        "as_of": "2026-07-01",
        "usd_per_invocation": 0.005,
    },
    "agent_api_web_search": {
        "as_of": "2026-07-01",
        "usd_per_invocation": 0.005,
    },
    "agent_api_code_sandbox": {
        "as_of": "2026-07-01",
        "usd_per_session": 0.03,
        "session_window_minutes": 20,
    },
    "coinmarketcap": {
        "as_of": "2026-07-01",
        "billing_model": "credit_based",
        "free_tier_credits_per_month": 10000,
    },
    "exchange_trading_fees": {
        "as_of": "2026-07-01",
        "billing_model": "bps_per_fill",
    },
}

DEFAULT_BUDGETS: dict[str, Any] = {
    "monthly_usd_budget": 240.0,
    "daily_usd_budget": 12.0,
    "cmc_monthly_credit_budget": 10000,
    "soft_threshold_pct": 0.80,
    "hard_threshold_pct": 1.00,
}

DEFAULT_REFERENCE_BASELINE: dict[str, float] = {
    "notion_plan_monthly_usd_low": 215.0,
    "notion_plan_monthly_usd_high": 255.0,
}


@dataclass(frozen=True)
class PricingRow:
    """One provider/service pricing row, duck-typed access to raw fields."""

    service: str
    as_of: str
    fields: dict[str, Any] = field(default_factory=dict)

    def get(self, key: str, default: float = 0.0) -> float:
        value = self.fields.get(key, default)
        try:
            return float(value)
        except (TypeError, ValueError):
            return default


@dataclass(frozen=True)
class BudgetConfig:
    monthly_usd_budget: float = 240.0
    daily_usd_budget: float = 12.0
    cmc_monthly_credit_budget: int = 10_000
    soft_threshold_pct: float = 0.80
    hard_threshold_pct: float = 1.00


@dataclass(frozen=True)
class ReferenceBaseline:
    notion_plan_monthly_usd_low: float = 215.0
    notion_plan_monthly_usd_high: float = 255.0


@dataclass(frozen=True)
class PricingTable:
    """Full pricing table + budgets, loaded from YAML with code defaults as
    fallback for any missing row or key."""

    rows: dict[str, PricingRow]
    budgets: BudgetConfig
    reference_baseline: ReferenceBaseline

    def row(self, service: str) -> PricingRow:
        if service in self.rows:
            return self.rows[service]
        defaults = DEFAULT_PRICING.get(service, {})
        return PricingRow(
            service=service, as_of=str(defaults.get("as_of", "unknown")), fields=defaults
        )

    def estimate(
        self,
        service: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        requests: int = 1,
    ) -> float:
        """Estimate USD cost for a call to ``service``.

        Handles token-priced Sonar models (using the low end of the
        request-fee range as the per-request floor added to token costs),
        per-invocation Agent API tools, and per-session sandbox pricing.
        Unknown services return 0.0.
        """
        row = self.row(service)
        if service.startswith("perplexity_sonar"):
            token_cost = input_tokens / 1_000_000 * row.get(
                "input_usd_per_million_tokens"
            ) + output_tokens / 1_000_000 * row.get("output_usd_per_million_tokens")
            if "per_search_query_usd" in row.fields:
                per_query = row.get("per_search_query_usd")
                return round(token_cost + per_query * requests, 8)
            # Use the low end of the request-fee band per 1k requests as a
            # conservative floor, prorated to the actual request count.
            request_fee_low = row.get("request_fee_usd_per_1k_low")
            floor_cost = (request_fee_low / 1000) * requests
            return round(max(token_cost, floor_cost), 8)
        if service in ("agent_api_finance_search", "agent_api_web_search"):
            return round(row.get("usd_per_invocation") * requests, 8)
        if service == "agent_api_code_sandbox":
            return round(row.get("usd_per_session") * requests, 8)
        return 0.0


def _merge(defaults: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(defaults)
    merged.update(override or {})
    return merged


def load_pricing_table(config_dir: str | Path = "config") -> PricingTable:
    """Load `config/pricing.yaml`, falling back to code defaults for any
    missing file, section, or key."""
    path = Path(config_dir) / "pricing.yaml"
    raw: dict[str, Any] = {}
    if path.exists():
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (yaml.YAMLError, OSError):
            raw = {}

    pricing_raw = raw.get("pricing", {}) if isinstance(raw, dict) else {}
    rows: dict[str, PricingRow] = {}
    for service, defaults in DEFAULT_PRICING.items():
        merged = _merge(defaults, pricing_raw.get(service, {}))
        rows[service] = PricingRow(
            service=service, as_of=str(merged.get("as_of", "unknown")), fields=merged
        )
    # Include any extra services defined only in the override file.
    for service, override_fields in pricing_raw.items():
        if service not in rows:
            rows[service] = PricingRow(
                service=service,
                as_of=str(override_fields.get("as_of", "unknown")),
                fields=override_fields,
            )

    budgets_raw = _merge(DEFAULT_BUDGETS, raw.get("budgets", {}) if isinstance(raw, dict) else {})
    budgets = BudgetConfig(
        monthly_usd_budget=float(budgets_raw["monthly_usd_budget"]),
        daily_usd_budget=float(budgets_raw["daily_usd_budget"]),
        cmc_monthly_credit_budget=int(budgets_raw["cmc_monthly_credit_budget"]),
        soft_threshold_pct=float(budgets_raw["soft_threshold_pct"]),
        hard_threshold_pct=float(budgets_raw["hard_threshold_pct"]),
    )

    baseline_raw = _merge(
        DEFAULT_REFERENCE_BASELINE,
        raw.get("reference_baseline", {}) if isinstance(raw, dict) else {},
    )
    reference_baseline = ReferenceBaseline(
        notion_plan_monthly_usd_low=float(baseline_raw["notion_plan_monthly_usd_low"]),
        notion_plan_monthly_usd_high=float(baseline_raw["notion_plan_monthly_usd_high"]),
    )

    return PricingTable(rows=rows, budgets=budgets, reference_baseline=reference_baseline)
