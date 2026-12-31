"""
app/scoring/pipeline.py — PURE scoring pipeline.

Features → inference → calibration → reasons.
No policy, no side effects, no Razorpay calls.

Spec §8.1: "scoring/ contains no policy and no side effects"
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from app.scoring.features import FeatureVector, build_feature_vector
from app.scoring.model import FraudModel, ScoringResult, get_model

logger = logging.getLogger(__name__)


async def score_payment(
    payment: dict[str, Any],
    velocity: dict[str, float],
    *,
    scored_at: datetime | None = None,
    model: FraudModel | None = None,
) -> ScoringResult:
    """
    Full scoring pipeline for a single payment.

    Args:
        payment: Razorpay payment dict from the webhook payload
        velocity: velocity counts from the velocity store
        model: optional fitted bundle used by offline comparisons

    Returns:
        ScoringResult with calibrated P(fraud), reason codes, and hashes.
        The model version and feature_vector_hash are included for the audit log.
    """
    if model is None:
        model = get_model()
    artifact = model._model  # access the artifact dict

    email_domain_encoder = artifact.get("email_domain_encoder", {})
    device_info_encoder = artifact.get("device_info_encoder", {})

    fv: FeatureVector = build_feature_vector(
        payment=payment,
        velocity=velocity,
        email_domain_encoder=email_domain_encoder,
        device_info_encoder=device_info_encoder,
        product_encoder=artifact.get("product_encoder"),
        card4_encoder=artifact.get("card4_encoder"),
        card6_encoder=artifact.get("card6_encoder"),
        device_type_encoder=artifact.get("device_type_encoder"),
        scored_at=scored_at,
    )

    result: ScoringResult = await asyncio.to_thread(model.score, fv)
    logger.debug(f"Model input hash={result.feature_vector_hash[:16]}...")

    logger.info(
        f"Scored payment: p={result.p:.3f}, reasons={[r.value for r in result.reasons]}, "
        f"version={result.model_version}"
    )

    return result
