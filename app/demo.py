"""Run a fixed set of example payments in a disposable, gateway-free ledger."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.audit.models import Base
from app.decision.circuit_breaker import CircuitBreaker
from app.decision.engine import DecisionResult
from app.payments import process_authorization


def demo_payments(now: int) -> list[dict]:
    cases = (
        ("regular", 49_900, "regular", "visa", "debit", 600),
        ("high_value", 4_500_000, "high_value", "mastercard", "credit", 240),
        ("burst_1", 8_000_000, "burst", "visa", "credit", 90),
        ("burst_2", 8_000_000, "burst", "visa", "credit", 60),
        ("burst_3", 8_000_000, "burst", "visa", "credit", 30),
    )
    return [
        {
            "id": f"demo_{name}",
            "amount": amount,
            "created_at": now - age,
            "currency": "INR",
            "method": "card",
            "email": f"{customer}@example.test",
            "user_agent": "Android",
            "card_id": f"card_demo_{customer}",
            "card": {"network": network, "type": card_type},
        }
        for name, amount, customer, network, card_type, age in cases
    ]


async def simulate_action(decision: DecisionResult, _payment: dict) -> tuple[str, dict]:
    action = decision.effective_action
    status = {"PASS (shadow)": "SKIPPED", "VERIFY": "REVIEW_REQUIRED"}.get(action, "SUCCESS")
    return status, {"mock": True, "action": action}


@asynccontextmanager
async def demo_ledger() -> AsyncIterator[tuple[AsyncSession, CircuitBreaker]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with AsyncSession(engine, expire_on_commit=False) as session:
            breaker = CircuitBreaker()
            now = int(datetime.now(timezone.utc).timestamp())
            for payment in demo_payments(now):
                await process_authorization(
                    session, payment, received_at=now, execute_action=simulate_action, breaker=breaker, simulated=True,
                )
            yield session, breaker
    finally:
        await engine.dispose()
