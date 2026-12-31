"""Persist intent before dispatch, and keep gateway I/O outside database locks."""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import log as audit_log
from app.audit.models import AuditRecord
from app.config import is_razorpay_mock
from app.database import begin_payment_write
from app.decision.circuit_breaker import CircuitBreaker, get_breaker
from app.decision.engine import DecisionResult, decide
from app.idempotency import check_cache, find_recorded_payment, purge_expired, store_decision
from app.redis_history import publish_history
from app.velocity import _card_history_key, compute_velocity, record_transaction

logger = logging.getLogger(__name__)


class PaymentConflict(Exception):
    """The provider reused an existing ID for a different amount."""


async def existing_result(session: AsyncSession, payment: dict) -> dict | None:
    cached = await check_cache(session, payment)
    if cached:
        tx_id = cached.tx_id
    else:
        previous = await find_recorded_payment(session, payment["id"])
        if previous is None:
            return None
        if previous.amount != payment["amount"] / 100:
            raise PaymentConflict
        tx_id = previous.tx_id

    status = await session.scalar(
        select(AuditRecord.action_status)
        .where(AuditRecord.tx_id == tx_id, AuditRecord.action_status.is_not(None))
        .order_by(AuditRecord.id.desc()).limit(1)
    )
    return {"status": "ok", "tx_id": tx_id, "cached": True, "action_status": status or "PENDING"}


async def process_authorization(
    session: AsyncSession,
    payment: dict[str, Any],
    *,
    received_at: int,
    execute_action: Callable[[DecisionResult, dict[str, Any]], Awaitable[tuple[str, dict]]],
    breaker: CircuitBreaker | None = None,
    simulated: bool = False,
) -> dict[str, Any]:
    payment_id = payment["id"]
    breaker = breaker or get_breaker()
    await begin_payment_write(session)
    previous = await existing_result(session, payment)
    if previous:
        await session.commit()
        return previous

    session.info.pop("history_source", None)
    velocity = await compute_velocity(session, payment, received_at=received_at)
    decision = await decide(payment, velocity, breaker=breaker)
    decision.layer_verdicts["gateway"] = "mock" if is_razorpay_mock() else "razorpay"
    if simulated:
        decision.layer_verdicts["gateway"] = "simulation"
    if "history_source" in session.info:
        decision.layer_verdicts["history_source"] = session.info["history_source"]
    await audit_log.append_decided(
        session,
        tx_id=decision.tx_id,
        payment_id=payment_id,
        amount=decision.amount,
        p_fraud=decision.p_fraud,
        action=decision.effective_action,
        escalate=decision.escalate,
        reasons=decision.reasons,
        layer_verdicts=decision.layer_verdicts,
        feature_vector_hash=decision.feature_vector_hash,
        model_version=decision.model_version,
        config_hash=decision.config_hash,
        shadow_mode=decision.shadow_mode,
    )
    await record_transaction(session, payment, decision.tx_id, received_at=received_at)
    await purge_expired(session)
    # Legacy cache rows require a real score. The durable ID lookup also
    # covers policy-only decisions, with no invented probability.
    if decision.p_fraud is not None:
        await store_decision(
            session, payment, decision.tx_id, payment_id,
            decision.action, decision.p_fraud, decision.reasons,
        )
    await session.commit()

    if not decision.shadow_mode and decision.resolving_layer == "circuit_breaker":
        await breaker.record(is_hold=None)
    elif not decision.shadow_mode and decision.scoring_result is not None:
        await breaker.record(is_hold=decision.action == "HOLD")
    key = _card_history_key(payment, received_at)
    if key and session.info.get("payment_ledger"):
        await publish_history(key, decision.tx_id, received_at)

    # A crash after this point leaves an inspectable pending decision. A
    # webhook retry must never submit a second capture on an uncertain outcome.
    try:
        status, response = await execute_action(decision, payment)
    except Exception as exc:
        logger.error("Action outcome unknown for %s (%s)", decision.tx_id, type(exc).__name__)
        status, response = "UNKNOWN", {"reason": "reconciliation_required"}

    await begin_payment_write(session)
    reconciled = await session.scalar(
        select(AuditRecord.action_status).where(
            AuditRecord.tx_id == decision.tx_id, AuditRecord.record_type == "RECONCILED"
        )
    )
    if reconciled is None:
        await audit_log.append_action_result(
            session, tx_id=decision.tx_id, payment_id=payment_id,
            action_status=status, razorpay_response=response,
        )
    else:
        status = reconciled
    await session.commit()
    session.info["payment_event"] = {
        "tx_id": decision.tx_id,
        "action": decision.effective_action,
        "action_status": status,
        "p_fraud": decision.p_fraud,
        "reasons": decision.reasons,
    }
    return {"status": "ok", "tx_id": decision.tx_id, "action_status": status}
