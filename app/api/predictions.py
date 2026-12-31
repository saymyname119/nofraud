"""Read-only previews of the fraud model for user-entered payments."""

from datetime import datetime, timezone
from decimal import Decimal
from statistics import fmean
from typing import Annotated, Literal, NamedTuple

from fastapi import APIRouter, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.decision.cost import Action, apply_velocity_review, select_action
from app.scoring.history import HISTORY_5MIN, HISTORY_1HR, HISTORY_24HR, HISTORY_WINDOWS, card_history_features
from app.scoring.pipeline import score_payment
from app.scoring.reason_codes import ReasonCode

router = APIRouter()
MAX_HISTORY_PAYMENTS = 50
PaymentAmount = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2, allow_inf_nan=False)]


class PriorPayment(NamedTuple):
    amount_inr: float
    seconds_ago: float


SAMPLE_HISTORIES: tuple[tuple[str, tuple[PriorPayment, ...]], ...] = (
    ("No history", ()),
    ("Steady customer", (
        PriorPayment(620, 8 * 3600),
        PriorPayment(485, 5 * 86400),
        PriorPayment(780, 7 * 86400),
        PriorPayment(550, 14 * 86400),
    )),
    ("Recent payment burst", (
        PriorPayment(420, 24),
        PriorPayment(500, 57),
        PriorPayment(475, 84),
        PriorPayment(580, 123),
        PriorPayment(540, 186),
        PriorPayment(460, 255),
    )),
)


def _history_velocity(
    payments: tuple[PriorPayment, ...], amount_inr: float, is_card: bool
) -> tuple[dict[str, float], float | None]:
    """Compute preview features for prior payments by the same customer and card."""
    if not payments:
        return {}, None

    ages = [payment.seconds_ago for payment in payments]
    recent_5m = sum(age <= HISTORY_WINDOWS[HISTORY_5MIN] for age in ages)
    recent_1h = sum(age <= HISTORY_WINDOWS[HISTORY_1HR] for age in ages)
    recent_amounts = [
        payment.amount_inr for payment in payments
        if payment.seconds_ago <= HISTORY_WINDOWS[HISTORY_24HR]
    ]
    recent_24h = len(recent_amounts)
    average = fmean(payment.amount_inr for payment in payments)
    recent_card_count = int(is_card and recent_24h > 0)
    card_history = {}
    if is_card:
        card_history = card_history_features(
            (recent_5m, recent_1h, recent_24h),
            amount_inr,
            fmean(recent_amounts) if recent_amounts else None,
        )
    return {
        "count_tx_5min": recent_5m,
        "count_tx_1hr": recent_1h,
        "count_tx_24hr": recent_24h,
        "count_card_5min": recent_5m if is_card else 0,
        "count_card_1hr": recent_1h if is_card else 0,
        "amount_vs_avg": amount_inr / average,
        "unique_emails_card": recent_card_count,
        "unique_cards_email": recent_card_count,
        "days_since_last": min(ages) / 86400,
        "days_since_first": max(ages) / 86400,
        **card_history,
    }, average


class PredictionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    amount_inr: PaymentAmount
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


class CardPredictionInput(PredictionInput):
    method: Literal["card"]


class HistoryPaymentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_inr: PaymentAmount
    paid_at: AwareDatetime


class CustomHistoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment: CardPredictionInput
    history: Annotated[list[HistoryPaymentInput], Field(min_length=1, max_length=MAX_HISTORY_PAYMENTS)]


class PredictionResult(BaseModel):
    p_fraud: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    reasons: list[ReasonCode]
    model_version: str
    suggested_action: Action
    velocity_review_applied: bool


class HistoryPrediction(BaseModel):
    name: str
    past_payments: int
    payments_last_five_minutes: int
    average_payment_inr: float | None
    prediction: PredictionResult


async def _predict(
    details: PredictionInput, velocity: dict[str, float], scored_at: datetime
) -> PredictionResult:
    payment = {
        "amount": int(details.amount_inr * 100),
        "method": details.method,
        "user_agent": details.device,
    }
    if details.email_domain:
        payment["email"] = f"preview@{details.email_domain}"
    if details.method == "card":
        payment["card"] = {"network": details.card_network, "type": details.card_type}

    score = await score_payment(payment, velocity, scored_at=scored_at)
    model_action, _ = select_action(score.p, float(details.amount_inr))
    action, velocity_review = apply_velocity_review(model_action, velocity)
    return PredictionResult(
        p_fraud=score.p,
        reasons=score.reasons,
        model_version=score.model_version,
        suggested_action=action,
        velocity_review_applied=velocity_review,
    )


@router.post("", response_model=PredictionResult)
async def predict_payment(details: PredictionInput) -> PredictionResult:
    """Score a standalone payment with zero recorded history and no gateway calls."""
    return await _predict(details, {}, datetime.now(timezone.utc))


async def _compare_histories(
    details: PredictionInput,
    histories: tuple[tuple[str, tuple[PriorPayment, ...]], ...],
    scored_at: datetime,
) -> list[HistoryPrediction]:
    amount = float(details.amount_inr)
    comparisons = []
    for name, payments in histories:
        velocity, average = _history_velocity(payments, amount, details.method == "card")
        comparisons.append(HistoryPrediction(
            name=name,
            past_payments=len(payments),
            payments_last_five_minutes=int(velocity.get("count_tx_5min", 0)),
            average_payment_inr=average,
            prediction=await _predict(details, velocity, scored_at),
        ))
    return comparisons


@router.post("/compare", response_model=list[HistoryPrediction])
async def compare_histories(details: PredictionInput) -> list[HistoryPrediction]:
    """Score the same payment at one instant against fixed synthetic histories."""
    return await _compare_histories(details, SAMPLE_HISTORIES, datetime.now(timezone.utc))


@router.post("/compare/custom", response_model=list[HistoryPrediction])
async def compare_custom_history(details: CustomHistoryInput) -> list[HistoryPrediction]:
    """Score one card payment with and without user-entered prior payments."""
    scored_at = datetime.now(timezone.utc)
    payments = []
    for index, entry in enumerate(details.history, start=1):
        seconds_ago = (scored_at - entry.paid_at).total_seconds()
        if seconds_ago <= 0:
            raise HTTPException(status_code=422, detail=f"Previous payment {index} must be dated before now.")
        payments.append(PriorPayment(float(entry.amount_inr), seconds_ago))

    histories = (("Without history", ()), ("With your history", tuple(payments)))
    return await _compare_histories(details.payment, histories, scored_at)
