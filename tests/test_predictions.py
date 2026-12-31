from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from app.audit.models import AuditRecord, CardHistoryRecord, DecisionCache, VelocityRecord
from app.decision.cost import select_action
from app.scoring.model import get_model
from app.scoring.history import HISTORY_5MIN, HISTORY_1HR, HISTORY_24HR, HISTORY_RATIO
from app.scoring.pipeline import score_payment
from app.velocity import compute_velocity, record_transaction


async def test_prediction_uses_bundled_model_without_payment_side_effects(client, db_session):
    with patch("app.action.action_handler.execute") as execute:
        response = await client.post("/api/v1/predictions", json={
            "amount_inr": "499.25",
            "method": "card",
            "card_type": "debit",
            "card_network": "visa",
            "email_domain": "example.com",
            "device": "Android",
        })
    assert response.status_code == 200
    result = response.json()
    assert 0 <= result["p_fraud"] <= 1
    assert result["reasons"]
    assert result["model_version"] == get_model().version
    assert result["suggested_action"] == select_action(result["p_fraud"], 499.25)[0]
    execute.assert_not_called()
    for table in (AuditRecord, CardHistoryRecord, DecisionCache, VelocityRecord):
        assert await db_session.scalar(select(func.count()).select_from(table)) == 0


@pytest.mark.parametrize("method", ["card", "upi"])
async def test_history_comparison_keeps_payment_fixed(client, db_session, method):
    instant = datetime(2026, 8, 25, 12, tzinfo=timezone.utc)
    with (
        patch("app.api.predictions.datetime", wraps=datetime) as clock,
        patch("app.api.predictions.score_payment", wraps=score_payment) as scorer,
        patch("app.action.action_handler.execute") as execute,
    ):
        clock.now.return_value = instant
        response = await client.post("/api/v1/predictions/compare", json={
            "amount_inr": "499.25", "method": method, "device": "Android",
            "card_network": "visa", "card_type": "debit",
        })

    assert response.status_code == 200
    results = response.json()
    assert [result["name"] for result in results] == ["No history", "Steady customer", "Recent payment burst"]
    assert [result["past_payments"] for result in results] == [0, 4, 6]
    assert [result["payments_last_five_minutes"] for result in results] == [0, 0, 6]
    assert [result["average_payment_inr"] for result in results[:2]] == [None, 608.75]

    payments = [call.args[0] for call in scorer.await_args_list]
    assert len(payments) == 3
    assert all(payment == payments[0] for payment in payments)
    assert payments[0]["amount"] == 49925
    assert all(call.kwargs["scored_at"] == instant for call in scorer.await_args_list)
    empty, steady, burst = [call.args[1] for call in scorer.await_args_list]
    assert empty == {}
    assert steady["amount_vs_avg"] == pytest.approx(499.25 / 608.75)
    assert burst["count_tx_5min"] == 6
    assert burst["count_card_5min"] == (6 if method == "card" else 0)
    for result in results:
        assert 0 <= result["prediction"]["p_fraud"] <= 1
        assert result["prediction"]["model_version"] == get_model().version
    predictions = [result["prediction"] for result in results]
    scores = [prediction["p_fraud"] for prediction in predictions]
    if method == "card":
        assert steady[HISTORY_24HR] == 1
        assert steady[HISTORY_RATIO] == pytest.approx(499.25 / 620)
        assert burst[HISTORY_5MIN] == 6
        assert len(set(scores)) == 3
        assert predictions[-1]["suggested_action"] in {"VERIFY", "HOLD"}
    else:
        assert HISTORY_24HR not in steady
        assert len(set(scores)) == 1
        assert predictions[-1]["velocity_review_applied"] is True
        assert predictions[-1]["suggested_action"] == "VERIFY"

    execute.assert_not_called()
    for table in (AuditRecord, CardHistoryRecord, DecisionCache, VelocityRecord):
        assert await db_session.scalar(select(func.count()).select_from(table)) == 0


async def test_custom_history_scores_submitted_payments_without_side_effects(client, db_session):
    instant = datetime(2026, 8, 25, 12, tzinfo=timezone.utc)
    local = timezone(timedelta(hours=5, minutes=30))
    amounts = [420.50, 500, 475, 580, 540, 460]
    history = [
        {"amount_inr": str(amount), "paid_at": (instant - timedelta(seconds=age)).astimezone(local).isoformat()}
        for amount, age in zip(amounts, [20, 60, 110, 150, 220, 300], strict=True)
    ]
    history.append({"amount_inr": "50000", "paid_at": (instant - timedelta(days=2)).isoformat()})
    with (
        patch("app.api.predictions.datetime", wraps=datetime) as clock,
        patch("app.api.predictions.score_payment", wraps=score_payment) as scorer,
        patch("app.action.action_handler.execute") as execute,
    ):
        clock.now.return_value = instant
        response = await client.post("/api/v1/predictions/compare/custom", json={
            "payment": {
                "amount_inr": "499.25", "method": "card", "device": "Android",
                "card_network": "visa", "card_type": "debit",
            },
            "history": history,
        })

    assert response.status_code == 200
    without, with_history = response.json()
    assert without["name"] == "Without history"
    assert with_history["name"] == "With your history"
    assert without["past_payments"] == 0
    assert with_history["past_payments"] == 7
    assert with_history["payments_last_five_minutes"] == 6
    assert without["prediction"]["p_fraud"] != with_history["prediction"]["p_fraud"]
    baseline, custom = scorer.await_args_list
    assert baseline.args[0] == custom.args[0]
    assert baseline.kwargs["scored_at"] == custom.kwargs["scored_at"] == instant
    assert baseline.args[1] == {}
    assert all(custom.args[1][column] == 6 for column in (HISTORY_5MIN, HISTORY_1HR, HISTORY_24HR))
    assert custom.args[1][HISTORY_RATIO] == pytest.approx(499.25 / (sum(amounts) / 6))
    execute.assert_not_called()
    for table in (AuditRecord, CardHistoryRecord, DecisionCache, VelocityRecord):
        assert await db_session.scalar(select(func.count()).select_from(table)) == 0


@pytest.mark.parametrize(
    ("method", "history"),
    [
        ("card", []),
        ("card", [{"amount_inr": "80", "paid_at": "2026-08-25T12:00:00Z"}]),
        ("card", [{"amount_inr": "80", "paid_at": "2026-08-25T12:01:00Z"}]),
        ("card", [{"amount_inr": "80", "paid_at": "2026-08-25T11:59:00"}]),
        ("card", [{"amount_inr": "80.001", "paid_at": "2026-08-25T11:59:00Z"}]),
        ("card", [{"amount_inr": "80", "paid_at": "2026-08-25T11:59:00Z"}] * 51),
        ("upi", [{"amount_inr": "80", "paid_at": "2026-08-25T11:59:00Z"}]),
    ],
)
async def test_custom_history_rejects_invalid_rows_before_scoring(client, method, history):
    with (
        patch("app.api.predictions.datetime", wraps=datetime) as clock,
        patch("app.api.predictions.score_payment") as scorer,
    ):
        clock.now.return_value = datetime(2026, 8, 25, 12, tzinfo=timezone.utc)
        response = await client.post("/api/v1/predictions/compare/custom", json={
            "payment": {"amount_inr": "499", "method": method},
            "history": history,
        })
    assert response.status_code == 422
    scorer.assert_not_called()


@pytest.mark.parametrize(
    "overrides",
    [
        {"amount_inr": "0"},
        {"amount_inr": "10.005"},
        {"amount_inr": "NaN"},
        {"amount_inr": "Infinity"},
        {"amount_inr": "10000000000.00"},
        {"amount_inr": True},
        {"method": "unsupported"},
        {"email_domain": "someone@example.com"},
        {"email_domain": "example..com"},
        {"customer_name": "unexpected"},
    ],
)
async def test_prediction_rejects_invalid_inputs(client, overrides):
    response = await client.post(
        "/api/v1/predictions", json={"amount_inr": "499", "method": "upi", **overrides}
    )
    assert response.status_code == 422


async def test_custom_preview_matches_ledger_at_each_history_boundary(client, db_session):
    instant = datetime(2026, 8, 25, 12, tzinfo=timezone.utc)
    now = int(instant.timestamp())
    current = {
        "amount": 49925, "method": "card", "currency": "INR", "card_id": "card_acme",
        "card": {"network": "visa", "type": "debit", "last4": "1234"},
        "created_at": now, "email": "test@example.com",
    }
    history = []
    for index, age in enumerate((86401, 86400, 3601, 3600, 301, 300, 1)):
        previous = {**current, "amount": 50000 + index, "created_at": now - age}
        await record_transaction(db_session, previous, f"payment_{index}", received_at=now)
        history.append({
            "paid_at": (instant - timedelta(seconds=age)).isoformat(),
            "amount_inr": f"{previous['amount'] / 100:.2f}",
        })
    velocity = await compute_velocity(db_session, current, received_at=now)
    score = await score_payment(current, velocity, scored_at=instant)
    with (
        patch("app.api.predictions.datetime", wraps=datetime) as clock,
        patch("app.api.predictions.score_payment", wraps=score_payment) as scorer,
    ):
        clock.now.return_value = instant
        response = await client.post("/api/v1/predictions/compare/custom", json={
            "payment": {
                "amount_inr": "499.25", "method": "card",
                "card_network": "visa", "card_type": "debit", "email_domain": "example.com",
            },
            "history": history,
        })
    assert response.status_code == 200
    preview = scorer.await_args_list[-1].args[1]
    assert preview == pytest.approx(velocity)
    assert response.json()[1]["prediction"]["p_fraud"] == pytest.approx(score.p)
