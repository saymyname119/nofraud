import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
import hmac
import hashlib
import json
from httpx import AsyncClient
from unittest.mock import patch
from sqlalchemy import delete, update

from app.audit.log import get_all_records
from app.audit.models import DecisionCache, VelocityRecord
from app.config import get_settings
from app.scoring.pipeline import score_payment

def sign_payload(payload: dict) -> str:
    secret = get_settings().razorpay_webhook_secret.encode()
    body = json.dumps(payload).encode()
    return hmac.new(secret, body, hashlib.sha256).hexdigest()

@pytest.mark.asyncio
async def test_missing_signature(client: AsyncClient):
    payload = {"event": "payment.authorized", "payload": {"payment": {"entity": {"id": "pay_123"}}}}
    response = await client.post("/api/v1/webhooks/razorpay", content=json.dumps(payload).encode())
    assert response.status_code == 400
    assert response.json() == {"detail": "Missing signature"}

@pytest.mark.asyncio
async def test_invalid_signature(client: AsyncClient):
    payload = {"event": "payment.authorized", "payload": {"payment": {"entity": {"id": "pay_123"}}}}
    headers = {"x-razorpay-signature": "bad_sig"}
    response = await client.post("/api/v1/webhooks/razorpay", content=json.dumps(payload).encode(), headers=headers)
    assert response.status_code == 400
    assert response.json() == {"detail": "Invalid signature"}

@pytest.mark.asyncio
async def test_idempotency_caching(client: AsyncClient):
    with patch("app.action.action_handler.capture_payment") as mock_capture:
        mock_capture.return_value = {"status": "captured"}
        payload = {
            "event": "payment.authorized",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_TESTIDEM",
                        "amount": 50000,
                        "currency": "INR",
                        "email": "test@example.com",
                        "contact": "9999999999",
                        "method": "card"
                    }
                }
            }
        }
        
        headers = {"x-razorpay-signature": sign_payload(payload)}
        
        # First call
        response1 = await client.post("/api/v1/webhooks/razorpay", content=json.dumps(payload).encode(), headers=headers)
        assert response1.status_code == 200
        data1 = response1.json()
        assert data1["status"] == "ok"
        tx_id_1 = data1["tx_id"]
        
        # Second call (exact same payload) should return the cached tx_id
        response2 = await client.post("/api/v1/webhooks/razorpay", content=json.dumps(payload).encode(), headers=headers)
        assert response2.status_code == 200
        data2 = response2.json()
        assert data2["status"] == "ok"
        assert data2["tx_id"] == tx_id_1  # Must be identically the same transaction ID


def authorization(payment):
    return {"event": "payment.authorized", "payload": {"payment": {"entity": payment}}}


async def send_authorization(client, payload):
    return await client.post(
        "/api/v1/webhooks/razorpay",
        content=json.dumps(payload).encode(),
        headers={"x-razorpay-signature": sign_payload(payload)},
    )


async def test_webhook_requests_verification_for_a_recent_burst(client, db_session, monkeypatch):
    monkeypatch.setattr("app.action.razorpay_client.is_razorpay_mock", lambda: True)
    email = "burst@example.test"
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([
        VelocityRecord(email=email, amount=400, timestamp=now - timedelta(seconds=30 * i), tx_id=f"earlier_{i}")
        for i in range(1, 6)
    ])
    await db_session.commit()

    response = await send_authorization(client, authorization({
        "id": "pay_burst_review", "amount": 49900, "email": email, "method": "card",
    }))
    assert response.status_code == 200
    decided, action = await get_all_records(db_session)
    assert decided["action"] == "VERIFY"
    assert decided["layer_verdicts"]["ml"] == "CAPTURE"
    assert decided["layer_verdicts"]["velocity_review"] == "VERIFY"
    assert "VELOCITY_HIGH" in decided["reasons"]
    assert action["action_status"] == "SUCCESS"
    assert action["razorpay_response"]["mock"] is True


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"event": "payment.authorized", "payload": None},
        authorization({"id": "pay_missing_amount"}),
        authorization({"id": "pay_negative", "amount": -100}),
        authorization({"id": "pay_bad_notes", "amount": 100, "notes": "invalid"}),
    ],
)
async def test_invalid_authorization_rejected_before_action(client, payload):
    with patch("app.action.action_handler.execute") as execute:
        response = await send_authorization(client, payload)
        assert response.status_code == 400
        execute.assert_not_called()


async def test_replays_same_payment_after_cache_expires_or_is_purged(client, db_session):
    payment = {"id": "pay_late_retry", "amount": 49900, "notes": []}
    with patch("app.action.action_handler.execute", return_value=("SUCCESS", {})) as execute:
        original = await send_authorization(client, authorization(payment))
        assert original.status_code == 200
        await db_session.execute(update(DecisionCache).values(created_at=datetime(2000, 1, 1)))
        await db_session.commit()
        expired = await send_authorization(client, authorization(payment))

        await db_session.execute(delete(DecisionCache))
        await db_session.commit()
        enriched = await send_authorization(client, authorization({**payment, "status": "authorized"}))

        for response in (expired, enriched):
            assert response.status_code == 200
            assert response.json() == {**original.json(), "cached": True}
        execute.assert_awaited_once()


async def test_concurrent_payments_execute_once_and_keep_audit_chain(client, db_session):
    first = authorization({"id": "pay_simultaneous_a", "amount": 49900})
    second = authorization({"id": "pay_simultaneous_b", "amount": 49900})

    async def record_action(decision, payment):
        await asyncio.sleep(0.05)
        return "SUCCESS", {}

    with patch("app.action.action_handler.execute", side_effect=record_action) as execute:
        responses = await asyncio.gather(
            send_authorization(client, first),
            send_authorization(client, second),
            send_authorization(client, first),
        )

    assert [response.status_code for response in responses] == [200, 200, 200]
    assert responses[0].json()["tx_id"] == responses[2].json()["tx_id"]
    assert responses[1].json()["tx_id"] != responses[0].json()["tx_id"]
    assert execute.await_count == 2
    records = await get_all_records(db_session)
    assert len(records) == 4
    assert all(record["hash_valid"] for record in records)


@pytest.mark.parametrize(
    ("probability", "expected_action"),
    [(0.2, "CAPTURE"), (0.6, "VERIFY"), (0.9, "HOLD")],
)
async def test_mock_gateway_action_and_audit(client, db_session, monkeypatch, probability, expected_action):
    monkeypatch.setattr("app.action.razorpay_client.is_razorpay_mock", lambda: True)
    payment = {"id": "pay_mock_flow", "amount": 49900}
    score = await score_payment(payment, {})
    with patch("app.decision.engine.score_payment", return_value=replace(score, p=probability)):
        response = await send_authorization(client, authorization(payment))
    assert response.status_code == 200

    decision, result = await get_all_records(db_session)
    assert decision["action"] == expected_action
    assert result["action_status"] == "SUCCESS"
    gateway_response = result["razorpay_response"]
    if expected_action == "HOLD":
        assert gateway_response["action"] == "HOLD"
    else:
        assert gateway_response["mock"] is True
