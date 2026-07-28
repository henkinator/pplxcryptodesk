"""Pure pandas/numpy technical indicators (no TA-Lib dependency).

Every function takes/returns :class:`pandas.Series` (or a tuple of them) so
callers can slot results directly into a working OHLCV DataFrame.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Relative Strength Index using Wilder's smoothing.

    Returns a Series aligned to ``close``'s index, with NaN for the warm-up
    window (first ``period`` bars).
    """
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)

    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()

    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    out = 100.0 - (100.0 / (1.0 + rs))
    # Where avg_loss is exactly 0 and avg_gain > 0, RSI is 100.
    out = out.where(~((avg_loss == 0) & (avg_gain > 0)), 100.0)
    # Where both are 0 (flat price), RSI is conventionally 50.
    out = out.where(~((avg_loss == 0) & (avg_gain == 0)), 50.0)
    return out


def ema(series: pd.Series, period: int) -> pd.Series:
    """Exponential moving average with ``period`` span."""
    return series.ewm(span=period, min_periods=period, adjust=False).mean()


def macd(
    close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """MACD line, signal line, and histogram."""
    ema_fast = ema(close, fast)
    ema_slow = ema(close, slow)
    macd_line = ema_fast - ema_slow
    signal_line = ema(macd_line, signal)
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


def bollinger_bands(
    close: pd.Series, period: int = 20, num_std: float = 2.0
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Middle (SMA), upper, and lower Bollinger Bands."""
    middle = close.rolling(window=period, min_periods=period).mean()
    std = close.rolling(window=period, min_periods=period).std(ddof=0)
    upper = middle + num_std * std
    lower = middle - num_std * std
    return middle, upper, lower


def atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    """Average True Range using Wilder's smoothing."""
    prev_close = close.shift(1)
    true_range = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return true_range.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()


def volume_zscore(volume: pd.Series, period: int = 20) -> pd.Series:
    """Rolling z-score of volume: (v - rolling_mean) / rolling_std."""
    mean = volume.rolling(window=period, min_periods=period).mean()
    std = volume.rolling(window=period, min_periods=period).std(ddof=0)
    return (volume - mean) / std.replace(0.0, np.nan)


def enrich_with_indicators(df: pd.DataFrame, cfg) -> pd.DataFrame:  # type: ignore[no-untyped-def]
    """Return a copy of OHLCV ``df`` with all indicator columns appended.

    ``cfg`` is a :class:`desk.config.IndicatorsConfig`-like object (duck
    typed) providing the period/threshold attributes.
    """
    out = df.copy()
    out["rsi"] = rsi(out["close"], cfg.rsi_period)
    macd_line, signal_line, hist = macd(out["close"], cfg.macd_fast, cfg.macd_slow, cfg.macd_signal)
    out["macd"] = macd_line
    out["macd_signal"] = signal_line
    out["macd_hist"] = hist
    mid, upper, lower = bollinger_bands(out["close"], cfg.bollinger_period, cfg.bollinger_std)
    out["bb_mid"] = mid
    out["bb_upper"] = upper
    out["bb_lower"] = lower
    out["ema_fast"] = ema(out["close"], cfg.ema_fast)
    out["ema_slow"] = ema(out["close"], cfg.ema_slow)
    out["atr"] = atr(out["high"], out["low"], out["close"], cfg.atr_period)
    out["volume_zscore"] = volume_zscore(out["volume"], cfg.volume_zscore_period)
    return out
