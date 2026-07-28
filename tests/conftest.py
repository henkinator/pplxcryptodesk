"""Shared pytest fixtures. No test in this suite may touch the network."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from desk.config import (
    AggregateConfig,
    IndicatorsConfig,
    RiskConfig,
    Settings,
    TechnicalWeightsConfig,
)
from desk.portfolio.store import Store


@pytest.fixture
def indicators_cfg() -> IndicatorsConfig:
    return IndicatorsConfig()


@pytest.fixture
def weights_cfg() -> TechnicalWeightsConfig:
    return TechnicalWeightsConfig()


@pytest.fixture
def aggregate_cfg() -> AggregateConfig:
    return AggregateConfig()


@pytest.fixture
def risk_cfg() -> RiskConfig:
    return RiskConfig()


@pytest.fixture
def paper_settings() -> Settings:
    return Settings(TRADE_MODE="paper", LIVE_TRADING_CONFIRM="")


@pytest.fixture
def store(tmp_path) -> Store:
    s = Store(db_path=str(tmp_path / "test.sqlite3"))
    yield s
    s.close()


def make_ohlcv(n: int = 200, seed: int = 7, trend: float = 0.0) -> pd.DataFrame:
    """Deterministic synthetic OHLCV data for offline tests."""
    rng = np.random.default_rng(seed)
    steps = rng.normal(loc=trend, scale=1.0, size=n)
    close = 100 + np.cumsum(steps)
    close = np.maximum(close, 1.0)
    high = close + np.abs(rng.normal(0.5, 0.2, n))
    low = close - np.abs(rng.normal(0.5, 0.2, n))
    open_ = np.concatenate([[close[0]], close[:-1]])
    volume = np.abs(rng.normal(1_000, 100, n))
    return pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-01-01", periods=n, freq="1h"),
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
    )


@pytest.fixture
def ohlcv() -> pd.DataFrame:
    return make_ohlcv()
