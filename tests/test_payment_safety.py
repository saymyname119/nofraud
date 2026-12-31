"""Failure cases that should never result in a second provider charge."""

import asyncio
import json
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.audit.log import get_all_records, _compute_record_hash
from app.audit.models import AuditRecord, install_audit_guards
from app.config import get_settings, load_config, validate_runtime
from app.decision.circuit_breaker import get_breaker
from app.sse import SSEBroadcaster
from scripts.reconcile import reconcile
from tests.test_webhooks import authorization, send_authorization

PAYMENT = {"id": "pay_safety", "amount": 49900, "currency": "INR", "status": "authorized"}


@pytest.mark.parametrize("changed", [
    {"currency": "USD"}, {"status": "captured"}, {"captured": True}, {"amount": True},
    {"created_at": 2**50}, {"created_at": -1}, {"id": "not-a-payment"},
    {"card_id": "card_a", "card": {"id": "card_b"}}, {"card": {"last4": "12345"}},
])
async def test_reject_invalid_authorization(client, changed):
    with patch("app.action.action_handler.execute") as gateway:
        result = await send_authorization(client, authorization({**PAYMENT, **changed}))
        assert result.status_code == 400
        gateway.assert_not_awaited()


async def test_oversized_webhook(client):
    response = await client.post("/api/v1/webhooks/razorpay", content=b"x" * 1048577,
                                 headers={"x-razorpay-signature": "invalid"})
    assert response.status_code == 413


async def test_signed_replay_amount_conflict(client):
    with patch("app.action.action_handler.execute", return_value=("SUCCESS", {})) as gateway:
        await send_authorization(client, authorization(PAYMENT))
        conflict = await send_authorization(client, authorization({**PAYMENT, "amount": 49901}))
        assert conflict.status_code == 409
        gateway.assert_awaited_once()


async def test_uncommitted_intent_blocks_action_and_breaker(client, db_session):
    with (
        patch("app.payments.record_transaction", side_effect=RuntimeError("failed write")),
        patch("app.action.action_handler.execute") as gateway,
        pytest.raises(RuntimeError, match="failed write"),
    ):
        await send_authorization(client, authorization(PAYMENT))
    gateway.assert_not_awaited()
    assert await get_all_records(db_session) == []
    assert (await get_breaker().status()).window_size == 0


async def test_commit_precedes_gateway_and_does_not_hold_writer_lock(client, test_sessions):
    entered, release = asyncio.Event(), asyncio.Event()

    async def wait_for_provider(decision, payment):
        async with test_sessions() as observer:
            rows = await get_all_records(observer)
            assert [row["record_type"] for row in rows] == ["DECIDED"]
        entered.set()
        await release.wait()
        return "SUCCESS", {}

    with patch("app.action.action_handler.execute", side_effect=wait_for_provider) as gateway:
        task = asyncio.create_task(send_authorization(client, authorization(PAYMENT)))
        try:
            await asyncio.wait_for(entered.wait(), 10)
            duplicate = await asyncio.wait_for(send_authorization(client, authorization(PAYMENT)), 3)
            assert duplicate.json()["action_status"] == "PENDING"
        finally:
            release.set()
            completed = await task
        assert completed.json()["action_status"] == "SUCCESS"
        assert completed.json()["tx_id"] == duplicate.json()["tx_id"]
        gateway.assert_awaited_once()


async def test_outcome_write_failure_does_not_repeat_action(client, db_session):
    with patch("app.action.action_handler.execute", return_value=("SUCCESS", {})) as gateway:
        with patch("app.audit.log.append_action_result", side_effect=RuntimeError("write failed")):
            with pytest.raises(RuntimeError, match="write failed"):
                await send_authorization(client, authorization(PAYMENT))
        retry = await send_authorization(client, authorization(PAYMENT))
        assert retry.json()["cached"] is True
        assert retry.json()["action_status"] == "PENDING"
        gateway.assert_awaited_once()
    assert len(await get_all_records(db_session)) == 1


async def test_ambiguous_capture_reconciles_once_by_provider_read(client, db_session, monkeypatch):
    monkeypatch.setitem(load_config()["razorpay"], "mock_mode", False)
    with (
        patch("app.decision.engine.select_action", return_value=("CAPTURE", {})),
        patch("app.action.action_handler.capture_payment", side_effect=TimeoutError) as gateway,
    ):
        first = await send_authorization(client, authorization(PAYMENT))
        tx = first.json()["tx_id"]
        assert first.json()["action_status"] == "UNKNOWN"
        with patch("scripts.reconcile.get_payment", return_value={**PAYMENT, "amount": 100}):
            with pytest.raises(ValueError, match="differ"):
                await reconcile(db_session, tx)
        with patch("scripts.reconcile.get_payment", return_value={**PAYMENT, "status": "captured"}) as lookup:
            assert await reconcile(db_session, tx) == "SUCCESS"
            assert await reconcile(db_session, tx) == "No outstanding capture"
            lookup.assert_awaited_once()
        retry = await send_authorization(client, authorization(PAYMENT))
        assert retry.json()["action_status"] == "SUCCESS"
        assert retry.json()["cached"]
        gateway.assert_awaited_once()
    rows = await get_all_records(db_session)
    assert [r["record_type"] for r in rows] == ["DECIDED", "ACTION_RESULT", "RECONCILED"]
    assert all(r["hash_valid"] for r in rows)


async def test_policy_bypass_preserves_missing_score_and_shadow(client, db_session, monkeypatch):
    monkeypatch.setitem(load_config(), "shadow_mode", True)
    monkeypatch.setitem(load_config()["compliance"], "allowlisted_emails", ["known@example.test"])
    event = authorization({**PAYMENT, "email": "known@example.test"})
    with patch("app.action.action_handler.capture_payment") as capture:
        first = await send_authorization(client, event)
        retry = await send_authorization(client, event)
        assert first.json()["action_status"] == "SKIPPED"
        assert retry.json()["cached"]
        capture.assert_not_awaited()
    records = await get_all_records(db_session)
    assert records[0]["p_fraud"] is None
    assert records[0]["action"] == "PASS (shadow)"
    assert records[0]["layer_verdicts"]["intended_action"] == "CAPTURE"
    assert all(r["hash_valid"] for r in records)


async def test_sqlite_ledger_guards_and_legacy_hash_read(db_session, test_sessions):
    from datetime import datetime
    fields = dict(record_type="DECIDED", tx_id="prior", payment_id="pay_prior",
                  timestamp="2026-01-01T00:00:00Z", amount=10.0, p_fraud=0.123457,
                  action="CAPTURE", escalate=False, reasons=[], layer_verdicts={},
                  feature_vector_hash="", model_version="prior", config_hash="", shadow_mode=False,
                  previous_log_hash="0" * 64)
    record = AuditRecord(**{**fields, "timestamp": datetime(2026, 1, 1),
                           "reasons": "[]", "layer_verdicts": "{}", "p_fraud": 0.123456789},
                         record_hash=_compute_record_hash(fields))
    db_session.add(record)
    await db_session.commit()
    async with test_sessions.kw["bind"].begin() as conn:
        await install_audit_guards(conn)
    assert (await get_all_records(db_session))[0]["hash_valid"]
    for sql in ("DELETE FROM audit_log", "UPDATE audit_log SET action='HOLD'"):
        with pytest.raises(DBAPIError, match="append-only"):
            await db_session.execute(text(sql))
        await db_session.rollback()


async def test_merchant_access_includes_sse_and_docs_but_webhook_uses_its_signature(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "dashboard_password", "test-only-dashboard")
    for path in ("/", "/docs", "/openapi.json", "/api/v1/dashboard/snapshot", "/api/v1/dashboard/events"):
        assert (await client.get(path)).status_code == 401
    assert (await client.post("/api/v1/predictions", json={})).status_code == 401
    path = "/api/v1/dashboard/snapshot"
    assert (await client.get(path, auth=("merchant", "wrong"))).status_code == 401
    assert (await client.get(path, auth=("merchant", settings.dashboard_password))).status_code == 200
    assert (await send_authorization(client, authorization(PAYMENT))).status_code == 200


def test_production_rejects_placeholder_config(monkeypatch):
    monkeypatch.setattr(get_settings(), "app_env", "production")
    with pytest.raises(ValueError, match="DASHBOARD_PASSWORD"):
        validate_runtime()


async def test_sse_invalidation_is_bounded_and_releases_queue():
    stream = SSEBroadcaster()
    queue = stream.subscribe()
    for i in range(100):
        await stream.broadcast("new_payment", {"tx_id": i})
    assert queue.qsize() == queue.maxsize < 100
    messages = stream.event_generator(queue)
    latest = [await anext(messages) for _ in range(queue.qsize())][-1]
    assert json.loads(latest.split("data: ")[1]) == {"tx_id": 99}
    await messages.aclose()
    assert not stream.queues


async def test_audit_detects_malformed_and_altered_content(client, db_session):
    # This fixture builds the schema without production triggers, allowing us
    # to simulate a damaged backup even though ordinary updates are blocked.
    await send_authorization(client, authorization(PAYMENT))
    for sql in ("UPDATE audit_log SET amount=0.01 WHERE record_type='DECIDED'",
                "UPDATE audit_log SET reasons='invalid' WHERE record_type='DECIDED'"):
        await db_session.execute(text(sql))
        await db_session.commit()
        rows = (await client.get("/api/v1/dashboard/audit")).json()["logs"]
        assert rows[0]["hash_valid"] is False


async def test_redis_unavailable_uses_sql_history(db_session, monkeypatch):
    from app.scoring.history import HISTORY_5MIN
    from app.velocity import compute_velocity, record_transaction
    from redis.exceptions import ConnectionError

    base = {**PAYMENT, "card_id": "card_check", "method": "card"}
    await record_transaction(db_session, base, "first", received_at=1000)
    await db_session.commit()
    db_session.info["payment_ledger"] = True
    with patch("app.redis_history.history_cache") as cache:
        cache.return_value.pipeline.side_effect = ConnectionError("unavailable")
        result = await compute_velocity(db_session, base, received_at=1030)
        assert result[HISTORY_5MIN] == 1
        assert db_session.info["history_source"] == "sql"
