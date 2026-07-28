"""Rule-based technical signal generation from enriched OHLCV indicators."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import pandas as pd

from desk.config import IndicatorsConfig, TechnicalWeightsConfig
from desk.signals.indicators import enrich_with_indicators


class Direction(StrEnum):
    BUY = "BUY"
    SELL = "SELL"
    FLAT = "FLAT"


@dataclass(frozen=True)
class TechnicalSignal:
    """Result of the rule-based technical layer for one symbol."""

    symbol: str
    direction: Direction
    score: float
    reasons: list[str] = field(default_factory=list)
    indicators: dict[str, float] = field(default_factory=dict)


def _rsi_subscore(rsi_value: float, cfg: IndicatorsConfig, reasons: list[str]) -> float:
    """0-10 sub-score: bullish when oversold, bearish when overbought."""
    if pd.isna(rsi_value):
        return 5.0
    if rsi_value <= cfg.rsi_oversold:
        reasons.append(f"RSI {rsi_value:.1f} <= oversold {cfg.rsi_oversold:.0f} (bullish)")
        return 9.0
    if rsi_value >= cfg.rsi_overbought:
        reasons.append(f"RSI {rsi_value:.1f} >= overbought {cfg.rsi_overbought:.0f} (bearish)")
        return 1.0
    # Linear interpolation between oversold (bullish=9) and overbought (bearish=1)
    span = cfg.rsi_overbought - cfg.rsi_oversold
    if span <= 0:
        return 5.0
    frac = (rsi_value - cfg.rsi_oversold) / span
    return float(9.0 - frac * 8.0)


def _macd_subscore(macd_hist: float, prev_macd_hist: float, reasons: list[str]) -> float:
    """0-10 sub-score based on MACD histogram sign and momentum direction."""
    if pd.isna(macd_hist):
        return 5.0
    momentum_up = not pd.isna(prev_macd_hist) and macd_hist > prev_macd_hist
    if macd_hist > 0:
        score = 8.0 if momentum_up else 6.5
        reasons.append(
            f"MACD histogram positive ({macd_hist:.4f}), momentum "
            f"{'rising' if momentum_up else 'flat/falling'}"
        )
    elif macd_hist < 0:
        score = 2.0 if not momentum_up else 3.5
        reasons.append(
            f"MACD histogram negative ({macd_hist:.4f}), momentum "
            f"{'rising' if momentum_up else 'falling'}"
        )
    else:
        score = 5.0
    return score


def _bollinger_subscore(
    close: float, bb_upper: float, bb_lower: float, bb_mid: float, reasons: list[str]
) -> float:
    """0-10 sub-score: bullish near/below lower band, bearish near/above upper."""
    if pd.isna(bb_upper) or pd.isna(bb_lower) or bb_upper == bb_lower:
        return 5.0
    band_width = bb_upper - bb_lower
    position = (close - bb_lower) / band_width  # 0 = at lower band, 1 = at upper band
    if position <= 0.1:
        reasons.append("Price at/below lower Bollinger Band (bullish mean reversion)")
        return 9.0
    if position >= 0.9:
        reasons.append("Price at/above upper Bollinger Band (bearish mean reversion)")
        return 1.0
    return float(9.0 - position * 8.0)


def _ema_cross_subscore(ema_fast: float, ema_slow: float, reasons: list[str]) -> float:
    """0-10 sub-score: bullish when fast EMA above slow EMA, bearish otherwise."""
    if pd.isna(ema_fast) or pd.isna(ema_slow):
        return 5.0
    if ema_fast > ema_slow:
        reasons.append(f"EMA fast ({ema_fast:.4f}) above EMA slow ({ema_slow:.4f}) — uptrend")
        return 8.0
    if ema_fast < ema_slow:
        reasons.append(f"EMA fast ({ema_fast:.4f}) below EMA slow ({ema_slow:.4f}) — downtrend")
        return 2.0
    return 5.0


def _volume_subscore(volume_z: float, reasons: list[str]) -> float:
    """0-10 sub-score: elevated volume amplifies conviction (direction-neutral)."""
    if pd.isna(volume_z):
        return 5.0
    if volume_z >= 2.0:
        reasons.append(f"Volume z-score {volume_z:.2f} — strong participation")
        return 8.0
    if volume_z >= 1.0:
        reasons.append(f"Volume z-score {volume_z:.2f} — above-average participation")
        return 6.5
    if volume_z <= -1.0:
        reasons.append(f"Volume z-score {volume_z:.2f} — weak participation")
        return 3.0
    return 5.0


def compute_technical_signal(
    symbol: str,
    ohlcv: pd.DataFrame,
    indicators_cfg: IndicatorsConfig,
    weights_cfg: TechnicalWeightsConfig,
) -> TechnicalSignal:
    """Compute a :class:`TechnicalSignal` from raw OHLCV data.

    Returns a FLAT/score-5.0 signal (with an explanatory reason) if there is
    not enough data to warm up the indicators.
    """
    min_bars = (
        max(
            indicators_cfg.rsi_period,
            indicators_cfg.macd_slow + indicators_cfg.macd_signal,
            indicators_cfg.bollinger_period,
            indicators_cfg.ema_slow,
            indicators_cfg.atr_period,
            indicators_cfg.volume_zscore_period,
        )
        + 2
    )
    if ohlcv is None or ohlcv.empty or len(ohlcv) < min_bars:
        return TechnicalSignal(
            symbol=symbol,
            direction=Direction.FLAT,
            score=5.0,
            reasons=[
                f"Insufficient OHLCV history "
                f"({0 if ohlcv is None else len(ohlcv)} < {min_bars} bars)"
            ],
            indicators={},
        )

    enriched = enrich_with_indicators(ohlcv, indicators_cfg)
    last = enriched.iloc[-1]
    prev = enriched.iloc[-2]

    reasons: list[str] = []
    rsi_score = _rsi_subscore(last["rsi"], indicators_cfg, reasons)
    macd_score = _macd_subscore(last["macd_hist"], prev["macd_hist"], reasons)
    bb_score = _bollinger_subscore(
        last["close"], last["bb_upper"], last["bb_lower"], last["bb_mid"], reasons
    )
    ema_score = _ema_cross_subscore(last["ema_fast"], last["ema_slow"], reasons)
    vol_score = _volume_subscore(last["volume_zscore"], reasons)

    weighted = (
        rsi_score * weights_cfg.rsi
        + macd_score * weights_cfg.macd
        + bb_score * weights_cfg.bollinger
        + ema_score * weights_cfg.ema_cross
        + vol_score * weights_cfg.volume
    )
    weight_sum = (
        weights_cfg.rsi
        + weights_cfg.macd
        + weights_cfg.bollinger
        + weights_cfg.ema_cross
        + weights_cfg.volume
    )
    final_score = weighted / weight_sum if weight_sum > 0 else 5.0
    final_score = max(0.0, min(10.0, final_score))

    if final_score >= 6.5:
        direction = Direction.BUY
    elif final_score <= 3.5:
        direction = Direction.SELL
    else:
        direction = Direction.FLAT

    indicator_snapshot: dict[str, float] = {
        "rsi": float(last["rsi"]) if pd.notna(last["rsi"]) else float("nan"),
        "macd": float(last["macd"]) if pd.notna(last["macd"]) else float("nan"),
        "macd_signal": (
            float(last["macd_signal"]) if pd.notna(last["macd_signal"]) else float("nan")
        ),
        "macd_hist": float(last["macd_hist"]) if pd.notna(last["macd_hist"]) else float("nan"),
        "bb_upper": float(last["bb_upper"]) if pd.notna(last["bb_upper"]) else float("nan"),
        "bb_mid": float(last["bb_mid"]) if pd.notna(last["bb_mid"]) else float("nan"),
        "bb_lower": float(last["bb_lower"]) if pd.notna(last["bb_lower"]) else float("nan"),
        "ema_fast": float(last["ema_fast"]) if pd.notna(last["ema_fast"]) else float("nan"),
        "ema_slow": float(last["ema_slow"]) if pd.notna(last["ema_slow"]) else float("nan"),
        "atr": float(last["atr"]) if pd.notna(last["atr"]) else float("nan"),
        "volume_zscore": (
            float(last["volume_zscore"]) if pd.notna(last["volume_zscore"]) else float("nan")
        ),
        "close": float(last["close"]),
        "rsi_subscore": rsi_score,
        "macd_subscore": macd_score,
        "bollinger_subscore": bb_score,
        "ema_cross_subscore": ema_score,
        "volume_subscore": vol_score,
    }

    return TechnicalSignal(
        symbol=symbol,
        direction=direction,
        score=round(final_score, 3),
        reasons=reasons,
        indicators=indicator_snapshot,
    )


def signal_to_dict(signal: TechnicalSignal) -> dict[str, Any]:
    """Serialize a TechnicalSignal for display/reporting."""
    return {
        "symbol": signal.symbol,
        "direction": signal.direction.value,
        "score": signal.score,
        "reasons": signal.reasons,
        "indicators": signal.indicators,
    }
