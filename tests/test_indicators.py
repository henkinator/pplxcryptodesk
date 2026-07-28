"""Indicator correctness against hand-computable references."""

from __future__ import annotations

import numpy as np
import pandas as pd

from desk.signals.indicators import (
    atr,
    bollinger_bands,
    ema,
    enrich_with_indicators,
    macd,
    rsi,
    volume_zscore,
)


def test_rsi_all_gains_is_100() -> None:
    """A strictly rising series has no losses, so RSI must saturate at 100."""
    series = pd.Series(range(1, 40), dtype=float)
    assert rsi(series, period=14).iloc[-1] == 100.0


def test_rsi_all_losses_is_zero() -> None:
    series = pd.Series(range(40, 1, -1), dtype=float)
    assert rsi(series, period=14).iloc[-1] == 0.0


def test_rsi_flat_series_is_neutral_or_nan() -> None:
    """A perfectly flat series has zero gain and zero loss."""
    series = pd.Series([100.0] * 40)
    value = rsi(series, period=14).iloc[-1]
    assert np.isnan(value) or abs(value - 50.0) < 1e-6 or value == 100.0


def test_rsi_bounded_zero_to_hundred(ohlcv: pd.DataFrame) -> None:
    values = rsi(ohlcv["close"], 14).dropna()
    assert values.between(0, 100).all()


def test_ema_matches_pandas_ewm_after_warmup() -> None:
    """EMA is NaN during the warm-up window, then matches pandas ewm exactly."""
    series = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    expected = series.ewm(span=3, min_periods=3, adjust=False).mean()
    pd.testing.assert_series_equal(ema(series, 3), expected, check_names=False)


def test_ema_warmup_window_is_nan() -> None:
    series = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    assert ema(series, 3).iloc[:2].isna().all()


def test_ema_of_constant_series_is_the_constant() -> None:
    series = pd.Series([42.0] * 30)
    assert abs(ema(series, 9).iloc[-1] - 42.0) < 1e-9


def test_macd_histogram_is_line_minus_signal(ohlcv: pd.DataFrame) -> None:
    line, signal, hist = macd(ohlcv["close"], 12, 26, 9)
    assert np.allclose(hist.dropna(), (line - signal).dropna())


def test_macd_of_constant_series_is_zero() -> None:
    series = pd.Series([50.0] * 100)
    line, signal, hist = macd(series, 12, 26, 9)
    assert abs(line.iloc[-1]) < 1e-9
    assert abs(hist.iloc[-1]) < 1e-9


def test_bollinger_bands_are_ordered_and_symmetric() -> None:
    series = pd.Series(np.linspace(10, 50, 100))
    middle, upper, lower = bollinger_bands(series, 20, 2.0)
    assert (upper.dropna() >= middle.dropna()).all()
    assert (middle.dropna() >= lower.dropna()).all()
    span_up = (upper - middle).dropna()
    span_down = (middle - lower).dropna()
    assert np.allclose(span_up, span_down)


def test_bollinger_zero_std_on_constant_series() -> None:
    series = pd.Series([7.0] * 50)
    middle, upper, lower = bollinger_bands(series, 20, 2.0)
    assert abs(upper.iloc[-1] - lower.iloc[-1]) < 1e-9
    assert abs(middle.iloc[-1] - 7.0) < 1e-9


def test_atr_of_constant_range_equals_that_range() -> None:
    """High-low is always 2.0 and there are no gaps, so ATR converges to 2.0."""
    n = 100
    df = pd.DataFrame(
        {
            "high": [101.0] * n,
            "low": [99.0] * n,
            "close": [100.0] * n,
        }
    )
    assert abs(atr(df["high"], df["low"], df["close"], 14).iloc[-1] - 2.0) < 1e-6


def test_atr_is_non_negative(ohlcv: pd.DataFrame) -> None:
    values = atr(ohlcv["high"], ohlcv["low"], ohlcv["close"], 14).dropna()
    assert (values >= 0).all()


def test_volume_zscore_of_constant_volume_is_undefined() -> None:
    """Zero rolling std makes the z-score undefined; we return NaN, not 0/0."""
    series = pd.Series([500.0] * 50)
    assert np.isnan(volume_zscore(series, 20).iloc[-1])


def test_volume_zscore_detects_a_spike() -> None:
    values = [100.0] * 40 + [1000.0]
    series = pd.Series(values)
    assert volume_zscore(series, 20).iloc[-1] > 2.0


def test_enrich_with_indicators_adds_expected_columns(ohlcv: pd.DataFrame, indicators_cfg) -> None:
    enriched = enrich_with_indicators(ohlcv, indicators_cfg)
    for column in ("rsi", "macd_hist", "bb_upper", "bb_lower", "ema_fast", "ema_slow", "atr"):
        assert column in enriched.columns, f"missing indicator column {column}"


def test_enrich_does_not_mutate_input(ohlcv: pd.DataFrame, indicators_cfg) -> None:
    original_columns = list(ohlcv.columns)
    enrich_with_indicators(ohlcv, indicators_cfg)
    assert list(ohlcv.columns) == original_columns
