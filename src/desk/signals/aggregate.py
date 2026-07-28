"""Blend technical and qualitative scores into a final trading decision.

## Why the qualitative layer is capped and veto-only

A Sonar research score is not historically reproducible: you cannot replay the
news environment of six months ago, so you cannot backtest it. Any weight you
give it is weight you cannot validate. Give it 40% of the decision function and
40% of your strategy is unfalsifiable.

So this module enforces two rules:

1. **Hard cap.** The qualitative weight is clamped to
   :data:`MAX_QUALITATIVE_WEIGHT` (0.15) no matter what the config says.
2. **Veto-only.** The qualitative score can *lower* a final score or block a
   trade outright. It can never raise one. Bullish news does not manufacture a
   setup that the price action does not already support.

Consequences that follow from rule 2:

* A neutral fallback score (Sonar unavailable, unconfigured, or budget-degraded)
  is **ignored entirely** rather than dragging good setups down. An absent
  opinion is not a bearish opinion.
* A qualitative score at or above the technical score is a no-op.
* Only a genuine, lower-than-technical Sonar reading applies a penalty, and it
  is bounded by the 15% weight.
* Severe findings (high regulatory risk, suspected wash trading, very low
  confidence) trigger a hard veto that forces SKIP regardless of how good the
  technicals look.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from desk.config import AggregateConfig
from desk.logging_setup import get_logger
from desk.signals.qualitative import QualitativeSignal
from desk.signals.technical import Direction, TechnicalSignal

logger = get_logger("signals.aggregate")

#: Absolute ceiling on qualitative influence. Not user-overridable by design.
MAX_QUALITATIVE_WEIGHT = 0.15


class Action(StrEnum):
    ACT = "ACT"
    WATCH = "WATCH"
    SKIP = "SKIP"


@dataclass(frozen=True)
class Decision:
    """Final decision for one symbol."""

    symbol: str
    technical_score: float
    qualitative_score: float
    final_score: float
    action: Action
    direction: Direction
    reasons: list[str]
    #: True when a hard qualitative veto forced SKIP.
    vetoed: bool = False
    #: Human-readable reasons for the veto, if any.
    veto_reasons: list[str] = field(default_factory=list)
    #: Penalty subtracted from the technical score by the qualitative layer.
    qualitative_penalty: float = 0.0


def effective_qualitative_weight(cfg: AggregateConfig) -> float:
    """Return the qualitative weight actually applied, after clamping.

    Values above :data:`MAX_QUALITATIVE_WEIGHT` are clamped and logged once per
    call so a mis-set config is visible rather than silently honoured.
    """
    requested = max(0.0, float(cfg.qualitative_weight))
    if requested > MAX_QUALITATIVE_WEIGHT:
        logger.warning(
            "qualitative_weight_clamped",
            extra={
                "extra_fields": {
                    "requested": requested,
                    "applied": MAX_QUALITATIVE_WEIGHT,
                    "reason": "Qualitative signals are not backtestable; influence is capped.",
                }
            },
        )
        return MAX_QUALITATIVE_WEIGHT
    return requested


def _hard_veto_reasons(qualitative: QualitativeSignal, cfg: AggregateConfig) -> list[str]:
    """Return every hard-veto reason triggered by this qualitative signal.

    A fallback signal can never veto: an absent opinion is not a bearish one.
    """
    if qualitative.is_fallback:
        return []

    reasons: list[str] = []

    if qualitative.confidence_1_10 <= cfg.veto_confidence_at_or_below:
        reasons.append(
            f"Sonar confidence {qualitative.confidence_1_10:.1f} <= veto threshold "
            f"{cfg.veto_confidence_at_or_below:.1f}"
        )

    regulatory = (qualitative.regulatory_risk or "").strip().lower()
    if regulatory in cfg.veto_regulatory_risk_levels:
        reasons.append(f"Regulatory risk flagged as {regulatory!r}")

    wash = (qualitative.wash_trading_suspicion or "").strip().lower()
    if wash in cfg.veto_wash_trading_levels:
        reasons.append(f"Wash-trading suspicion flagged as {wash!r}")

    return reasons


def aggregate_scores(
    technical: TechnicalSignal,
    qualitative: QualitativeSignal,
    cfg: AggregateConfig,
) -> Decision:
    """Produce a final decision from a technical signal and a qualitative one.

    The technical score is the baseline. The qualitative layer may reduce it by
    at most :data:`MAX_QUALITATIVE_WEIGHT` of the gap between the two scores,
    and may veto the trade entirely. It can never increase the final score.

    Thresholds: ``>= act_threshold`` -> ACT, ``>= watch_threshold`` -> WATCH,
    else SKIP. A hard veto forces SKIP regardless of score.
    """
    reasons = list(technical.reasons)
    weight = effective_qualitative_weight(cfg)
    baseline = max(0.0, min(10.0, technical.score))

    penalty = 0.0
    if qualitative.is_fallback:
        reasons.append(
            "Qualitative layer inactive (Sonar unavailable, unconfigured, or "
            "budget-degraded) — technical score used unmodified"
        )
    elif qualitative.confidence_1_10 >= baseline:
        reasons.append(
            f"Sonar confidence {qualitative.confidence_1_10:.1f} >= technical "
            f"{baseline:.1f}; veto-only mode applies no upward adjustment"
        )
        if qualitative.summary:
            reasons.append(f"Sonar: {qualitative.summary}")
    else:
        penalty = weight * (baseline - qualitative.confidence_1_10)
        reasons.append(
            f"Sonar confidence {qualitative.confidence_1_10:.1f} < technical "
            f"{baseline:.1f}; penalty -{penalty:.2f} applied at {weight:.0%} weight"
        )
        if qualitative.summary:
            reasons.append(f"Sonar: {qualitative.summary}")

    final_score = max(0.0, min(10.0, baseline - penalty))

    veto_reasons = _hard_veto_reasons(qualitative, cfg)
    if veto_reasons:
        action = Action.SKIP
        reasons.extend(f"HARD VETO: {reason}" for reason in veto_reasons)
        logger.warning(
            "qualitative_hard_veto",
            extra={
                "extra_fields": {
                    "symbol": technical.symbol,
                    "technical_score": baseline,
                    "veto_reasons": veto_reasons,
                }
            },
        )
    elif final_score >= cfg.act_threshold:
        action = Action.ACT
    elif final_score >= cfg.watch_threshold:
        action = Action.WATCH
    else:
        action = Action.SKIP

    return Decision(
        symbol=technical.symbol,
        technical_score=round(baseline, 3),
        qualitative_score=qualitative.confidence_1_10,
        final_score=round(final_score, 3),
        action=action,
        direction=technical.direction,
        reasons=reasons,
        vetoed=bool(veto_reasons),
        veto_reasons=veto_reasons,
        qualitative_penalty=round(penalty, 3),
    )
