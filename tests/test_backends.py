"""Opt-in end-to-end test against a private PostgreSQL schema and Redis keys."""

import asyncio
import os
import time
from uuid import uuid4
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app import database
from app.audit.log import get_all_records
from app.config import get_settings
from app.main import create_app
from app.redis_history import history_cache, _key
from app.scoring.history import HISTORY_5MIN
from app.velocity import compute_velocity
from tests.test_webhooks import authorization, send_authorization

POSTGRES = os.getenv("NOFRAUD_TEST_POSTGRES")
REDIS = os.getenv("NOFRAUD_TEST_REDIS")


@pytest.mark.skipif(not (POSTGRES and REDIS), reason="Set NOFRAUD_TEST_POSTGRES and NOFRAUD_TEST_REDIS")
async def test_postgres_redis_authorizations(monkeypatch):
    schema = "nofraud_test_" + uuid4().hex
    card_id = "card_" + uuid4().hex
    settings = get_settings()
    monkeypatch.setattr(settings, "database_url", POSTGRES)
    monkeypatch.setattr(settings, "redis_url", REDIS)
    history_cache.cache_clear()
    cache = history_cache()
    engine = create_async_engine(POSTGRES, connect_args={"server_settings": {"search_path": schema}})
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setattr(database, "_session_factory", factory)
    app = create_app()
    now = int(time.time()) - 1
    base = {"method": "card", "card_id": card_id, "amount": 49900, "currency": "INR"}
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        await database.init_db()
        await database.init_db()
        await cache.ping()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            with patch("app.action.action_handler.execute", return_value=("SUCCESS", {})) as gateway:
                first = authorization({**base, "id": "pay_first", "created_at": now - 60})
                deliveries = await asyncio.gather(*(send_authorization(client, first) for _ in range(8)))
                assert all(response.status_code == 200 for response in deliveries)
                assert len({response.json()["tx_id"] for response in deliveries}) == 1
                assert gateway.await_count == 1
                assert await cache.zcard(_key(card_id, "INR")) == 1

                followups = [
                    authorization({**base, "id": f"pay_{i}", "created_at": now})
                    for i in range(4)
                ]
                for event in followups:
                    assert (await send_authorization(client, event)).status_code == 200
                assert gateway.await_count == 5

            snapshot = (await client.get("/api/v1/dashboard/snapshot")).json()
            assert snapshot["stats"]["total_decisions"] == 5
            assert snapshot["stats"]["total_volume"] == 2495
            assert snapshot["payments"][0]["layer_verdicts"]["history_source"] == "redis"
            assert len(snapshot["logs"]) == 10
            assert all(record["hash_valid"] for record in snapshot["logs"])

        async with factory() as session:
            session.info["payment_ledger"] = True
            score_at = {**base, "created_at": now + 1}
            cached = await compute_velocity(session, score_at, received_at=now + 1)
            assert cached[HISTORY_5MIN] == 5
            assert session.info["history_source"] == "redis"
            await cache.delete(_key(card_id, "INR"))
            rebuilt = await compute_velocity(session, score_at, received_at=now + 1)
            assert session.info["history_source"] == "sql"
            assert rebuilt == cached
            assert all(record["hash_valid"] for record in await get_all_records(session))
            with pytest.raises(DBAPIError, match="append-only"):
                await session.execute(text("DELETE FROM audit_log"))
            await session.rollback()
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await engine.dispose()
        await cache.aclose()
        history_cache.cache_clear()
