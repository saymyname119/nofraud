"""Inspect pending capture intents, or reconcile one using a provider read."""

import argparse
import asyncio
import json
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.action.razorpay_client import get_payment
from app.audit.log import append_action_result
from app.audit.models import AuditRecord
from app.config import is_razorpay_mock, validate_runtime
from app.database import begin_payment_write, close_db, get_session_factory


async def unresolved(session: AsyncSession, tx_id: str | None = None):
    outcome = aliased(AuditRecord)
    status = (
        select(outcome.action_status)
        .where(outcome.tx_id == AuditRecord.tx_id, outcome.action_status.is_not(None))
        .order_by(outcome.id.desc()).limit(1).scalar_subquery()
    )
    stmt = select(AuditRecord, status).where(
        AuditRecord.record_type == "DECIDED",
        AuditRecord.action == "CAPTURE",
        AuditRecord.shadow_mode.is_(False),
        status.is_(None) | (status == "UNKNOWN"),
    )
    if tx_id:
        stmt = stmt.where(AuditRecord.tx_id == tx_id)
    return (await session.execute(stmt.order_by(AuditRecord.id))).all()


async def reconcile(session: AsyncSession, tx_id: str) -> str:
    """Confirm a terminal capture using the original ID, currency and amount."""
    if is_razorpay_mock():
        raise ValueError("Use the original gateway account to reconcile captures")
    rows = await unresolved(session, tx_id)
    if not rows:
        return "No outstanding capture"
    decision, _ = rows[0]
    if json.loads(decision.layer_verdicts or "{}").get("gateway") != "razorpay":
        raise ValueError("This decision has no verified Razorpay gateway provenance")
    payment_id, amount = decision.payment_id, round(decision.amount * 100)
    if not re.fullmatch(r"pay_[a-zA-Z0-9_-]+", payment_id or ""):
        raise ValueError("Invalid stored provider ID")
    await session.commit()
    remote = await get_payment(payment_id)
    if (remote.get("id") != payment_id or remote.get("amount") != amount
            or remote.get("currency") != "INR"):
        raise ValueError("Provider details differ from the recorded payment")
    state = remote.get("status")
    if state not in {"captured", "failed"}:
        return "Provider outcome requires manual review"

    await begin_payment_write(session)
    # Another operator or the original webhook may have completed while we read.
    if not await unresolved(session, tx_id):
        await session.rollback()
        return "No outstanding capture"
    status = "SUCCESS" if state == "captured" else "FAILED"
    await append_action_result(session, tx_id=tx_id, payment_id=payment_id, action_status=status,
                               razorpay_response={"status": state, "source": "payment_lookup"},
                               record_type="RECONCILED")
    await session.commit()
    return status


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tx-id", help="Confirm this outstanding capture using a gateway lookup")
    args = parser.parse_args()
    validate_runtime()
    try:
        async with get_session_factory()() as session:
            if args.tx_id:
                print(await reconcile(session, args.tx_id))
            else:
                for record, status in await unresolved(session):
                    print(json.dumps({"tx_id": record.tx_id, "recorded": record.timestamp.isoformat() + "Z",
                                      "status": status or "PENDING"}))
    finally:
        await close_db()


if __name__ == "__main__":
    asyncio.run(main())
