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
