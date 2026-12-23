from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from app.audit.models import AuditRecord, CardHistoryRecord, DecisionCache, VelocityRecord
from app.decision.cost import select_action
from app.scoring.model import get_model
from app.scoring.history import HISTORY_5MIN, HISTORY_24HR, HISTORY_RATIO
from app.scoring.pipeline import score_payment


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


@pytest.mark.parametrize(
    "overrides",
    [
        {"amount_inr": "0"},
        {"amount_inr": "10.005"},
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
