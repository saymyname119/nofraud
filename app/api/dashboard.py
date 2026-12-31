"""
app/api/dashboard.py — REST API for the internal frontend dashboard.

Provides endpoints for fetching recent payments, the audit log hash chain,
and business cost statistics. Also mounts the SSE endpoint.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.audit.log import get_all_records
from app.audit.models import AuditRecord
from app.config import get_circuit_breaker_cfg, is_razorpay_mock
from app.database import get_session
from app.decision.circuit_breaker import CircuitBreaker, get_breaker
from app.demo import demo_ledger
from app.sse import broadcaster

router = APIRouter()


def _read_json(raw: str | None, default):
    try:
        value = json.loads(raw) if raw else default
        return value if isinstance(value, type(default)) else default
    except ValueError:
        return default


@router.get("/payments")
async def get_recent_payments(
    limit: Annotated[int, Query(ge=1, le=1000)] = 50,
    session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    """Return the most recent DECIDED records."""
    outcome = aliased(AuditRecord)
    latest_status = (
        select(outcome.action_status)
        .where(outcome.tx_id == AuditRecord.tx_id, outcome.action_status.is_not(None))
        .order_by(outcome.id.desc()).limit(1).scalar_subquery()
    )
    stmt = (
        select(AuditRecord, latest_status)
        .where(AuditRecord.record_type == "DECIDED")
        .order_by(desc(AuditRecord.id))
        .limit(limit)
    )
    result = await session.execute(stmt)

    payments = []
    for r, status in result:
        payments.append({
            "id": r.id,
            "tx_id": r.tx_id,
            "payment_id": r.payment_id,
            "timestamp": r.timestamp.isoformat() + "Z",
            "action_status": status or "PENDING",
            "amount": r.amount,
            "action": r.action,
            "p_fraud": r.p_fraud if r.model_version != "n/a" else None,
            "reasons": _read_json(r.reasons, []),
            "shadow_mode": r.shadow_mode,
            "layer_verdicts": _read_json(r.layer_verdicts, {}),
        })
    return {"payments": payments}


@router.get("/audit")
async def get_audit_log(
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    """Return the most recent audit records to render the hash chain."""
    records = await get_all_records(session, limit=limit)
    fields = ("id", "record_type", "tx_id", "timestamp", "previous_log_hash", "record_hash", "hash_valid")
    return {"logs": [{field: record[field] for field in fields} for record in records]}


@router.get("/stats")
async def get_stats(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    """Summarize recorded decision counts and amounts over the last 24 hours."""
    yesterday = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
    stmt = (
        select(AuditRecord.action, func.count(), func.coalesce(func.sum(func.round(AuditRecord.amount * 100)), 0))
        .where(AuditRecord.record_type == "DECIDED")
        .where(AuditRecord.timestamp >= yesterday)
        .group_by(AuditRecord.action)
    )
    result = await session.execute(stmt)
    total_minor = 0
    held_volume = 0.0
    total_decisions = 0
    action_breakdown = {"CAPTURE": 0, "VERIFY": 0, "HOLD": 0, "PASS (shadow)": 0}

    for action, count, minor_units in result:
        total_decisions += count
        total_minor += int(minor_units)
        if action in action_breakdown:
            action_breakdown[action] = count
        if action == "HOLD":
            held_volume = int(minor_units) / 100

    return {
        "period": "24h",
        "total_volume": total_minor / 100,
        "held_volume": held_volume,
        "total_decisions": total_decisions,
        "action_breakdown": action_breakdown,
    }


async def _breaker_state(breaker: CircuitBreaker) -> dict[str, Any]:
    status = await breaker.status()
    config = get_circuit_breaker_cfg()
    return {
        "state": status.state,
        "hold_rate": round(status.hold_rate, 4),
        "opened_at": status.opened_at,
        "reason": status.reason,
        "window_size": status.window_size,
        "window_seconds": config["hold_rate_window_seconds"],
        "minimum_sample": config["minimum_sample"],
        "hold_rate_threshold": config["hold_rate_threshold"],
        "decisions_last_minute": status.decisions_last_minute,
        "max_decisions_per_minute": config.get("max_decisions_per_minute"),
    }


@router.get("/breaker")
async def get_breaker_status() -> dict[str, Any]:
    """Return the current circuit breaker state for the dashboard panel."""
    return await _breaker_state(get_breaker())


async def _snapshot(session: AsyncSession, breaker: CircuitBreaker, gateway: str) -> dict[str, Any]:
    return {
        **await get_recent_payments(session=session),
        **await get_audit_log(session=session),
        "stats": await get_stats(session=session),
        "breaker": await _breaker_state(breaker),
        "gateway": gateway,
    }


@router.get("/snapshot")
async def get_payments_snapshot(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    # The three ledger queries must observe the same committed state. SQLite's
    # legacy driver does not start a transaction for SELECT automatically.
    if session.get_bind().dialect.name == "sqlite":
        await session.execute(text("BEGIN"))
    else:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    gateway = "mock" if is_razorpay_mock() else "razorpay"
    return await _snapshot(session, get_breaker(), gateway)


@router.get("/demo")
async def get_demo_snapshot(request: Request) -> dict[str, Any]:
    """Cache the example run per server process without using the payment database."""
    state = request.app.state
    async with state.demo_lock:
        if state.demo_snapshot is None:
            async with demo_ledger() as (session, breaker):
                state.demo_snapshot = await _snapshot(session, breaker, "simulation")
        return state.demo_snapshot


@router.get("/events")
async def sse_events():
    """Server-Sent Events endpoint for real-time dashboard updates."""
    queue = broadcaster.subscribe()
    return StreamingResponse(
        broadcaster.event_generator(queue),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
