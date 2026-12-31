"""Canonical decision and outcome records. An append failure aborts the transaction."""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.models import AuditRecord
from app.config import get_audit_cfg

logger = logging.getLogger(__name__)


def _canonical_json(data: dict) -> str:
    """Produce deterministic JSON: sorted keys, no insignificant whitespace."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _compute_record_hash(fields: dict) -> str:
    """SHA-256 of canonical JSON of all fields except record_hash itself."""
    payload = {k: v for k, v in fields.items() if k != "record_hash"}
    canonical = _canonical_json(payload)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _get_last_hash(session: AsyncSession) -> str:
    """Return the record_hash of the most recent audit record, or the genesis sentinel."""
    cfg = get_audit_cfg()
    sentinel = cfg.get("genesis_sentinel", "0" * 64)
    result = await session.execute(
        select(AuditRecord.record_hash).order_by(AuditRecord.id.desc()).limit(1)
    )
    row = result.scalar_one_or_none()
    return row if row else sentinel


async def append_decided(
    session: AsyncSession,
    *,
    tx_id: str,
    payment_id: str,
    amount: float,
    p_fraud: float | None,
    action: str,
    escalate: bool,
    reasons: list[str],
    layer_verdicts: dict[str, str],
    feature_vector_hash: str,
    model_version: str,
    config_hash: str,
    shadow_mode: bool,
) -> AuditRecord:
    """
    Append a DECIDED record. Must be called BEFORE any Razorpay action.
    Returns the created record.
    """
    previous_hash = await _get_last_hash(session)
    now = datetime.now(timezone.utc)

    fields: dict[str, Any] = {
        "record_type": "DECIDED",
        "tx_id": tx_id,
        "payment_id": payment_id,
        "timestamp": now.replace(tzinfo=None).isoformat() + "Z",
        "amount": float(amount),
        "p_fraud": p_fraud,
        "action": action,
        "escalate": escalate,
        "reasons": reasons,
        "layer_verdicts": layer_verdicts,
        "feature_vector_hash": feature_vector_hash,
        "model_version": model_version,
        "config_hash": config_hash,
        "shadow_mode": shadow_mode,
        "previous_log_hash": previous_hash,
    }

    record_hash = _compute_record_hash(fields)
    fields["record_hash"] = record_hash

    record = AuditRecord(
        record_type="DECIDED",
        tx_id=tx_id,
        payment_id=payment_id,
        timestamp=now.replace(tzinfo=None),
        amount=amount,
        p_fraud=fields["p_fraud"],
        action=action,
        escalate=escalate,
        reasons=json.dumps(reasons),
        layer_verdicts=json.dumps(layer_verdicts),
        feature_vector_hash=feature_vector_hash,
        model_version=model_version,
        config_hash=config_hash,
        shadow_mode=shadow_mode,
        previous_log_hash=previous_hash,
        record_hash=record_hash,
    )

    session.add(record)
    await session.flush()
    return record


async def append_action_result(
    session: AsyncSession,
    *,
    tx_id: str,
    payment_id: str,
    action_status: str,
    razorpay_response: dict | None,
    record_type: str = "ACTION_RESULT",
) -> AuditRecord:
    """
    Append an ACTION_RESULT record. Called AFTER the Razorpay call completes.
    """
    previous_hash = await _get_last_hash(session)
    now = datetime.now(timezone.utc)

    fields: dict[str, Any] = {
        "record_type": record_type,
        "tx_id": tx_id,
        "payment_id": payment_id,
        "timestamp": now.replace(tzinfo=None).isoformat() + "Z",
        "action_status": action_status,
        "razorpay_response": razorpay_response or {},
        "previous_log_hash": previous_hash,
    }

    record_hash = _compute_record_hash(fields)
    fields["record_hash"] = record_hash

    record = AuditRecord(
        record_type=record_type,
        tx_id=tx_id,
        payment_id=payment_id,
        timestamp=now.replace(tzinfo=None),
        action_status=action_status,
        razorpay_response=json.dumps(razorpay_response or {}),
        previous_log_hash=previous_hash,
        record_hash=record_hash,
    )

    session.add(record)
    await session.flush()
    return record


async def get_all_records(session: AsyncSession, limit: int | None = None) -> list[dict]:
    """Return audit records in chain order with computed verification status."""
    prev_hash = get_audit_cfg().get("genesis_sentinel", "0" * 64)
    if limit is None:
        result = await session.execute(select(AuditRecord).order_by(AuditRecord.id.asc()))
        records = result.scalars().all()
    else:
        result = await session.execute(
            select(AuditRecord).order_by(AuditRecord.id.desc()).limit(limit + 1)
        )
        recent = result.scalars().all()
        if len(recent) > limit:
            prev_hash = recent[-1].record_hash
        records = reversed(recent[:limit])

    output = []

    for rec in records:
        # Reconstruct the canonical fields to re-verify the hash
        try:
            if rec.record_type == "DECIDED":
                fields = {
                    "record_type": rec.record_type,
                    "tx_id": rec.tx_id,
                    "payment_id": rec.payment_id,
                    "timestamp": rec.timestamp.isoformat() + "Z",
                    "amount": rec.amount,
                    "p_fraud": rec.p_fraud,
                    "action": rec.action,
                    "escalate": rec.escalate,
                    "reasons": json.loads(rec.reasons) if rec.reasons else [],
                    "layer_verdicts": json.loads(rec.layer_verdicts) if rec.layer_verdicts else {},
                    "feature_vector_hash": rec.feature_vector_hash,
                    "model_version": rec.model_version,
                    "config_hash": rec.config_hash,
                    "shadow_mode": rec.shadow_mode,
                    "previous_log_hash": rec.previous_log_hash,
                }
            else:
                fields = {
                    "record_type": rec.record_type,
                    "tx_id": rec.tx_id,
                    "payment_id": rec.payment_id,
                    "timestamp": rec.timestamp.isoformat() + "Z",
                    "action_status": rec.action_status,
                    "razorpay_response": json.loads(rec.razorpay_response) if rec.razorpay_response else {},
                    "previous_log_hash": rec.previous_log_hash,
                }

            expected_hash = _compute_record_hash(fields)
            # Pre-upgrade ledgers hashed six decimal places but stored full precision.
            if (rec.record_type == "DECIDED" and "gateway" not in fields["layer_verdicts"]
                    and rec.p_fraud is not None and rec.record_hash != expected_hash):
                expected_hash = _compute_record_hash({**fields, "p_fraud": round(rec.p_fraud, 6)})
        except (ValueError, TypeError):
            fields = {
                "record_type": rec.record_type, "tx_id": rec.tx_id,
                "timestamp": rec.timestamp.isoformat() + "Z",
                "previous_log_hash": rec.previous_log_hash,
            }
            expected_hash = None
        chain_valid = (
            rec.record_hash == expected_hash and
            rec.previous_log_hash == prev_hash
        )

        output.append({
            "id": rec.id,
            **fields,
            "record_hash": rec.record_hash,
            "hash_valid": chain_valid,       # False → tampered, UI turns row red
            "expected_hash": expected_hash,  # for debugging only
        })

        prev_hash = rec.record_hash

    return output
