"""Initialize local mock credentials once. Keep the generated file private."""

import os
import secrets
from pathlib import Path

root = Path(__file__).resolve().parents[1]


def main():
    template = (root / ".env.example").read_text(encoding="utf-8")
    for name in ("DASHBOARD_PASSWORD", "HISTORY_SECRET", "RAZORPAY_WEBHOOK_SECRET", "POSTGRES_PASSWORD"):
        template = template.replace(f"{name}=\n", f"{name}={secrets.token_hex(32)}\n")
    try:
        descriptor = os.open(root / ".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise SystemExit("Existing .env preserved. Check its settings against .env.example.") from None
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        output.write(template)
    print("Created .env. Sign in as merchant with its DASHBOARD_PASSWORD value.")


if __name__ == "__main__":
    main()
