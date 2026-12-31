"""Order list checks, the circuit breaker and model policy before applying shadow mode."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.config import get_compliance_lists, get_config_hash, get_velocity_review_limit, is_shadow_mode
from app.decision.circuit_breaker import CircuitBreaker, get_breaker
from app.decision.cost import Action, apply_velocity_review, select_action
from app.scoring.model import FraudModel, ScoringResult
from app.scoring.pipeline import score_payment
from app.scoring.reason_codes import ReasonCode


@dataclass
class DecisionResult:
    """The proposed action, effective action and evidence for one authorization."""

    tx_id: str
    payment_id: str
    amount: float
    scoring_result: ScoringResult | None
    p_fraud: float | None
    action: Action
    escalate: bool
    reasons: list[str]
    shadow_mode: bool
    effective_action: str
    resolving_layer: str
    layer_verdicts: dict[str, str]
    config_hash: str
    model_version: str
    feature_vector_hash: str
    cost_breakdown: dict


def _normalized_entries(entries: list[str]) -> set[str]:
    return {entry.strip().casefold() for entry in entries if entry.strip()}


def _list_decision(payment: dict[str, Any], verdicts: dict[str, str]) -> tuple[Action, str] | None:
    """Apply configured rules in priority order. Notes can only add restrictions."""
    lists = get_compliance_lists()
    notes = payment.get("notes") or {}
    email = (payment.get("email") or "").strip().casefold()
    note_email = (notes.get("email") or "").strip().casefold()
    names = [payment.get("name"), notes.get("name"), payment.get("description")]
    fields = [email, note_email, *(name.casefold() for name in names if isinstance(name, str))]
    keywords = _normalized_entries(lists.get("sanctioned_keywords", []))
    if any(keyword in value for keyword in keywords for value in fields):
        verdicts["compliance"] = "HOLD_ESCALATE"
        return "HOLD", "compliance"
    verdicts["compliance"] = "PASS"

    blocked_emails = _normalized_entries(lists.get("blocklisted_emails", []))
    card = payment.get("card") or {}
    # Prefer the gateway's exact, case-sensitive identifier. Four-digit rules
    # remain supported as broad matches for earlier configurations.
    card_keys = [payment.get("card_id"), card.get("id"), card.get("last4")]
    blocked_cards = {value.strip() for value in lists.get("blocklisted_cards", [])}
    if blocked_emails.intersection((email, note_email)) or any(
        key and key in blocked_cards for key in card_keys
    ):
        verdicts["blocklist"] = "HOLD"
        return "HOLD", "blocklist"
    verdicts["blocklist"] = "PASS"

    if email and email in _normalized_entries(lists.get("allowlisted_emails", [])):
        verdicts["allowlist"] = "CAPTURE"
        return "CAPTURE", "allowlist"
    verdicts["allowlist"] = "NO_MATCH"
    return None


async def decide(
    payment: dict[str, Any],
    velocity: dict[str, float],
    *,
    breaker: CircuitBreaker | None = None,
    model: FraudModel | None = None,
    scored_at: datetime | None = None,
    force_shadow: bool = False,
) -> DecisionResult:
    """Evaluate policy. The payment processor records breaker samples after commit."""
    amount = payment["amount"] / 100.0
    verdicts = dict.fromkeys(
        ("compliance", "blocklist", "allowlist", "breaker", "ml", "velocity_review"), "SKIP"
    )
    score: ScoringResult | None = None
    costs = {}
    reasons = []
    rule = _list_decision(payment, verdicts)
    if rule is not None:
        action, layer = rule
    else:
        status = await (breaker or get_breaker()).status()
        verdicts["breaker"] = status.state
        if status.state == "OPEN":
            verdicts["ml"] = "BYPASSED"
            verdicts["breaker_reason"] = status.reason
            action, layer = "VERIFY", "circuit_breaker"
            costs = {"breaker_rate": status.hold_rate}
        else:
            score = await score_payment(payment, velocity, model=model, scored_at=scored_at)
            model_action, costs = select_action(score.p, amount)
            action, review = apply_velocity_review(model_action, velocity)
            verdicts["ml"] = model_action
            if get_velocity_review_limit() is not None:
                verdicts["velocity_review"] = "VERIFY" if review else "PASS"
            layer = "velocity_review" if review else "ml"
            reasons = [reason.value for reason in score.reasons]
            if review and ReasonCode.VELOCITY_HIGH.value not in reasons:
                reasons.append(ReasonCode.VELOCITY_HIGH.value)

    shadow = force_shadow or is_shadow_mode()
    verdicts["intended_action"] = action
    verdicts["resolving_layer"] = layer
    return DecisionResult(
        tx_id="fs_" + uuid.uuid4().hex[:20],
        payment_id=payment["id"],
        amount=amount,
        scoring_result=score,
        p_fraud=score.p if score is not None else None,
        action=action,
        escalate=layer == "compliance",
        reasons=reasons,
        shadow_mode=shadow,
        effective_action="PASS (shadow)" if shadow else action,
        resolving_layer=layer,
        layer_verdicts=verdicts,
        config_hash=get_config_hash(),
        model_version=score.model_version if score is not None else "n/a",
        feature_vector_hash=score.feature_vector_hash if score is not None else "",
        cost_breakdown=costs,
    )
