"""Score and journal an authorized payment in the caller's ledger."""

from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import log as audit_log
from app.database import begin_payment_write
from app.decision.circuit_breaker import CircuitBreaker
from app.decision.engine import DecisionResult, decide
from app.idempotency import check_cache, find_recorded_payment, store_decision
from app.velocity import compute_velocity, record_transaction


async def process_authorization(
    session: AsyncSession,
    payment: dict[str, Any],
    *,
    received_at: int,
    execute_action: Callable[[DecisionResult, dict[str, Any]], Awaitable[tuple[str, dict]]],
    breaker: CircuitBreaker | None = None,
) -> dict[str, Any]:
    payment_id = payment["id"]
    # Serialize the replay check and audit append before an action can run.
    await begin_payment_write(session)
    cached = await check_cache(session, payment)
    existing_tx_id = cached.tx_id if cached else await find_recorded_payment(session, payment_id)
    if existing_tx_id:
        return {"status": "ok", "tx_id": existing_tx_id, "cached": True}

    velocity = await compute_velocity(session, payment, received_at=received_at)
    decision = await decide(payment, velocity, breaker=breaker)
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

    status, response = await execute_action(decision, payment)
    await audit_log.append_action_result(
        session,
        tx_id=decision.tx_id,
        payment_id=payment_id,
        action_status=status,
        razorpay_response=response,
    )
    await record_transaction(session, payment, decision.tx_id, received_at=received_at)
    await store_decision(
        session, payment, decision.tx_id, payment_id,
        decision.action, decision.p_fraud, decision.reasons,
    )
    await session.commit()
    return {"status": "ok", "tx_id": decision.tx_id}
