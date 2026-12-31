"""Apply a payment decision once its intent is durable."""

from typing import Any

from app.action.razorpay_client import capture_payment
from app.config import is_razorpay_mock
from app.decision.engine import DecisionResult


async def execute(decision: DecisionResult, payment: dict[str, Any]) -> tuple[str, dict]:
    if decision.shadow_mode:
        return "SKIPPED", {"reason": "shadow_mode", "intended_action": decision.action}

    action = decision.effective_action
    if action == "HOLD":
        return "SUCCESS", {"action": action, "capture_requested": False}
    if action == "VERIFY":
        # A payment link would collect another payment. Leave this one for review.
        return "REVIEW_REQUIRED", {"action": action, "capture_requested": False}
    if action != "CAPTURE":
        raise ValueError("Unknown payment action")

    response = await capture_payment(decision.payment_id, payment["amount"])
    if response.get("status") == "captured":
        return "SUCCESS", {"action": action, "status": "captured", "mock": is_razorpay_mock()}
    if response.get("status") == "failed":
        return "FAILED", {"action": action, "status": "failed"}
    return "UNKNOWN", {"action": action, "reason": "reconciliation_required"}
