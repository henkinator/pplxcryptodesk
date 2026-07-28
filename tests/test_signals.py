"""Technical signal rules, Sonar client fallback, and score aggregation."""

from __future__ import annotations

import pandas as pd
import pytest

from desk.config import AggregateConfig
from desk.signals.aggregate import (
    MAX_QUALITATIVE_WEIGHT,
    Action,
    aggregate_scores,
    effective_qualitative_weight,
)
from desk.signals.qualitative import (
    QualitativeSignal,
    SonarClient,
    _extract_json,
    _neutral_signal,
)
from desk.signals.technical import Direction, TechnicalSignal, compute_technical_signal
from tests.conftest import make_ohlcv

# --- technical -----------------------------------------------------------


def test_insufficient_data_returns_flat_neutral(indicators_cfg, weights_cfg) -> None:
    tiny = make_ohlcv(n=5)
    signal = compute_technical_signal("BTC/USD", tiny, indicators_cfg, weights_cfg)
    assert signal.direction == Direction.FLAT
    assert signal.score == 5.0
    assert signal.reasons


def test_empty_dataframe_returns_flat(indicators_cfg, weights_cfg) -> None:
    empty = pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])
    signal = compute_technical_signal("BTC/USD", empty, indicators_cfg, weights_cfg)
    assert signal.direction == Direction.FLAT


def test_score_always_within_zero_to_ten(indicators_cfg, weights_cfg) -> None:
    for seed in (1, 2, 3, 11, 42):
        df = make_ohlcv(n=200, seed=seed)
        signal = compute_technical_signal("BTC/USD", df, indicators_cfg, weights_cfg)
        assert 0.0 <= signal.score <= 10.0


def test_overbought_parabolic_trend_scores_lower_than_oversold_selloff(
    indicators_cfg, weights_cfg
) -> None:
    """The rule set is mean-reversion / dip-buy oriented by design.

    A parabolic melt-up pins RSI in overbought territory and is scored down,
    while a capitulation sell-off pins RSI oversold and is scored up. This
    encodes the Notion plan's "RSI < 30 + MACD turning + below lower band =
    BUY" logic, so the assertion direction here is intentional.
    """
    melt_up = compute_technical_signal(
        "BTC/USD", make_ohlcv(n=250, seed=5, trend=0.9), indicators_cfg, weights_cfg
    )
    sell_off = compute_technical_signal(
        "BTC/USD", make_ohlcv(n=250, seed=5, trend=-0.9), indicators_cfg, weights_cfg
    )
    assert sell_off.score > melt_up.score
    assert any("overbought" in r for r in melt_up.reasons)
    assert any("oversold" in r for r in sell_off.reasons)


def test_signal_carries_reasons_and_snapshot(indicators_cfg, weights_cfg) -> None:
    signal = compute_technical_signal("ETH/USD", make_ohlcv(), indicators_cfg, weights_cfg)
    assert signal.symbol == "ETH/USD"
    assert signal.reasons
    assert signal.indicators


# --- qualitative ---------------------------------------------------------


def test_sonar_is_not_configured_without_key(tmp_path) -> None:
    assert SonarClient(api_key="", cache_dir=tmp_path / "cache").is_configured is False


def test_sonar_without_api_key_returns_neutral_fallback(tmp_path) -> None:
    client = SonarClient(api_key="", cache_dir=tmp_path / "cache")
    signal = client.get_signal("BTC/USD")
    assert signal.is_fallback is True
    assert signal.confidence_1_10 == 5.0
    assert signal.cost_usd == 0.0


def test_sonar_force_degrade_returns_neutral_without_calling(tmp_path) -> None:
    """Budget hard-stop degrades Sonar but must not raise."""
    client = SonarClient(api_key="pplx-fake", cache_dir=tmp_path / "cache", force_degrade=True)
    signal = client.get_signal("BTC/USD")
    assert signal.is_fallback is True
    assert signal.confidence_1_10 == 5.0


def test_extract_json_from_fenced_code_block() -> None:
    text = 'Here you go:\n```json\n{"confidence_1_10": 8, "summary": "ok"}\n```\nthanks'
    parsed = _extract_json(text)
    assert parsed is not None
    assert parsed["confidence_1_10"] == 8


def test_extract_json_from_bare_object() -> None:
    parsed = _extract_json('prefix {"confidence_1_10": 3.5} suffix')
    assert parsed is not None
    assert parsed["confidence_1_10"] == 3.5


def test_extract_json_returns_none_for_garbage() -> None:
    assert _extract_json("no json here at all") is None


def test_neutral_signal_shape() -> None:
    signal = _neutral_signal("SOL/USD", 5.0)
    assert signal.symbol == "SOL/USD"
    assert signal.is_fallback is True
    assert signal.catalysts == []


# --- aggregation ---------------------------------------------------------


def _tech(score: float, direction: Direction = Direction.BUY) -> TechnicalSignal:
    return TechnicalSignal(
        symbol="BTC/USD", direction=direction, score=score, reasons=["test"], indicators={}
    )


def _qual(
    score: float,
    fallback: bool = False,
    regulatory_risk: str = "low",
    wash: str = "none",
) -> QualitativeSignal:
    return QualitativeSignal(
        symbol="BTC/USD",
        confidence_1_10=score,
        summary="test",
        is_fallback=fallback,
        regulatory_risk=regulatory_risk,
        wash_trading_suspicion=wash,
    )


# --- weight cap ----------------------------------------------------------


def test_default_qualitative_weight_is_fifteen_percent() -> None:
    assert AggregateConfig().qualitative_weight == pytest.approx(0.15)


def test_qualitative_weight_is_hard_capped() -> None:
    """A config asking for 40% is clamped to the 15% ceiling."""
    cfg = AggregateConfig(qualitative_weight=0.40)
    assert effective_qualitative_weight(cfg) == pytest.approx(MAX_QUALITATIVE_WEIGHT)


def test_qualitative_weight_below_cap_is_honoured() -> None:
    assert effective_qualitative_weight(AggregateConfig(qualitative_weight=0.05)) == pytest.approx(
        0.05
    )


def test_negative_qualitative_weight_floors_at_zero() -> None:
    assert effective_qualitative_weight(AggregateConfig(qualitative_weight=-1.0)) == 0.0


def test_capped_weight_bounds_the_worst_case_penalty() -> None:
    """Even a maximally bearish Sonar read can only move a 10.0 setup to 8.5."""
    cfg = AggregateConfig(qualitative_weight=0.99)
    decision = aggregate_scores(_tech(10.0), _qual(0.0), cfg)
    assert decision.final_score == pytest.approx(8.5)


# --- veto-only: never boosts --------------------------------------------


def test_bullish_qualitative_does_not_raise_the_score() -> None:
    """The whole point of veto-only: good news cannot manufacture a setup."""
    decision = aggregate_scores(_tech(5.0), _qual(10.0), AggregateConfig())
    assert decision.final_score == pytest.approx(5.0)
    assert decision.qualitative_penalty == 0.0


def test_equal_qualitative_is_a_no_op() -> None:
    decision = aggregate_scores(_tech(7.0), _qual(7.0), AggregateConfig())
    assert decision.final_score == pytest.approx(7.0)


def test_bullish_qualitative_cannot_promote_watch_to_act() -> None:
    decision = aggregate_scores(_tech(6.0), _qual(10.0), AggregateConfig())
    assert decision.action == Action.WATCH


def test_final_score_never_exceeds_technical_score() -> None:
    for tech_score in (0.0, 2.5, 5.0, 7.5, 10.0):
        for qual_score in (0.0, 5.0, 10.0):
            decision = aggregate_scores(_tech(tech_score), _qual(qual_score), AggregateConfig())
            assert decision.final_score <= tech_score + 1e-9


# --- veto-only: penalty math --------------------------------------------


def test_bearish_qualitative_applies_a_bounded_penalty() -> None:
    """penalty = weight * (technical - qualitative) = 0.15 * (8 - 2) = 0.9."""
    decision = aggregate_scores(_tech(8.0), _qual(2.0), AggregateConfig())
    assert decision.qualitative_penalty == pytest.approx(0.9)
    assert decision.final_score == pytest.approx(7.1)


def test_penalty_can_demote_act_to_watch() -> None:
    """A 7.2 technical with a bearish-but-not-veto Sonar read drops below 7.0."""
    decision = aggregate_scores(_tech(7.2), _qual(4.0), AggregateConfig())
    assert decision.final_score < 7.0
    assert decision.action == Action.WATCH


def test_penalty_is_recorded_in_reasons() -> None:
    decision = aggregate_scores(_tech(8.0), _qual(4.0), AggregateConfig())
    assert any("penalty" in r for r in decision.reasons)


def test_score_is_floored_at_zero() -> None:
    assert aggregate_scores(_tech(0.0), _qual(0.0), AggregateConfig()).final_score >= 0.0


# --- fallback is ignored, not treated as bearish -------------------------


def test_fallback_qualitative_is_ignored_entirely() -> None:
    """An absent opinion is not a bearish opinion — no penalty, no veto."""
    decision = aggregate_scores(_tech(9.0), _qual(5.0, fallback=True), AggregateConfig())
    assert decision.final_score == pytest.approx(9.0)
    assert decision.qualitative_penalty == 0.0
    assert decision.vetoed is False


def test_fallback_still_allows_act() -> None:
    decision = aggregate_scores(_tech(8.0), _qual(5.0, fallback=True), AggregateConfig())
    assert decision.action == Action.ACT


def test_fallback_is_flagged_in_reasons() -> None:
    decision = aggregate_scores(_tech(8.0), _qual(5.0, fallback=True), AggregateConfig())
    assert any("Qualitative layer inactive" in r for r in decision.reasons)


def test_fallback_cannot_trigger_a_veto_even_at_zero_confidence() -> None:
    decision = aggregate_scores(_tech(9.0), _qual(0.0, fallback=True), AggregateConfig())
    assert decision.vetoed is False
    assert decision.action == Action.ACT


# --- hard vetoes ---------------------------------------------------------


def test_low_confidence_forces_skip_despite_perfect_technicals() -> None:
    decision = aggregate_scores(_tech(10.0), _qual(2.0), AggregateConfig())
    assert decision.vetoed is True
    assert decision.action == Action.SKIP


def test_high_regulatory_risk_forces_skip() -> None:
    decision = aggregate_scores(_tech(10.0), _qual(9.0, regulatory_risk="HIGH"), AggregateConfig())
    assert decision.vetoed is True
    assert decision.action == Action.SKIP


def test_suspected_wash_trading_forces_skip() -> None:
    decision = aggregate_scores(_tech(10.0), _qual(9.0, wash="suspected"), AggregateConfig())
    assert decision.vetoed is True
    assert decision.action == Action.SKIP


def test_veto_reasons_are_reported() -> None:
    decision = aggregate_scores(
        _tech(10.0), _qual(1.0, regulatory_risk="severe", wash="confirmed"), AggregateConfig()
    )
    assert len(decision.veto_reasons) == 3
    assert any("HARD VETO" in r for r in decision.reasons)


def test_clean_qualitative_does_not_veto() -> None:
    decision = aggregate_scores(_tech(9.0), _qual(8.0), AggregateConfig())
    assert decision.vetoed is False
    assert decision.action == Action.ACT


def test_veto_thresholds_are_configurable() -> None:
    cfg = AggregateConfig(veto_confidence_at_or_below=6.0)
    assert aggregate_scores(_tech(10.0), _qual(5.5), cfg).vetoed is True


def test_unknown_risk_labels_do_not_veto() -> None:
    """Sonar returning "unknown" must not block trading."""
    decision = aggregate_scores(
        _tech(9.0), _qual(8.0, regulatory_risk="unknown", wash="unknown"), AggregateConfig()
    )
    assert decision.vetoed is False


# --- thresholds ----------------------------------------------------------


def test_act_threshold() -> None:
    assert aggregate_scores(_tech(9.0), _qual(9.0), AggregateConfig()).action == Action.ACT


def test_watch_threshold() -> None:
    assert aggregate_scores(_tech(5.0), _qual(5.0), AggregateConfig()).action == Action.WATCH


def test_skip_below_watch() -> None:
    assert aggregate_scores(_tech(3.5), _qual(3.5), AggregateConfig()).action == Action.SKIP
