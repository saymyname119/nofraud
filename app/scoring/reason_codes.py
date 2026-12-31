"""Translate signed model contributions to user-facing reason categories."""
from __future__ import annotations

from enum import Enum
from typing import NamedTuple

from app.scoring.history import HISTORY_RATIO, HISTORY_WINDOWS
from app.scoring.features import (
    FEAT_COUNT_TX_5MIN, FEAT_COUNT_TX_1HR, FEAT_COUNT_TX_24HR,
    FEAT_COUNT_CARD_5MIN, FEAT_COUNT_CARD_1HR,
    FEAT_AMOUNT, FEAT_AMOUNT_VS_AVG, FEAT_CARD4, FEAT_CARD6,
    FEAT_DEVICE_TYPE, FEAT_DEVICE_INFO, FEAT_IS_NEW_DEVICE,
    FEAT_EMAIL_DOMAIN, FEAT_IS_DISPOSABLE_EMAIL,
    FEAT_DAYS_SINCE_LAST, FEAT_IS_LARGE_AMOUNT,
)


class ReasonCode(str, Enum):
    """Keep historical values available for older decisions."""
    CARD_DETAILS = "CARD_DETAILS"
    DEVICE_TYPE = "DEVICE_TYPE"
    EMAIL_DOMAIN = "EMAIL_DOMAIN"
    PAYMENT_HISTORY = "PAYMENT_HISTORY"
    RELATIVE_AMOUNT = "RELATIVE_AMOUNT"
    NO_POSITIVE_DRIVERS = "NO_POSITIVE_DRIVERS"
    VELOCITY_HIGH = "VELOCITY_HIGH"
    AMOUNT_ANOMALY = "AMOUNT_ANOMALY"
    NEW_DEVICE = "NEW_DEVICE"
    NEW_EMAIL_DOMAIN = "NEW_EMAIL_DOMAIN"
    RAPID_REPEAT = "RAPID_REPEAT"
    NOVEL_PATTERN = "NOVEL_PATTERN"


class ReasonDetail(NamedTuple):
    code: ReasonCode
    customer_text: str   # safe to show to any audience
    internal_text: str   # for audit / review dashboard only


# Full vocabulary with both safe and internal descriptions
REASON_DETAILS: dict[ReasonCode, ReasonDetail] = {
    ReasonCode.CARD_DETAILS: ReasonDetail(
        ReasonCode.CARD_DETAILS, "Card details", "Card network or type increased the classifier margin",
    ),
    ReasonCode.DEVICE_TYPE: ReasonDetail(
        ReasonCode.DEVICE_TYPE, "Device type", "Device category, including a missing value",
    ),
    ReasonCode.EMAIL_DOMAIN: ReasonDetail(
        ReasonCode.EMAIL_DOMAIN, "Email domain", "Email domain category, including a missing value",
    ),
    ReasonCode.PAYMENT_HISTORY: ReasonDetail(
        ReasonCode.PAYMENT_HISTORY, "Payment history", "Counts of prior payments, including a zero count",
    ),
    ReasonCode.RELATIVE_AMOUNT: ReasonDetail(
        ReasonCode.RELATIVE_AMOUNT, "Relative amount", "Amount ratio versus recent activity, defaulting to one",
    ),
    ReasonCode.NO_POSITIVE_DRIVERS: ReasonDetail(
        ReasonCode.NO_POSITIVE_DRIVERS, "No upward factors", "No category increased the classifier margin",
    ),
    ReasonCode.VELOCITY_HIGH: ReasonDetail(
        code=ReasonCode.VELOCITY_HIGH,
        customer_text="Unusual number of recent transactions",
        internal_text="High velocity: multiple transactions in a short window from same account/card",
    ),
    ReasonCode.AMOUNT_ANOMALY: ReasonDetail(
        code=ReasonCode.AMOUNT_ANOMALY,
        customer_text="Amount unusual for this account",
        internal_text="Transaction amount significantly higher than account average",
    ),
    ReasonCode.NEW_DEVICE: ReasonDetail(
        code=ReasonCode.NEW_DEVICE,
        customer_text="Payment from an unrecognized device",
        internal_text="Device fingerprint not seen in transaction history for this account",
    ),
    ReasonCode.NEW_EMAIL_DOMAIN: ReasonDetail(
        code=ReasonCode.NEW_EMAIL_DOMAIN,
        customer_text="New or unusual email domain",
        internal_text="Email domain is new, disposable, or not seen before on this account",
    ),
    ReasonCode.RAPID_REPEAT: ReasonDetail(
        code=ReasonCode.RAPID_REPEAT,
        customer_text="Rapid repeat activity on this account",
        internal_text="Short time since last transaction indicates burst activity",
    ),
    ReasonCode.NOVEL_PATTERN: ReasonDetail(
        code=ReasonCode.NOVEL_PATTERN,
        customer_text="Doesn't match typical activity",
        internal_text="Isolation Forest: transaction is an outlier vs the overall population",
    ),
}

# ── Feature → ReasonCode mapping ──────────────────────────────────────────────
# Maps each feature name to the reason code it triggers when SHAP says it's dominant.

FEATURE_TO_REASON: dict[str, ReasonCode] = {
    **dict.fromkeys(HISTORY_WINDOWS, ReasonCode.PAYMENT_HISTORY),
    FEAT_CARD4: ReasonCode.CARD_DETAILS,
    FEAT_CARD6: ReasonCode.CARD_DETAILS,
    HISTORY_RATIO: ReasonCode.RELATIVE_AMOUNT,
    # Velocity features → VELOCITY_HIGH
    FEAT_COUNT_TX_5MIN: ReasonCode.VELOCITY_HIGH,
    FEAT_COUNT_TX_1HR: ReasonCode.VELOCITY_HIGH,
    FEAT_COUNT_TX_24HR: ReasonCode.VELOCITY_HIGH,
    FEAT_COUNT_CARD_5MIN: ReasonCode.VELOCITY_HIGH,
    FEAT_COUNT_CARD_1HR: ReasonCode.VELOCITY_HIGH,
    # Amount anomaly
    FEAT_AMOUNT: ReasonCode.AMOUNT_ANOMALY,
    FEAT_AMOUNT_VS_AVG: ReasonCode.AMOUNT_ANOMALY,
    FEAT_IS_LARGE_AMOUNT: ReasonCode.AMOUNT_ANOMALY,
    # Device
    FEAT_DEVICE_TYPE: ReasonCode.DEVICE_TYPE,
    FEAT_DEVICE_INFO: ReasonCode.NEW_DEVICE,
    FEAT_IS_NEW_DEVICE: ReasonCode.NEW_DEVICE,
    # Email domain
    FEAT_EMAIL_DOMAIN: ReasonCode.EMAIL_DOMAIN,
    FEAT_IS_DISPOSABLE_EMAIL: ReasonCode.EMAIL_DOMAIN,
    # Rapid repeat (time delta)
    FEAT_DAYS_SINCE_LAST: ReasonCode.RAPID_REPEAT,
    # Isolation Forest signal
    "isolation_forest_score": ReasonCode.NOVEL_PATTERN,
}

# Default code for any feature not in the above map
DEFAULT_REASON = ReasonCode.NOVEL_PATTERN


def shap_values_to_reasons(
    shap_feature_importance: dict[str, float],
    top_n: int = 3,
) -> list[ReasonCode]:
    """Rank categories by their net positive contribution to the raw margin."""
    effects: dict[ReasonCode, float] = {}
    for feature, effect in shap_feature_importance.items():
        code = FEATURE_TO_REASON.get(feature, DEFAULT_REASON)
        effects[code] = effects.get(code, 0.0) + effect
    ranked = sorted(effects, key=effects.get, reverse=True)
    reasons = [code for code in ranked if effects[code] > 0]
    return (reasons or [ReasonCode.NO_POSITIVE_DRIVERS])[:top_n]
