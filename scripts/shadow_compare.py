"""Compare trusted local model bundles against the same synthetic authorization history."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import fmean

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from app.api.predictions import SAMPLE_HISTORIES
from app.audit.models import Base
from app.config import get_model_cfg
from app.decision.circuit_breaker import CircuitBreaker
from app.decision.engine import decide
from app.demo import demo_payments
from app.scoring.model import FraudModel
from app.velocity import compute_velocity, record_transaction


def examples(now: int) -> list[dict]:
    """Replay the dashboard demo and each Try a payment scenario on a distinct card."""
    payments = demo_payments(now)
    regular = payments[0]
    for index, (name, history) in enumerate(SAMPLE_HISTORIES):
        candidate = {
            **regular, "id": name, "created_at": now,
            "card_id": f"card_preview_{index}", "email": f"preview{index}@example.com",
        }
        for number, prior in enumerate(history):
            payments.append({
                **candidate, "id": f"preview_{index}_prior_{number}",
                "created_at": now - int(prior.seconds_ago), "amount": round(prior.amount_inr * 100),
            })
        payments.append(candidate)
    return sorted(payments, key=lambda payment: payment["created_at"])


async def compare(candidate_dir: Path) -> dict:
    config = get_model_cfg()
    models = {
        "active": FraudModel(ROOT / config["artifact_path"], ROOT / config["version_path"]),
        "candidate": FraudModel(candidate_dir / "model.pkl", candidate_dir / "version.json"),
    }
    for model in models.values():
        model.load()

    # One disposable ledger supplies the exact same prior events to each model.
    # Neither pass dispatches an action or writes to the application's database.
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    breaker = CircuitBreaker()
    rows = []
    deltas = []
    counts = {name: Counter(CAPTURE=0, VERIFY=0, HOLD=0) for name in models}
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with AsyncSession(engine) as session:
            for payment in examples(int(datetime.now(timezone.utc).timestamp())):
                timestamp = payment["created_at"]
                velocity = await compute_velocity(session, payment, received_at=timestamp)
                row = {"payment_id": payment["id"]}
                for name, model in models.items():
                    result = await decide(
                        payment, velocity, breaker=breaker, model=model,
                        scored_at=datetime.fromtimestamp(timestamp, timezone.utc),
                        force_shadow=True,
                    )
                    counts[name][result.action] += 1
                    row[name] = {
                        "p_fraud": result.p_fraud,
                        "intended_action": result.action,
                        "effective_action": result.effective_action,
                        "layer": result.resolving_layer,
                    }
                active, candidate = row["active"], row["candidate"]
                if active["p_fraud"] is not None and candidate["p_fraud"] is not None:
                    deltas.append(abs(active["p_fraud"] - candidate["p_fraud"]))
                row["disagreed"] = active["intended_action"] != candidate["intended_action"]
                rows.append(row)
                await record_transaction(session, payment, payment["id"], received_at=timestamp)
    finally:
        await engine.dispose()

    return {
        "source": "synthetic dashboard demo and Try a payment histories",
        "models": {name: model.version for name, model in models.items()},
        "payments": len(rows),
        "scored_by_both": len(deltas),
        "mean_absolute_score_difference": fmean(deltas) if deltas else None,
        "intended_action_counts": counts,
        "action_disagreements": sum(row["disagreed"] for row in rows),
        "comparisons": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--candidate-dir", type=Path, default=ROOT / "ml/artifact/serving",
        help="Trusted directory containing model.pkl and version.json (default: bundled serving baseline)",
    )
    arguments = parser.parse_args()
    print(json.dumps(asyncio.run(compare(arguments.candidate_dir)), indent=2, allow_nan=False))
