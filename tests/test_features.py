from unittest.mock import patch

import numpy as np
import pytest

from app.scoring.features import UNKNOWN_CODE, payment_email, FeatureVector
from app.scoring.model import get_model, tree_contributions
from app.scoring.reason_codes import ReasonCode
from ml.evaluate import load_artifact
from ml.train import ARTIFACT_DIR
from app.scoring.pipeline import score_payment


async def test_scoring_uses_categories_from_shipped_artifact():
    model = get_model()
    with patch.object(model, "score", wraps=model.score) as score:
        await score_payment(
            {"id": "pay_categorical", "amount": 49900, "method": "card", "card": {"network": "Visa"}},
            {},
        )

    features = score.call_args.args[0]
    assert features.card4 == model._model["card4_encoder"]["visa"]
    assert features.DeviceType == UNKNOWN_CODE


def test_provider_email_takes_precedence_and_falls_back_for_missing_values():
    payment = {"email": " USER@Example.com  ", "notes": {"email": "Notes@example.NET "}}
    assert payment_email(payment) == "user@example.com"
    assert payment_email({**payment, "email": " "}) == "notes@example.net"


def test_contributions_use_same_tree_limit_as_early_stopped_prediction():
    model = load_artifact(ARTIFACT_DIR / "serving")
    classifier = model["xgb"]
    features = np.array([FeatureVector().to_array(model["feature_columns"])], dtype=np.float32)
    margin = classifier.predict(features, output_margin=True)
    np.testing.assert_allclose(tree_contributions(classifier, features).sum(axis=1), margin, atol=1e-5)


def test_no_history_cannot_trigger_high_velocity_or_new_identity_codes():
    result = get_model().score(FeatureVector())
    assert set(result.reasons).isdisjoint({
        ReasonCode.VELOCITY_HIGH, ReasonCode.NEW_DEVICE, ReasonCode.NEW_EMAIL_DOMAIN,
    })
    assert any(value < 0 for value in result.shap_values.values())


def test_reject_nonfinite_calibration_output():
    model = get_model()
    with patch.object(model._model["calibrator"], "predict", return_value=[np.nan]):
        with pytest.raises(ValueError, match="invalid probability"):
            model.score(FeatureVector())
