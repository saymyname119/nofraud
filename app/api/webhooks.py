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
from app.config import get_settings
from app.database import get_session
from app.payments import process_authorization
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
        AuthorizedPayment.model_validate(payment)
    except (KeyError, TypeError, ValidationError):
        raise HTTPException(status_code=400, detail="Invalid authorized payment")
    received_at = int(datetime.now(timezone.utc).timestamp())

    result = await process_authorization(
        session, payment, received_at=received_at, execute_action=action_handler.execute,
    )
    if not result.get("cached"):
        await broadcaster.broadcast("new_payment", {"tx_id": result["tx_id"]})
    return result
