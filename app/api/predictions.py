"""Read-only previews of the fraud model for user-entered payments."""

from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.decision.cost import Action, select_action
from app.scoring.pipeline import score_payment
from app.scoring.reason_codes import ReasonCode

router = APIRouter()


class PredictionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    amount_inr: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
    method: Literal["card", "upi", "netbanking", "wallet", "emi"]
    card_network: Literal["visa", "mastercard", "american express", "discover"] | None = None
    card_type: Literal["debit", "credit", "charge card"] | None = None
    email_domain: Annotated[
        str,
        Field(
            max_length=253,
            pattern=r"^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$",
        ),
    ] | None = None
    device: Literal["Windows", "Macintosh", "Linux", "Android", "iOS", "iPad"] | None = None


class PredictionResult(BaseModel):
    p_fraud: float
    reasons: list[ReasonCode]
    model_version: str
    suggested_action: Action


@router.post("", response_model=PredictionResult)
async def predict_payment(details: PredictionInput) -> PredictionResult:
    """Score a standalone payment with zero recorded history and no gateway calls."""
    payment = {
        "amount": int(details.amount_inr * 100),
        "method": details.method,
        "user_agent": details.device,
    }
    if details.email_domain:
        payment["email"] = f"preview@{details.email_domain}"
    if details.method == "card":
        payment["card"] = {"network": details.card_network, "type": details.card_type}

    score = await score_payment(payment, velocity={})
    action, _ = select_action(score.p, float(details.amount_inr))
    return PredictionResult(
        p_fraud=score.p,
        reasons=score.reasons,
        model_version=score.model_version,
        suggested_action=action,
    )
