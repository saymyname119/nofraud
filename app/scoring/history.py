"""Shared feature definitions for earlier same-instrument payments."""

HISTORY_5MIN = "instrument_payments_5min"
HISTORY_1HR = "instrument_payments_1hr"
HISTORY_24HR = "instrument_payments_24hr"
HISTORY_WINDOWS = {HISTORY_5MIN: 5 * 60, HISTORY_1HR: 60 * 60, HISTORY_24HR: 24 * 60 * 60}
HISTORY_RATIO = "instrument_amount_vs_24hr_mean"
HISTORY_COLUMNS = [*HISTORY_WINDOWS, HISTORY_RATIO]
HISTORY_DEFAULTS = {**dict.fromkeys(HISTORY_WINDOWS, 0.0), HISTORY_RATIO: 1.0}


def card_history_features(counts: tuple[int, int, int], amount: float, average: float | None) -> dict[str, float]:
    """Use the same defaults for a first payment and a missing instrument ID."""
    count_5m, count_1h, count_24h = counts
    return {
        HISTORY_5MIN: count_5m,
        HISTORY_1HR: count_1h,
        HISTORY_24HR: count_24h,
        HISTORY_RATIO: amount / average if average and average > 0 else 1.0,
    }
