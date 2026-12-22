"""
scripts/seed_demo.py — Staged demo transactions for live demonstration.

Sends a regular purchase, a high-value purchase, and a burst of repeated
high-value payments. The running application's model and policy choose the actions.

Usage:
    python scripts/seed_demo.py [--url http://localhost:8000]
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from dotenv import load_dotenv


def sign_payload(payload: dict, secret: str) -> str:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def send_webhook(base_url: str, payload: dict, secret: str):
    endpoint = f"{base_url.rstrip('/')}/api/v1/webhooks/razorpay"
    data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signature = sign_payload(payload, secret)

    req = urllib.request.Request(
        endpoint,
        data=data,
        headers={
            "Content-Type": "application/json",
            "X-Razorpay-Signature": signature,
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            res_body = response.read().decode("utf-8")
            return response.status, json.loads(res_body)
    except urllib.error.HTTPError as e:
        res_body = e.read().decode("utf-8")
        return e.code, res_body
    except (urllib.error.URLError, TimeoutError) as e:
        return None, str(e)


def main() -> int:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    parser = argparse.ArgumentParser(description="Seed AegisPay demo transactions")
    parser.add_argument("--url", default="http://localhost:8000", help="Base URL of AegisPay API")
    parser.add_argument(
        "--secret",
        default=os.getenv("RAZORPAY_WEBHOOK_SECRET", "MOCK"),
        help="Webhook secret (defaults to RAZORPAY_WEBHOOK_SECRET or the local mock setting)",
    )
    args = parser.parse_args()

    accepted = 0

    def submit(label: str, payload: dict) -> None:
        nonlocal accepted
        status, response = send_webhook(args.url, payload, args.secret)
        print(f"  {label}: {status if status is not None else 'connection error'} {response}")
        if status == 200 and isinstance(response, dict) and response.get("status") == "ok":
            accepted += 1

    print("\n" + "=" * 60)
    print(" AegisPay live demo")
    print("=" * 60)

    # 1. Safe payment
    print("\n[Scenario 1] Regular INR 499 payment")
    safe_pay_id = f"pay_safe_{uuid.uuid4().hex[:8]}"
    safe_payload = {
        "event": "payment.authorized",
        "payload": {
            "payment": {
                "entity": {
                    "id": safe_pay_id,
                    "amount": 49900,  # ₹499.00
                    "currency": "INR",
                    "status": "authorized",
                    "order_id": f"order_{uuid.uuid4().hex[:8]}",
                    "email": "priya.sharma@gmail.com",
                    "contact": "+919876543210",
                    "method": "card",
                    "card": {
                        "id": "card_safe1",
                        "network": "Visa",
                        "type": "debit",
                        "last4": "4242",
                    },
                }
            }
        },
    }
    submit("Payment", safe_payload)

    time.sleep(1)

    # 2. Suspicious payment
    print("\n[Scenario 2] High-value INR 45,000 payment")
    susp_pay_id = f"pay_susp_{uuid.uuid4().hex[:8]}"
    susp_payload = {
        "event": "payment.authorized",
        "payload": {
            "payment": {
                "entity": {
                    "id": susp_pay_id,
                    "amount": 4500000,  # ₹45,000.00
                    "currency": "INR",
                    "status": "authorized",
                    "order_id": f"order_{uuid.uuid4().hex[:8]}",
                    "email": "new_shopper_99@tempmail.com",
                    "contact": "+919123456780",
                    "method": "card",
                    "card": {
                        "id": "card_susp1",
                        "network": "MasterCard",
                        "type": "credit",
                        "last4": "8888",
                    },
                }
            }
        },
    }
    submit("Payment", susp_payload)

    time.sleep(1)

    # 3. Fraud spike
    print("\n[Scenario 3] Three rapid INR 80,000 payments with a disposable email")
    for i in range(1, 4):
        fraud_pay_id = f"pay_fraud_{uuid.uuid4().hex[:8]}"
        fraud_payload = {
            "event": "payment.authorized",
            "payload": {
                "payment": {
                    "entity": {
                        "id": fraud_pay_id,
                        "amount": 8000000,  # ₹80,000.00
                        "currency": "INR",
                        "status": "authorized",
                        "order_id": f"order_{uuid.uuid4().hex[:8]}",
                        "email": "scam.bot@mailinator.com",
                        "contact": "+919999999999",
                        "method": "card",
                        "card": {
                            "id": "card_fraud1",
                            "network": "Visa",
                            "type": "credit",
                            "last4": "1111",
                        },
                    }
                }
            },
        }
        submit(f"Payment {i}", fraud_payload)
        time.sleep(0.3)

    print("\n" + "=" * 60)
    print(f" {accepted}/5 demo payments accepted")
    print("=" * 60 + "\n")
    return 0 if accepted == 5 else 1


if __name__ == "__main__":
    raise SystemExit(main())
