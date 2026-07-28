"""Perplexity Sonar qualitative signal client.

Sends a structured prompt asking for catalysts, regulatory risk, wash-trading
suspicion, a 1-10 confidence score, a summary, and citations, requesting
strict JSON. If ``PERPLEXITY_API_KEY`` is missing, or any call fails after
retries, this returns a neutral score and logs a warning — it never raises
and never blocks the pipeline.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from desk.logging_setup import get_logger

logger = get_logger("signals.qualitative")

SONAR_URL = "https://api.perplexity.ai/chat/completions"

_SYSTEM_PROMPT = (
    "You are a crypto markets research analyst. You must respond with STRICT JSON only, "
    "no markdown fences, no commentary outside the JSON object. The JSON object must have "
    "exactly these keys: catalysts (array of strings), regulatory_risk (string: low|medium|high), "
    "wash_trading_suspicion (string: low|medium|high), confidence_1_10 (number), "
    "summary (string, 2-3 sentences), citations (array of URL strings)."
)


def _build_prompt(symbol: str) -> str:
    return (
        f"Research {symbol} cryptocurrency for the last 7 days. Identify concrete catalysts "
        "(listings, partnerships, protocol upgrades, macro events), assess regulatory risk, "
        "assess wash-trading / artificial volume suspicion, and give a 1-10 confidence score "
        "for a swing-trading thesis. Cite sources."
    )


@dataclass(frozen=True)
class QualitativeSignal:
    """Structured result of a Sonar qualitative research call."""

    symbol: str
    confidence_1_10: float
    catalysts: list[str] = field(default_factory=list)
    regulatory_risk: str = "unknown"
    wash_trading_suspicion: str = "unknown"
    summary: str = ""
    citations: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
    is_fallback: bool = False


def _extract_json(text: str) -> dict[str, Any] | None:
    """Robustly extract a JSON object from a possibly-noisy LLM response."""
    text = text.strip()
    # Strip common markdown code fences.
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        result: dict[str, Any] = json.loads(text)
        return result
    except json.JSONDecodeError:
        pass
    # Fall back to locating the first balanced {...} block.
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                candidate = text[start : i + 1]
                try:
                    result = json.loads(candidate)
                    return result
                except json.JSONDecodeError:
                    return None
    return None


def _neutral_signal(
    symbol: str, neutral_score: float, is_fallback: bool = True
) -> QualitativeSignal:
    return QualitativeSignal(
        symbol=symbol,
        confidence_1_10=neutral_score,
        catalysts=[],
        regulatory_risk="unknown",
        wash_trading_suspicion="unknown",
        summary="Qualitative signal unavailable; using neutral fallback score.",
        citations=[],
        cost_usd=0.0,
        is_fallback=is_fallback,
    )


class RetryableSonarError(RuntimeError):
    """Raised for Sonar HTTP errors worth retrying."""


@dataclass
class DiskCache:
    """Minimal JSON-file cache keyed by (symbol, hour)."""

    cache_dir: Path
    ttl_seconds: int = 3600

    def __post_init__(self) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in key)
        return self.cache_dir / f"{safe}.json"

    def get(self, key: str) -> dict[str, Any] | None:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        if time.time() - payload.get("_cached_at", 0) > self.ttl_seconds:
            return None
        data: dict[str, Any] | None = payload.get("data")
        return data

    def set(self, key: str, data: dict[str, Any]) -> None:
        path = self._path(key)
        try:
            path.write_text(json.dumps({"_cached_at": time.time(), "data": data}), encoding="utf-8")
        except OSError:
            logger.warning("qualitative_cache_write_failed", extra={"extra_fields": {"key": key}})


@dataclass
class SonarClient:
    """Client for the Perplexity Sonar chat-completions API."""

    api_key: str
    model: str = "sonar"
    timeout_seconds: float = 30.0
    max_retries: int = 3
    neutral_score: float = 5.0
    cost_per_request_usd: float = 0.005
    cache_dir: Path = field(default_factory=lambda: Path("data/cache/sonar"))
    cache_ttl_seconds: int = 3600
    session: requests.Session = field(default_factory=requests.Session)
    cost_meter: Any | None = None
    force_degrade: bool = False
    total_cost_usd: float = field(default=0.0, init=False)
    total_calls: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self._cache = DiskCache(self.cache_dir, self.cache_ttl_seconds)

    def _pricing_service_name(self) -> str:
        model = (self.model or "sonar").lower()
        if "deep_research" in model or "deep-research" in model:
            return "perplexity_sonar_deep_research"
        if "reasoning" in model:
            return "perplexity_sonar_reasoning_pro"
        if "pro" in model:
            return "perplexity_sonar_pro"
        return "perplexity_sonar"

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _cache_key(self, symbol: str) -> str:
        hour_bucket = int(time.time() // 3600)
        return f"{symbol}_{hour_bucket}"

    def _do_retryable_request(self, symbol: str) -> dict[str, Any]:
        @retry(
            reraise=True,
            stop=stop_after_attempt(self.max_retries),
            wait=wait_exponential(multiplier=1, min=1, max=8),
            retry=retry_if_exception_type(RetryableSonarError),
        )
        def _call() -> dict[str, Any]:
            response = self.session.post(
                SONAR_URL,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": _SYSTEM_PROMPT},
                        {"role": "user", "content": _build_prompt(symbol)},
                    ],
                    "temperature": 0.2,
                },
                timeout=self.timeout_seconds,
            )
            if response.status_code == 429 or response.status_code >= 500:
                raise RetryableSonarError(f"Sonar {response.status_code}")
            response.raise_for_status()
            payload: dict[str, Any] = response.json()
            return payload

        return _call()

    def get_signal(self, symbol: str) -> QualitativeSignal:
        """Fetch (or reuse cached) qualitative signal for ``symbol``.

        Never raises. Falls back to a neutral score on any failure or when
        the API key is not configured.
        """
        if not self.is_configured:
            logger.warning("sonar_not_configured", extra={"extra_fields": {"symbol": symbol}})
            return _neutral_signal(symbol, self.neutral_score)

        if self.force_degrade or (
            self.cost_meter is not None and self.cost_meter.should_degrade_sonar()
        ):
            logger.warning(
                "sonar_degraded_budget_hard_limit", extra={"extra_fields": {"symbol": symbol}}
            )
            return _neutral_signal(symbol, self.neutral_score)

        cache_key = self._cache_key(symbol)
        cached = self._cache.get(cache_key)
        if cached is not None:
            if self.cost_meter is not None:
                self.cost_meter.record_sonar_call(
                    self._pricing_service_name(), symbol, cache_hit=True
                )
            return QualitativeSignal(**cached)

        try:
            payload = self._do_retryable_request(symbol)
        except (requests.RequestException, RetryableSonarError) as exc:
            logger.warning(
                "sonar_request_failed",
                extra={"extra_fields": {"symbol": symbol, "error": str(exc)}},
            )
            return _neutral_signal(symbol, self.neutral_score)

        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            logger.warning(
                "sonar_malformed_response",
                extra={"extra_fields": {"symbol": symbol, "error": str(exc)}},
            )
            return _neutral_signal(symbol, self.neutral_score)

        parsed = _extract_json(content)
        if parsed is None:
            logger.warning("sonar_json_parse_failed", extra={"extra_fields": {"symbol": symbol}})
            return _neutral_signal(symbol, self.neutral_score)

        usage = payload.get("usage", {}) or {}
        input_tokens = int(usage.get("prompt_tokens", 0) or 0)
        output_tokens = int(usage.get("completion_tokens", 0) or 0)

        self.total_calls += 1
        if self.cost_meter is not None:
            call_cost = self.cost_meter.record_sonar_call(
                self._pricing_service_name(), symbol, input_tokens, output_tokens, cache_hit=False
            )
        else:
            call_cost = self.cost_per_request_usd
        self.total_cost_usd += call_cost

        try:
            confidence = float(parsed.get("confidence_1_10", self.neutral_score))
        except (TypeError, ValueError):
            confidence = self.neutral_score
        confidence = max(1.0, min(10.0, confidence))

        signal = QualitativeSignal(
            symbol=symbol,
            confidence_1_10=confidence,
            catalysts=list(parsed.get("catalysts", []) or []),
            regulatory_risk=str(parsed.get("regulatory_risk", "unknown")),
            wash_trading_suspicion=str(parsed.get("wash_trading_suspicion", "unknown")),
            summary=str(parsed.get("summary", "")),
            citations=list(parsed.get("citations", []) or []),
            cost_usd=call_cost,
            is_fallback=False,
        )
        self._cache.set(cache_key, signal.__dict__)
        return signal
