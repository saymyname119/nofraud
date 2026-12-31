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
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.action import action_handler
from app.config import get_settings, is_razorpay_mock
from app.database import get_session
from app.payments import PaymentConflict, process_authorization
from app.sse import broadcaster

logger = logging.getLogger(__name__)

router = APIRouter()
CardId = Annotated[str, Field(pattern=r"^card_[A-Za-z0-9_-]+$", max_length=128)]


class PaymentCard(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True, str_max_length=1024)

    id: CardId | None = None
    last4: Annotated[str, Field(pattern=r"^[0-9]{4}$")] | None = None
    network: str | None = None
    type: str | None = None


class PaymentNotes(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True, str_max_length=1024)

    name: str | None = None
    email: str | None = None
    device_info: str | None = None


class AuthorizedPayment(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True, str_max_length=1024)

    id: Annotated[str, Field(pattern=r"^pay_[a-zA-Z0-9_-]+$", max_length=64)]
    amount: Annotated[int, Field(gt=0, le=999_999_999_999)]
    card_id: CardId | None = None
    currency: Literal["INR"] = "INR"
    status: Literal["authorized"] = "authorized"
    captured: Literal[False] = False
    created_at: Annotated[int, Field(gt=0)] | None = None
    name: str | None = None
    description: str | None = None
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
    if settings.razorpay_webhook_secret.strip().upper() in {"", "MOCK", "REPLACE_ME"}:
        raise HTTPException(status_code=503, detail="Webhook secret is not configured")
    signature = request.headers.get("x-razorpay-signature", "")
    if not signature:
        raise HTTPException(status_code=400, detail="Missing signature")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1_048_576:
            raise HTTPException(status_code=413, detail="Webhook exceeds 1 MiB")
        body.extend(chunk)
    secret = settings.razorpay_webhook_secret.encode()

    expected = hmac.new(secret, body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        logger.warning("Invalid Razorpay webhook signature")
        raise HTTPException(status_code=400, detail="Invalid signature")

    return bytes(body)


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject ambiguous objects even if the provider signed their exact bytes."""
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Duplicate JSON field")
        result[name] = value
    return result


@router.post("/razorpay")
async def razorpay_webhook(
    body: bytes = Depends(verify_signature),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Accept a signed authorization or acknowledge an unrelated event."""
    try:
        payload = json.loads(body.decode(), object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        raise HTTPException(status_code=400, detail="Invalid JSON")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Expected a webhook object")

    event_type = payload.get("event")
    if not isinstance(event_type, str) or not event_type:
        raise HTTPException(status_code=400, detail="Missing event type")
    if event_type != "payment.authorized":
        # We only score authorizations
        return {"status": "ignored", "reason": "not payment.authorized"}

    received_at = int(datetime.now(timezone.utc).timestamp())
    try:
        entity = AuthorizedPayment.model_validate(payload["payload"]["payment"]["entity"])
        if entity.created_at is not None and entity.created_at > received_at:
            raise ValueError("Future authorization")
        if entity.card_id and entity.card and entity.card.id and entity.card.id != entity.card_id:
            raise ValueError("Conflicting card identifiers")
        if not is_razorpay_mock() and not {"currency", "status"} <= entity.model_fields_set:
            raise ValueError("Missing authorization fields")
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid authorized payment") from None

    try:
        result = await process_authorization(
            session, entity.model_dump(exclude_none=True),
            received_at=received_at, execute_action=action_handler.execute,
        )
    except PaymentConflict:
        raise HTTPException(status_code=409, detail="Payment ID already recorded with a different amount") from None
    if not result.get("cached"):
        await broadcaster.broadcast("new_payment", session.info["payment_event"])
    return result
