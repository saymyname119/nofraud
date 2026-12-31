import pandas as pd
import pytest

from app.scoring.history import HISTORY_5MIN, HISTORY_1HR, HISTORY_24HR, HISTORY_DEFAULTS, HISTORY_RATIO
from ml.train_history import ieee_history_features


def test_training_counts_strictly_earlier_payments_in_same_proxy_group():
    proxy = {
        "card1": 1, "card2": 2, "card3": 150, "card4": "visa",
        "card5": 100, "card6": "debit", "addr1": 300, "addr2": 87,
    }
    raw = pd.DataFrame([
        {**proxy, "TransactionDT": 90000, "TransactionAmt": 300},
        {**proxy, "TransactionDT": 89700, "TransactionAmt": 100},
        {**proxy, "TransactionDT": 90000, "TransactionAmt": 400},
        {**proxy, "TransactionDT": 86399, "TransactionAmt": 200},
        {**proxy, "TransactionDT": 3600, "TransactionAmt": 150},
        {**proxy, "TransactionDT": 3599, "TransactionAmt": 999},
        {**proxy, "TransactionDT": 90001, "TransactionAmt": 300, "addr1": 301},
        {**proxy, "TransactionDT": 89699, "TransactionAmt": 999, "card2": None},
    ])

    history = ieee_history_features(raw)
    assert history.loc[0, [HISTORY_5MIN, HISTORY_1HR, HISTORY_24HR]].tolist() == [1, 1, 3]
    assert history.loc[2, [HISTORY_5MIN, HISTORY_1HR, HISTORY_24HR]].tolist() == [1, 1, 3]
    assert history.loc[0, HISTORY_RATIO] == pytest.approx(300 / 150)
    assert history.loc[2, HISTORY_RATIO] == pytest.approx(400 / 150)
    assert history.loc[6].to_dict() == HISTORY_DEFAULTS
    assert history.loc[7].to_dict() == HISTORY_DEFAULTS


def test_fixed_budget_comparison_uses_same_workload_and_deterministic_ties():
    from ml.evaluate import fixed_budget_comparison

    features = pd.DataFrame({
        HISTORY_5MIN: [3, 3, 0] + [0] * 17,
        HISTORY_RATIO: [1, 4, 1] + [1] * 17,
    })
    report = fixed_budget_comparison(features, [0.1, 0.2, 0.9] + [0] * 17, [0, 1, 1] + [0] * 17)
    assert report["review_budget"] == 1
    assert report["count_ties_at_boundary"] == 2
    assert report["five_minute_count_only"] == 0
    assert report["count_then_amount_ratio"] == report["raw_xgboost"] == 1


def test_card_rule_counts_only_additional_reviews():
    from ml.evaluate import card_rule_impact

    features = pd.DataFrame({HISTORY_5MIN: [6, 5, 4]})
    assert card_rule_impact(features, [0.1, 0.3, 0.1], [1, 1, 0], 0.2, 5) == {
        "prior_count_limit": 5, "extra_reviews": 1, "extra_labeled_fraud": 1, "total_screened": 2,
    }
