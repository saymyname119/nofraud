import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from app.main import app, lifespan, ROOT
from app.scoring.features import HISTORY_MODEL_COLUMNS
from app.scoring.model import FraudModel, get_model
from ml.evaluate import nearest_rate_cutoff, review_cutoffs, run_sweep, screening_report
from ml.train import build_features, load_data


ARTIFACT = Path("ml/artifact/history/model.pkl")
MANIFEST = Path("ml/artifact/history/version.json")


def test_bundled_manifest_matches_artifact():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    model = get_model()
    assert manifest["artifact_sha256"] == hashlib.sha256(ARTIFACT.read_bytes()).hexdigest()
    for field in ("version", "metrics", "blend_alpha", "calibrator_type", "feature_columns"):
        assert manifest[field] == model._model[field]
    assert model.version == manifest["version"]
    assert manifest["feature_columns"] == HISTORY_MODEL_COLUMNS


def test_digest_mismatch_is_rejected_before_unpickling(tmp_path):
    manifest = tmp_path / "version.json"
    manifest.write_text(
        json.dumps({"version": "other-model", "artifact_sha256": "0" * 64}),
        encoding="utf-8",
    )
    model = FraudModel(ARTIFACT, manifest)
    with patch("app.scoring.model.pickle.loads") as deserialize, pytest.raises(ValueError, match="digest"):
        model.load()
    deserialize.assert_not_called()


@pytest.mark.parametrize("key", ["version", "feature_columns", "metrics", "calibrator_type", "data_source"])
def test_serving_rejects_inconsistent_manifest(tmp_path, key):
    metadata = json.loads(MANIFEST.read_text(encoding="utf-8"))
    metadata[key] = "inconsistent"
    manifest = tmp_path / "version.json"
    manifest.write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(ValueError, match=key):
        FraudModel(ARTIFACT, manifest).load()


async def test_startup_uses_configured_model_paths():
    with (
        patch("app.main.get_model_cfg", return_value={
            "artifact_path": "custom/model.pkl",
            "version_path": "custom/version.json",
        }),
        patch("app.main.init_model") as init_model,
        patch("app.main.init_db"),
    ):
        async with lifespan(app):
            init_model.assert_called_once_with(ROOT / "custom/model.pkl", ROOT / "custom/version.json")


def test_training_requires_csv_or_explicit_synthetic_mode(tmp_path):
    with pytest.raises(FileNotFoundError, match="train_transaction.csv"):
        load_data(data_dir=tmp_path)
    synthetic = load_data(fast=True, force_synthetic=True, data_dir=tmp_path)
    assert len(synthetic) == 2000


def test_fast_csv_training_samples_each_class(tmp_path):
    transactions = pd.DataFrame({"isFraud": [0] * 90 + [1] * 10})
    transactions.to_csv(tmp_path / "train_transaction.csv", index=False)
    fast_sample = load_data(fast=True, data_dir=tmp_path)
    assert fast_sample["isFraud"].value_counts().to_dict() == {0: 9, 1: 1}


def test_evaluation_keeps_fitted_category_ids():
    frame = pd.DataFrame({
        "TransactionAmt": [499.0, 999.0],
        "ProductCD": ["c", "w"],
        "DeviceInfo": ["Known Phone", "Unknown Phone"],
    })
    fitted = {"product_encoder": {"c": 7, "w": 5}, "device_info_encoder": {"known phone": 10}}
    features, _ = build_features(frame, fitted_encoders=fitted)
    assert features["ProductCD"].tolist() == [7, 5]
    assert features["DeviceInfo"].tolist() == [10, -1]
    assert features["is_new_device"].tolist() == [0.0, 1.0]


def test_policy_sweep_keeps_config_when_bucket_has_too_little_data():
    buckets = [{"max_amount": 300, "min_fraud_prob": 0.72}, {"max_amount": float("inf"), "min_fraud_prob": 0.4}]
    with patch("ml.evaluate.get_amount_thresholds", return_value=buckets):
        assert run_sweep(np.array([0.3, 0.9]), np.array([200, 500])) == buckets


def test_calibration_preserves_equal_scores_and_breaks_equal_errors_conservatively():
    scores = np.array([0.1] * 94 + [0.4] * 2 + [0.6] * 3 + [0.8])
    assert review_cutoffs(scores) == (0.6, 0.8)
    assert nearest_rate_cutoff(scores, 0.059) == 0.4
    with pytest.raises(ValueError, match="distinguish"):
        review_cutoffs(np.ones(100))


def test_screening_counts_inclusive_cutoffs_without_double_counting():
    scores = [0.1, 0.4, 0.4, 0.8, 0.9]
    labels = [1, 0, 1, 0, 1]
    result = screening_report(scores, labels, 0.4, 0.8)
    assert [result[key]["count"] for key in ("CAPTURE", "VERIFY", "HOLD")] == [1, 2, 2]
    assert result["combined_review"]["precision"] == 0.5
    assert result["combined_review"]["recall"] == pytest.approx(2 / 3)


def test_training_rejects_duplicate_identity_rows(tmp_path):
    pd.DataFrame({"TransactionID": [1], "isFraud": [1]}).to_csv(tmp_path / "train_transaction.csv", index=False)
    pd.DataFrame({"TransactionID": [1, 1]}).to_csv(tmp_path / "train_identity.csv", index=False)
    with pytest.raises(pd.errors.MergeError):
        load_data(data_dir=tmp_path)
