"""Exercise the real HTTP adapter with a local HTTPX transport double."""

import json
from unittest.mock import patch

import httpx
import pytest

from app.config import get_settings, load_config
from tests.test_webhooks import authorization, send_authorization


@pytest.mark.parametrize(("outcome", "expected"), [
    ("captured", "SUCCESS"), ("wrong_amount", "UNKNOWN"), ("timeout", "UNKNOWN"),
    ("gateway_error", "UNKNOWN"), ("failed", "FAILED"),
])
async def test_capture_transport(client, monkeypatch, outcome, expected):
    calls = []

    def provider(request):
        calls.append(request)
        assert request.method == "POST"
        assert str(request.url) == "https://api.razorpay.com/v1/payments/pay_provider/capture"
        assert json.loads(request.content) == {"amount": 50025, "currency": "INR"}
        if outcome == "timeout":
            raise httpx.ReadTimeout("lost response")
        if outcome == "gateway_error":
            return httpx.Response(500)
        return httpx.Response(200, json={
            "id": "pay_provider", "currency": "INR", "status": "failed" if outcome == "failed" else "captured",
            "amount": 50026 if outcome == "wrong_amount" else 50025, "email": "private@example.test",
        })

    real_client = httpx.AsyncClient
    monkeypatch.setitem(load_config()["razorpay"], "mock_mode", False)
    monkeypatch.setattr(get_settings(), "razorpay_key_id", "rzp_test_fixture")
    monkeypatch.setattr(get_settings(), "razorpay_key_secret", "fixture")
    with (
        patch("app.action.razorpay_client.httpx.AsyncClient",
              side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(provider), **kwargs)),
        patch("app.decision.engine.select_action", return_value=("CAPTURE", {})),
    ):
        event = authorization({"id": "pay_provider", "amount": 50025, "currency": "INR", "status": "authorized"})
        response = await send_authorization(client, event)
        assert response.json()["action_status"] == expected
        retry = await send_authorization(client, event)
        assert retry.json()["action_status"] == expected and retry.json()["cached"]
        assert len(calls) == 1


async def test_verify_and_shadow_never_request_a_charge(client, monkeypatch):
    monkeypatch.setitem(load_config()["razorpay"], "mock_mode", False)
    with patch("app.action.razorpay_client._request") as request:
        for index, (directive, shadow, status) in enumerate([
            ("VERIFY", False, "REVIEW_REQUIRED"), ("HOLD", False, "SUCCESS"),
            ("CAPTURE", True, "SKIPPED"), ("VERIFY", True, "SKIPPED"), ("HOLD", True, "SKIPPED"),
        ]):
            monkeypatch.setitem(load_config(), "shadow_mode", shadow)
            with patch("app.decision.engine.select_action", return_value=(directive, {})):
                event = authorization({"id": f"pay_skip{index}", "amount": 49900, "currency": "INR", "status": "authorized"})
                response = await send_authorization(client, event)
                assert response.json()["action_status"] == status
        request.assert_not_called()
