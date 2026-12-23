from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from app.audit.models import AuditRecord, DecisionCache, VelocityRecord
from app.decision.cost import select_action
from app.scoring.model import get_model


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
    for table in (AuditRecord, DecisionCache, VelocityRecord):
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
