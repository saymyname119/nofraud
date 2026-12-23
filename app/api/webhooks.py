"""
app/api/webhooks.py — Webhook listener for Razorpay.

Spec §10.1:
  - Validates the X-Razorpay-Signature (using the webhook secret).
  - Listens specifically for `payment.authorized`.
  - Runs the decision pipeline: idempotency → velocity → engine → audit.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.action import action_handler
from app.audit import log as audit_log
from app.config import get_settings
from app.database import begin_payment_write, get_session
from app.decision.engine import decide
from app.idempotency import check_cache, find_recorded_payment, store_decision
from app.velocity import compute_velocity, record_transaction
from app.sse import broadcaster

logger = logging.getLogger(__name__)

router = APIRouter()


class PaymentCard(BaseModel):
    model_config = ConfigDict(strict=True)

    last4: str | None = None
    network: str | None = None
    type: str | None = None


class PaymentNotes(BaseModel):
    model_config = ConfigDict(strict=True)

    name: str | None = None
    email: str | None = None
    device_info: str | None = None


class AuthorizedPayment(BaseModel):
    model_config = ConfigDict(strict=True)

    id: Annotated[str, Field(min_length=1, max_length=64)]
    amount: Annotated[int, Field(gt=0, le=2**63 - 1)]
    email: str | None = None
    method: str | None = None
    user_agent: str | None = None
    notes: PaymentNotes | None = None
    card: PaymentCard | None = None

    @field_validator("notes", mode="before")
    @classmethod
    def empty_notes(cls, value: Any) -> Any:
        return None if value == [] else value


async def verify_signature(request: Request) -> bytes:
    """Verify Razorpay webhook signature (spec §11 #6)."""
    settings = get_settings()
    signature = request.headers.get("x-razorpay-signature", "")
    if not signature:
        raise HTTPException(status_code=400, detail="Missing signature")

    body = await request.body()
    secret = settings.razorpay_webhook_secret.encode()

    expected = hmac.new(secret, body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        logger.warning("Invalid Razorpay webhook signature")
        raise HTTPException(status_code=400, detail="Invalid signature")

    return body


@router.post("/razorpay")
async def razorpay_webhook(
    body: bytes = Depends(verify_signature),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """
    Main webhook entrypoint.
    Executes the entire FraudSpike transaction lifecycle.
    """
    try:
        payload = json.loads(body.decode())
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Invalid JSON")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Expected a webhook object")

    event_type = payload.get("event")
    if event_type != "payment.authorized":
        # We only score authorizations
        return {"status": "ignored", "reason": "not payment.authorized"}

    try:
        payment = payload["payload"]["payment"]["entity"]
        payment_id = AuthorizedPayment.model_validate(payment).id
    except (KeyError, TypeError, ValidationError):
        raise HTTPException(status_code=400, detail="Invalid authorized payment")
    received_at = int(datetime.now(timezone.utc).timestamp())

    # Lock before reading the cache or the chain head, so simultaneous
    # deliveries cannot execute twice or fork the audit chain.
    await begin_payment_write(session)

    # 1. Idempotency Check (spec §11 #8)
    cached = await check_cache(session, payment)
    existing_tx_id = cached.tx_id if cached else await find_recorded_payment(session, payment_id)
    if existing_tx_id:
        return {"status": "ok", "tx_id": existing_tx_id, "cached": True}

    # 2. Velocity Extraction
    velocity = await compute_velocity(session, payment, received_at=received_at)

    # 3. Decision Engine (Pure logic)
    decision = await decide(payment, velocity)

    # 4. Journal DECIDED (Append-only hash chain)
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

    # 5. Execute Action (I/O)
    status, rp_response = await action_handler.execute(decision, payment)

    # 6. Journal ACTION_RESULT
    await audit_log.append_action_result(
        session,
        tx_id=decision.tx_id,
        payment_id=payment_id,
        action_status=status,
        razorpay_response=rp_response,
    )

    # 7. Update State (Velocity + Idempotency)
    await record_transaction(session, payment, decision.tx_id, received_at=received_at)
    await store_decision(
        session, payment, decision.tx_id, payment_id,
        decision.action, decision.p_fraud, decision.reasons
    )

    await session.commit()
    await broadcaster.broadcast("new_payment", {"tx_id": decision.tx_id})

    return {"status": "ok", "tx_id": decision.tx_id}
