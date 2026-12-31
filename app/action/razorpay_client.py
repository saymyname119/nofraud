"""Razorpay HTTP boundary. Never retry an ambiguous capture automatically."""

import logging
from typing import Any

import httpx

from app.config import get_settings, is_razorpay_mock

logger = logging.getLogger(__name__)


async def _request(method: str, path: str, payload: dict | None = None) -> dict[str, Any]:
    settings = get_settings()
    async with httpx.AsyncClient(
        base_url="https://api.razorpay.com/v1/",
        auth=(settings.razorpay_key_id, settings.razorpay_key_secret),
        timeout=httpx.Timeout(8.0, connect=3.0),
    ) as client:
        response = await client.request(method, path, json=payload)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("Invalid payment response")
        return data


async def capture_payment(payment_id: str, amount_paise: int) -> dict[str, Any]:
    if is_razorpay_mock():
        return {"id": payment_id, "status": "captured", "mock": True}
    try:
        data = await _request("POST", f"payments/{payment_id}/capture",
                              {"amount": amount_paise, "currency": "INR"})
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Capture requires reconciliation (%s)", type(exc).__name__)
        return {"status": "unknown"}
    if (data.get("id") != payment_id or data.get("amount") != amount_paise
            or data.get("currency") != "INR"):
        return {"status": "unknown"}
    return {"id": payment_id, "status": data.get("status")}


async def get_payment(payment_id: str) -> dict[str, Any]:
    """Read a provider record for reconciliation. This never issues a capture."""
    if is_razorpay_mock():
        raise RuntimeError("Reconciliation requires the original Razorpay account")
    return await _request("GET", f"payments/{payment_id}")
