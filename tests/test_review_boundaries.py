"""Regression cases for decisions at ambiguous time and storage boundaries."""
import hashlib
import hmac
import time
from unittest.mock import patch

import pytest
from sqlalchemy import text

from app.audit.log import get_all_records
from app.config import get_settings, load_config
from app.decision.circuit_breaker import get_breaker
from app.scoring.history import HISTORY_5MIN
from app.velocity import compute_velocity, record_transaction
from tests.test_webhooks import authorization, send_authorization


@pytest.mark.parametrize("identity", [{"card_id": "card_burst"}, {"email": "burst@example.test"}])
async def test_same_second_burst_triggers_review_without_changing_model_features(client, db_session, identity):
    base = {"amount": 49900, "method": "card", "created_at": int(time.time()) - 1, **identity}
    with patch("app.decision.engine.select_action", return_value=("CAPTURE", {})):
        for i in range(6):
            event = authorization({**base, "id": f"pay_burst_{i}"})
            result = await send_authorization(client, event)
            assert (await send_authorization(client, event)).json()["cached"]
            assert result.json()["action_status"] == ("SUCCESS" if i < 5 else "REVIEW_REQUIRED")
    rows = await get_all_records(db_session)
    decisions = [row for row in rows if row["record_type"] == "DECIDED"]
    assert len(decisions) == 6
    assert len({row["feature_vector_hash"] for row in decisions}) == 1
    assert decisions[-1]["layer_verdicts"]["velocity_review"] == "VERIFY"


async def test_equal_day_count_cannot_hide_wrong_short_window(db_session):
    payment = {"amount": 49900, "method": "card", "card_id": "card_history"}
    await record_transaction(db_session, payment, "earlier", received_at=1000)
    db_session.info["payment_ledger"] = True
    with patch("app.velocity.read_counts", return_value=(0, 1, 1)):
        result = await compute_velocity(db_session, payment, received_at=1020)
    assert result[HISTORY_5MIN] == 1
    assert db_session.info["history_source"] == "sql"


async def test_sustained_arrivals_keep_breaker_open(client, monkeypatch):
    settings = load_config()["circuit_breaker"]
    monkeypatch.setitem(settings, "max_decisions_per_minute", 2)
    monkeypatch.setitem(settings, "hysteresis_seconds", 1)
    with patch("app.decision.circuit_breaker.time.monotonic", return_value=1000) as clock:
        for i, at in enumerate([1000, 1001, 1040, 1050, 1062]):
            clock.return_value = at
            event = authorization({"amount": 49900, "id": f"pay_load_{i}"})
            result = await send_authorization(client, event)
            assert result.status_code == 200
            if i >= 2:
                assert result.json()["action_status"] == "REVIEW_REQUIRED"
        status = await get_breaker().status()
        assert status.window_size == 2
        assert status.decisions_last_minute == 3
        clock.return_value = 1123
        assert (await get_breaker().status()).state == "CLOSED"


async def test_duplicate_json_fields_rejected_even_when_signed(client):
    body = (b'{"event":"payment.authorized","payload":{"payment":{"entity":'
            b'{"id":"pay_ambiguous","amount":100,"amount":200}}}}')
    signature = hmac.new(get_settings().razorpay_webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    with patch("app.action.action_handler.execute", return_value=("SUCCESS", {})) as gateway:
        response = await client.post("/api/v1/webhooks/razorpay", content=body,
                                     headers={"x-razorpay-signature": signature})
        assert response.status_code == 400
        gateway.assert_not_awaited()


async def test_dashboard_reads_one_ledger_snapshot(client, test_sessions):
    from app.api import dashboard

    first = authorization({"id": "pay_before", "amount": 49900})
    second = authorization({"id": "pay_during", "amount": 49900})
    await send_authorization(client, first)
    read_payments = dashboard.get_recent_payments

    async def interleave(*args, **kwargs):
        result = await read_payments(*args, **kwargs)
        assert (await send_authorization(client, second)).status_code == 200
        return result

    async with test_sessions() as session:
        # WAL permits an independent writer to commit while a reader is active.
        await session.execute(text("PRAGMA journal_mode=WAL"))
        await session.commit()
    with patch.object(dashboard, "get_recent_payments", interleave):
        snapshot = (await client.get("/api/v1/dashboard/snapshot")).json()
    assert len(snapshot["payments"]) == snapshot["stats"]["total_decisions"] == 1
    assert len(snapshot["logs"]) == 2
    current = (await client.get("/api/v1/dashboard/snapshot")).json()
    assert current["stats"]["total_decisions"] == 2


async def test_gateway_requires_explicit_opt_in_to_experimental_burst_rule(client, monkeypatch):
    monkeypatch.setitem(load_config()["razorpay"], "mock_mode", False)
    settings = load_config()["velocity_review"]
    monkeypatch.setitem(settings, "enable_gateway", False)
    base = {"amount": 49900, "currency": "INR", "status": "authorized", "email": "test@example.org"}
    with (patch("app.decision.engine.select_action", return_value=("CAPTURE", {})),
          patch("app.action.action_handler.capture_payment", return_value={"status": "captured"}) as capture):
        for i in range(6):
            response = await send_authorization(client, authorization({**base, "id": f"pay_gateway_{i}"}))
            assert response.json()["action_status"] == "SUCCESS"
        monkeypatch.setitem(settings, "enable_gateway", True)
        response = await send_authorization(client, authorization({**base, "id": "pay_gateway_next"}))
        assert response.json()["action_status"] == "REVIEW_REQUIRED"
        assert capture.await_count == 6
