import asyncio
import pytest
import json
from datetime import datetime, timedelta, timezone
from httpx import AsyncClient
from unittest.mock import patch
from sqlalchemy import func, select

from app.audit.models import AuditRecord, CardHistoryRecord, DecisionCache, VelocityRecord
from app.decision.circuit_breaker import CircuitBreaker
from app.main import app
from tests.test_webhooks import authorization, send_authorization, sign_payload


@pytest.mark.asyncio
async def test_dashboard_endpoints(client: AsyncClient):
    # Process a webhook first to populate records
    with patch("app.action.action_handler.capture_payment") as mock_capture:
        mock_capture.return_value = {"status": "captured"}
        payload = {
            "event": "payment.authorized",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_DASHBOARD1",
                        "amount": 250000,
                        "currency": "INR",
                        "email": "user@example.com",
                        "contact": "9876543210",
                        "method": "card",
                    }
                }
            },
        }
        headers = {"x-razorpay-signature": sign_payload(payload)}
        resp = await client.post("/api/v1/webhooks/razorpay", content=json.dumps(payload).encode(), headers=headers)
        assert resp.status_code == 200

    # Test /api/v1/dashboard/payments
    payments_resp = await client.get("/api/v1/dashboard/payments")
    assert payments_resp.status_code == 200
    payments_data = payments_resp.json()
    assert "payments" in payments_data
    assert len(payments_data["payments"]) >= 1
    assert payments_data["payments"][0]["payment_id"] == "pay_DASHBOARD1"

    # Test /api/v1/dashboard/audit
    audit_resp = await client.get("/api/v1/dashboard/audit")
    assert audit_resp.status_code == 200
    audit_data = audit_resp.json()
    assert "logs" in audit_data
    assert len(audit_data["logs"]) >= 2  # DECIDED + ACTION_RESULT
    assert all(record["hash_valid"] for record in audit_data["logs"])

    limited_audit = await client.get("/api/v1/dashboard/audit", params={"limit": 1})
    assert limited_audit.json()["logs"] == audit_data["logs"][-1:]

    # Test /api/v1/dashboard/stats
    stats_resp = await client.get("/api/v1/dashboard/stats")
    assert stats_resp.status_code == 200
    stats_data = stats_resp.json()
    assert stats_data["total_decisions"] >= 1
    assert stats_data["total_volume"] >= 2500.0


async def test_stats_report_decisions_without_using_model_scores(client, db_session):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = [
        ("HOLD", 1200.25, 0.2, now),
        ("CAPTURE", 500.00, 0.9, now),
        ("VERIFY", 600.00, 0.8, now),
        ("PASS (shadow)", 100.00, 0.95, now),
        ("HOLD", 5000.00, 0.95, now - timedelta(hours=25)),
    ]
    for index, (action, amount, score, timestamp) in enumerate(rows):
        db_session.add(AuditRecord(
            record_type="DECIDED",
            tx_id=f"fs_stats_{index}",
            action=action,
            amount=amount,
            p_fraud=score,
            timestamp=timestamp,
            previous_log_hash="fixture",
            record_hash="fixture",
        ))
    await db_session.commit()

    response = await client.get("/api/v1/dashboard/stats")
    assert response.status_code == 200
    assert response.json() == {
        "period": "24h",
        "total_decisions": 4,
        "total_volume": 2400.25,
        "held_volume": 1200.25,
        "action_breakdown": {"CAPTURE": 1, "VERIFY": 1, "HOLD": 1, "PASS (shadow)": 1},
    }


async def test_demo_and_payments_use_independent_ledgers(client, db_session, monkeypatch):
    breaker = CircuitBreaker()
    monkeypatch.setattr(app.state, "demo_snapshot", None)
    monkeypatch.setattr("app.api.dashboard.get_breaker", lambda: breaker)
    monkeypatch.setattr("app.decision.engine.get_breaker", lambda: breaker)
    monkeypatch.setattr("app.api.dashboard.is_razorpay_mock", lambda: False)
    demo_url = "/api/v1/dashboard/demo"
    payments_url = "/api/v1/dashboard/snapshot"
    empty = (await client.get(payments_url)).json()
    assert empty["gateway"] == "razorpay"
    assert empty["stats"]["total_volume"] == 0

    with patch("app.action.action_handler.execute", return_value=("SUCCESS", {"mock": True})) as gateway:
        first, second = await asyncio.gather(client.get(demo_url), client.get(demo_url))
        assert first.status_code == second.status_code == 200
        demo = first.json()
        assert demo == second.json()
        assert demo["gateway"] == "simulation"
        assert demo["stats"]["total_volume"] == 285499
        assert len(demo["payments"]) == demo["stats"]["total_decisions"] == 5
        assert len(demo["logs"]) == 10 and all(record["hash_valid"] for record in demo["logs"])
        assert (await client.get(payments_url)).json() == empty
        assert (await breaker.status()).window_size == 0
        gateway.assert_not_called()
        for table in (AuditRecord, CardHistoryRecord, DecisionCache, VelocityRecord):
            assert await db_session.scalar(select(func.count()).select_from(table)) == 0

        event = authorization({"id": "pay_real_ledger", "amount": 159900, "method": "card"})
        assert (await send_authorization(client, event)).status_code == 200
        gateway.assert_awaited_once()

    payments = (await client.get(payments_url)).json()
    assert payments["stats"]["total_volume"] == 1599
    assert [record["payment_id"] for record in payments["payments"]] == ["pay_real_ledger"]
    assert len(payments["logs"]) == 2 and all(record["hash_valid"] for record in payments["logs"])
    assert (await client.get(demo_url)).json() == demo
