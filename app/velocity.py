"""Prior customer activity and same-card, same-currency model features.

Email identifiers use a keyed digest. Existing ledgers may also contain older
normalized plaintext addresses. Last-four counters support the historical
feature schema only. The current model and review rule use stable card IDs.
"""
from __future__ import annotations

import hmac
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.models import CardHistoryRecord, VelocityRecord
from app.config import get_settings
from app.redis_history import read_counts
from app.scoring.features import payment_email
from app.scoring.history import HISTORY_5MIN, HISTORY_1HR, HISTORY_24HR, HISTORY_WINDOWS, card_history_features


def _email_key(email: str) -> str:
    settings = get_settings()
    secret = settings.history_secret or settings.razorpay_webhook_secret
    digest = hmac.digest(secret.encode(), b"velocity-email:" + email.encode(), "sha256")
    return "hmac:" + digest.hex()


def _event_time(payment: dict[str, Any], received_at: int | None) -> tuple[datetime, bool]:
    """Use UTC event time when provided, otherwise the observation time."""
    observed = (datetime.now(timezone.utc) if received_at is None
                else datetime.fromtimestamp(received_at, timezone.utc))
    created = payment.get("created_at")
    if type(created) is int and 0 < created <= observed.timestamp():
        return datetime.fromtimestamp(created, timezone.utc).replace(tzinfo=None), True
    return observed.replace(tzinfo=None), False


def _card_history_key(payment: dict[str, Any], received_at: int) -> tuple[str, str, int] | None:
    if (payment.get("method") or "").lower() != "card":
        return None
    card_id = payment.get("card_id") or (payment.get("card") or {}).get("id")
    if not isinstance(card_id, str) or not card_id.startswith("card_") or not 5 < len(card_id) <= 128:
        return None
    currency = payment.get("currency") or "INR"
    if not isinstance(currency, str) or len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        return None
    created_at = payment.get("created_at")
    occurred_at = created_at if type(created_at) is int and 0 < created_at <= received_at else received_at
    return card_id, currency.upper(), occurred_at


async def _card_history(
    session: AsyncSession, payment: dict[str, Any], received_at: int
) -> dict[str, float]:
    key = _card_history_key(payment, received_at)
    if key is None:
        return {}

    card_id, currency, occurred_at = key
    timestamp = CardHistoryRecord.occurred_at
    prior = (
        CardHistoryRecord.card_id == card_id,
        CardHistoryRecord.currency == currency,
        timestamp >= occurred_at - HISTORY_WINDOWS[HISTORY_24HR],
        timestamp <= occurred_at,
    )
    counts = None
    if session.info.get("payment_ledger"):
        counts = await read_counts(card_id, currency, occurred_at)
    # Same-second authorizations are ordered by the serialized writer for
    # review only. All model features still exclude the candidate timestamp.
    earlier = timestamp < occurred_at
    result = await session.execute(
        select(
            func.count().filter(earlier, timestamp >= occurred_at - HISTORY_WINDOWS[HISTORY_5MIN]),
            func.count().filter(earlier, timestamp >= occurred_at - HISTORY_WINDOWS[HISTORY_1HR]),
            func.count().filter(earlier),
            func.avg(CardHistoryRecord.amount_minor).filter(earlier),
            func.count().filter(timestamp == occurred_at),
        ).where(*prior)
    )
    count_5m, count_1h, count_24h, average, tied = result.one()
    sql_counts = (count_5m, count_1h, count_24h)
    # A matching day total cannot establish that shorter windows are correct.
    session.info["history_source"] = "redis" if counts == sql_counts else "sql"
    verified_counts = counts if counts == sql_counts else sql_counts
    features = card_history_features(verified_counts, int(payment["amount"]), average)
    if tied:
        features["review_card_5min"] = count_5m + tied
    return features


async def compute_velocity(
    session: AsyncSession,
    payment: dict[str, Any],
    *,
    received_at: int | None = None,
) -> dict[str, float]:
    """Read previous observations before inserting the candidate authorization."""
    email = payment_email(payment)
    last4 = (payment.get("card") or {}).get("last4")
    amount = int(payment["amount"]) / 100.0
    now, has_event_time = _event_time(payment, received_at)
    five_minutes = now - timedelta(minutes=5)
    one_hour = now - timedelta(hours=1)
    one_day = now - timedelta(days=1)
    timestamp = VelocityRecord.timestamp
    # Timestamped events require strict ordering. For receipt-only events the
    # single writer establishes the order of payments received the same second.
    previous = timestamp < now if has_event_time else timestamp <= now
    velocity = {
        "count_tx_5min": 0.0,
        "count_tx_1hr": 0.0,
        "count_tx_24hr": 0.0,
        "count_card_5min": 0.0,
        "count_card_1hr": 0.0,
        "amount_vs_avg": 1.0,
        "unique_emails_card": 0.0,
        "unique_cards_email": 0.0,
        "days_since_last": -1.0,
        "days_since_first": -1.0,
    }
    if email:
        # Keep tied observations out of the model and legacy features.
        result = await session.execute(
            select(
                func.count().filter(previous, timestamp >= five_minutes),
                func.count().filter(previous, timestamp >= one_hour),
                func.count().filter(previous, timestamp >= one_day),
                func.avg(VelocityRecord.amount).filter(previous),
                func.count(func.distinct(VelocityRecord.card_last4)).filter(previous, timestamp >= one_day),
                func.min(timestamp).filter(previous),
                func.max(timestamp).filter(previous),
                func.count().filter(timestamp == now),
            ).where(VelocityRecord.email.in_((_email_key(email), email)), timestamp <= now)
        )
        count_5m, count_1h, count_24h, average, cards, first, last, tied = result.one()
        velocity.update(
            count_tx_5min=count_5m,
            count_tx_1hr=count_1h,
            count_tx_24hr=count_24h,
            amount_vs_avg=amount / average if average and average > 0 else 1.0,
            unique_cards_email=cards,
            days_since_first=(now - first).total_seconds() / 86400 if first else -1.0,
            days_since_last=(now - last).total_seconds() / 86400 if last else -1.0,
        )

        if has_event_time and tied:
            velocity["review_email_5min"] = count_5m + tied

    if last4:
        result = await session.execute(
            select(
                func.count().filter(timestamp >= five_minutes),
                func.count().filter(timestamp >= one_hour),
                func.count(func.distinct(VelocityRecord.email)),
            ).where(VelocityRecord.card_last4 == last4, previous, timestamp >= one_day)
        )
        count_5m, count_1h, emails = result.one()
        velocity.update(count_card_5min=count_5m, count_card_1hr=count_1h, unique_emails_card=emails)

    history_time = received_at if received_at is not None else int(now.replace(tzinfo=timezone.utc).timestamp())
    velocity.update(await _card_history(session, payment, history_time))
    return velocity


async def record_transaction(
    session: AsyncSession,
    payment: dict[str, Any],
    tx_id: str,
    *,
    received_at: int | None = None,
) -> None:
    """Store activity after scoring, in the same transaction as the decision."""
    email = payment_email(payment)
    card = payment.get("card") or {}
    occurred, _ = _event_time(payment, received_at)
    session.add(VelocityRecord(
        email=_email_key(email) if email else None,
        card_last4=card.get("last4") or None,
        amount=int(payment["amount"]) / 100.0,
        tx_id=tx_id,
        timestamp=occurred,
    ))
    history_time = received_at if received_at is not None else int(occurred.replace(tzinfo=timezone.utc).timestamp())
    key = _card_history_key(payment, history_time)
    if key is not None:
        card_id, currency, occurred_at = key
        session.add(CardHistoryRecord(
            tx_id=tx_id, card_id=card_id, currency=currency,
            occurred_at=occurred_at, amount_minor=int(payment["amount"]),
        ))
    await session.flush()
