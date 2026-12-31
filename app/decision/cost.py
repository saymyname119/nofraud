"""Configurable payment cutoffs and illustrative hold and capture cost estimates."""
from __future__ import annotations

import logging
import math
from typing import Literal

from app.config import get_amount_thresholds, get_cost_params, get_velocity_review_limit, get_verify_threshold_ratio
from app.scoring.history import HISTORY_5MIN

logger = logging.getLogger(__name__)

Action = Literal["CAPTURE", "VERIFY", "HOLD"]


def threshold_for_amount(amount: float) -> float:
    """Return the configured HOLD cutoff, including the upper bound of each band."""
    buckets = get_amount_thresholds()
    for bucket in buckets:
        if amount <= bucket["max_amount"]:
            return float(bucket["min_fraud_prob"])
    return float(buckets[-1]["min_fraud_prob"])


def break_even_probability(amount: float) -> float:
    """
    Solve for equal expected costs, clipped to 1 when holding never saves money.

    The review fee is paid on every hold. Only false-positive friction scales
    with (1 - p), so the fee appears only in the numerator.
    """
    params = get_cost_params()
    friction = params["friction_cost"]
    loss = amount * (1 - params["recovery_rate"])
    denominator = params["hold_efficacy"] * loss + friction
    if denominator <= 0:
        return 1.0  # pathological: never hold
    return min(1.0, (friction + params["review_cost"]) / denominator)


def expected_cost_hold(p: float, amount: float) -> float:
    """Expected cost if we HOLD this payment."""
    params = get_cost_params()
    loss = amount * (1 - params["recovery_rate"])
    residual_fraud = p * (1 - params["hold_efficacy"]) * loss
    false_positive = (1 - p) * params["friction_cost"]
    return residual_fraud + false_positive + params["review_cost"]


def expected_cost_allow(p: float, amount: float) -> float:
    """Expected cost if we CAPTURE (allow) this payment."""
    params = get_cost_params()
    return p * amount * (1 - params["recovery_rate"])


def select_action(p: float, amount: float) -> tuple[Action, dict]:
    """
    Apply inclusive VERIFY and HOLD cutoffs to the calibrated score.

    The default policy pools all amounts. Custom configurations can divide
    amounts into bands. Expected costs are reported for comparison only.
    """
    if not 0 <= p <= 1:
        raise ValueError("Fraud score must be a finite probability")
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Amount must be positive and finite")
    hold_threshold = threshold_for_amount(amount)

    verify_threshold = hold_threshold * get_verify_threshold_ratio()

    cost_allow = expected_cost_allow(p, amount)
    cost_hold = expected_cost_hold(p, amount)

    cost_breakdown = {
        "p_fraud": p,
        "amount": amount,
        "hold_threshold": hold_threshold,
        "verify_threshold": verify_threshold,
        "cost_allow": round(cost_allow, 2),
        "cost_hold": round(cost_hold, 2),
    }

    if p >= hold_threshold:
        action: Action = "HOLD"
    elif p >= verify_threshold:
        action = "VERIFY"
    else:
        action = "CAPTURE"

    logger.debug(
        f"select_action: p={p:.3f}, amount={amount:.0f} → {action} "
        f"(hold_thresh={hold_threshold:.3f}, verify_thresh={verify_threshold:.3f})"
    )

    return action, cost_breakdown


def apply_velocity_review(action: Action, velocity: dict[str, float]) -> tuple[Action, bool]:
    """Require verification for a burst before a low-risk payment would be captured."""
    limit = get_velocity_review_limit()
    recent_count = max(
        velocity.get("count_tx_5min", 0),
        velocity.get(HISTORY_5MIN, 0),
        velocity.get("review_card_5min", 0),
        velocity.get("review_email_5min", 0),
    )
    if action == "CAPTURE" and limit is not None and recent_count >= limit:
        return "VERIFY", True
    return action, False
