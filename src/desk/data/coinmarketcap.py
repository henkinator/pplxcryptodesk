"""CoinMarketCap REST client with on-disk TTL cache and graceful degradation.

Free-tier aware: only uses endpoints available on the CMC Basic plan
(listings/latest, quotes/latest, info, global-metrics/quotes/latest).
If no API key is configured, every method logs a warning and returns an
empty result instead of raising, so the rest of the pipeline can proceed.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from desk.logging_setup import get_logger

logger = get_logger("data.coinmarketcap")

BASE_URL = "https://pro-api.coinmarketcap.com"


@dataclass(frozen=True)
class CoinListing:
    """A single CoinMarketCap listing entry (subset of fields we use)."""

    symbol: str
    name: str
    cmc_rank: int
    market_cap_usd: float
    price_usd: float
    volume_24h_usd: float
    percent_change_24h: float


@dataclass
class DiskCache:
    """Minimal JSON-file cache with a time-to-live per key."""

    cache_dir: Path
    ttl_seconds: int = 300

    def __post_init__(self) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        safe_key = "".join(c if c.isalnum() or c in "._-" else "_" for c in key)
        return self.cache_dir / f"{safe_key}.json"

    def get(self, key: str) -> Any | None:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        if time.time() - payload.get("_cached_at", 0) > self.ttl_seconds:
            return None
        return payload.get("data")

    def set(self, key: str, data: Any) -> None:
        path = self._path(key)
        try:
            path.write_text(
                json.dumps({"_cached_at": time.time(), "data": data}, default=str),
                encoding="utf-8",
            )
        except OSError:
            logger.warning("cmc_cache_write_failed", extra={"extra_fields": {"key": key}})


class RetryableHTTPError(RuntimeError):
    """Raised for HTTP errors worth retrying (timeouts, 5xx, 429)."""


@dataclass
class CoinMarketCapClient:
    """Thin, cached, resilient wrapper over the CoinMarketCap REST API."""

    api_key: str
    cache_dir: Path = field(default_factory=lambda: Path("data/cache/cmc"))
    ttl_seconds: int = 300
    timeout_seconds: float = 15.0
    session: requests.Session = field(default_factory=requests.Session)
    cost_meter: Any | None = None
    force_cache_only: bool = False

    def __post_init__(self) -> None:
        self._cache = DiskCache(self.cache_dir, self.ttl_seconds)

    def _degraded(self) -> bool:
        return self.force_cache_only or (
            self.cost_meter is not None and self.cost_meter.should_degrade_cmc()
        )

    def _meter(self, operation: str, credits: float, cache_hit: bool) -> None:
        if self.cost_meter is not None:
            self.cost_meter.record_cmc_call(operation, credits=credits, cache_hit=cache_hit)

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {"Accepts": "application/json", "X-CMC_PRO_API_KEY": self.api_key}

    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.5, min=0.5, max=4),
        retry=retry_if_exception_type(RetryableHTTPError),
    )
    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        response = self.session.get(
            f"{BASE_URL}{path}",
            headers=self._headers(),
            params=params,
            timeout=self.timeout_seconds,
        )
        if response.status_code == 429 or response.status_code >= 500:
            raise RetryableHTTPError(f"CMC {response.status_code} on {path}")
        response.raise_for_status()
        payload: dict[str, Any] = response.json()
        return payload

    def listings_latest(self, limit: int = 100, convert: str = "USD") -> list[CoinListing]:
        """Top-N coins by market cap. Empty list if unconfigured or on error."""
        if not self.is_configured:
            logger.warning(
                "cmc_not_configured", extra={"extra_fields": {"method": "listings_latest"}}
            )
            return []
        cache_key = f"listings_{limit}_{convert}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            self._meter("listings_latest", credits=1, cache_hit=True)
            return [CoinListing(**item) for item in cached]
        if self._degraded():
            logger.warning(
                "cmc_degraded_budget_hard_limit",
                extra={"extra_fields": {"method": "listings_latest"}},
            )
            return []
        try:
            payload = self._get(
                "/v1/cryptocurrency/listings/latest",
                {"limit": limit, "convert": convert},
            )
        except (requests.RequestException, RetryableHTTPError) as exc:
            logger.warning("cmc_listings_failed", extra={"extra_fields": {"error": str(exc)}})
            return []
        self._meter("listings_latest", credits=1, cache_hit=False)
        listings: list[CoinListing] = []
        for item in payload.get("data", []):
            quote = item.get("quote", {}).get(convert, {})
            listings.append(
                CoinListing(
                    symbol=item.get("symbol", ""),
                    name=item.get("name", ""),
                    cmc_rank=int(item.get("cmc_rank", 0) or 0),
                    market_cap_usd=float(quote.get("market_cap") or 0.0),
                    price_usd=float(quote.get("price") or 0.0),
                    volume_24h_usd=float(quote.get("volume_24h") or 0.0),
                    percent_change_24h=float(quote.get("percent_change_24h") or 0.0),
                )
            )
        self._cache.set(cache_key, [listing.__dict__ for listing in listings])
        return listings

    def quotes_latest(self, symbols: list[str], convert: str = "USD") -> dict[str, dict[str, Any]]:
        """Latest quote snapshot for a set of symbols. Empty dict on failure."""
        if not self.is_configured or not symbols:
            if not self.is_configured:
                logger.warning(
                    "cmc_not_configured", extra={"extra_fields": {"method": "quotes_latest"}}
                )
            return {}
        cache_key = f"quotes_{'_'.join(sorted(symbols))}_{convert}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            self._meter("quotes_latest", credits=1, cache_hit=True)
            return cached
        if self._degraded():
            logger.warning(
                "cmc_degraded_budget_hard_limit",
                extra={"extra_fields": {"method": "quotes_latest"}},
            )
            return {}
        try:
            payload = self._get(
                "/v1/cryptocurrency/quotes/latest",
                {"symbol": ",".join(symbols), "convert": convert},
            )
        except (requests.RequestException, RetryableHTTPError) as exc:
            logger.warning("cmc_quotes_failed", extra={"extra_fields": {"error": str(exc)}})
            return {}
        self._meter("quotes_latest", credits=1, cache_hit=False)
        data = payload.get("data", {})
        self._cache.set(cache_key, data)
        return data

    def info(self, symbols: list[str]) -> dict[str, Any]:
        """Static metadata (logo, description, urls) for symbols."""
        if not self.is_configured or not symbols:
            if not self.is_configured:
                logger.warning("cmc_not_configured", extra={"extra_fields": {"method": "info"}})
            return {}
        cache_key = f"info_{'_'.join(sorted(symbols))}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            self._meter("info", credits=1, cache_hit=True)
            return cached
        if self._degraded():
            logger.warning(
                "cmc_degraded_budget_hard_limit", extra={"extra_fields": {"method": "info"}}
            )
            return {}
        try:
            payload = self._get("/v2/cryptocurrency/info", {"symbol": ",".join(symbols)})
        except (requests.RequestException, RetryableHTTPError) as exc:
            logger.warning("cmc_info_failed", extra={"extra_fields": {"error": str(exc)}})
            return {}
        self._meter("info", credits=1, cache_hit=False)
        data = payload.get("data", {})
        self._cache.set(cache_key, data)
        return data

    def global_metrics(self, convert: str = "USD") -> dict[str, Any]:
        """Global market metrics (total market cap, BTC dominance, etc.)."""
        if not self.is_configured:
            logger.warning(
                "cmc_not_configured", extra={"extra_fields": {"method": "global_metrics"}}
            )
            return {}
        cache_key = f"global_{convert}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            self._meter("global_metrics", credits=1, cache_hit=True)
            return cached
        if self._degraded():
            logger.warning(
                "cmc_degraded_budget_hard_limit",
                extra={"extra_fields": {"method": "global_metrics"}},
            )
            return {}
        try:
            payload = self._get(
                "/v1/global-metrics/quotes/latest",
                {"convert": convert},
            )
        except (requests.RequestException, RetryableHTTPError) as exc:
            logger.warning("cmc_global_metrics_failed", extra={"extra_fields": {"error": str(exc)}})
            return {}
        self._meter("global_metrics", credits=1, cache_hit=False)
        data = payload.get("data", {})
        self._cache.set(cache_key, data)
        return data
