"""Load a trusted model bundle and score payments with signed TreeSHAP effects."""
from __future__ import annotations

import hashlib
import json
import logging
import pickle
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from xgboost import DMatrix, XGBClassifier

from app.scoring.features import CATEGORICAL_COLUMNS, SUPPORTED_MODEL_COLUMNS, FeatureVector
from app.scoring.reason_codes import ReasonCode, shap_values_to_reasons

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScoringResult:
    p: float
    reasons: list[ReasonCode]
    feature_vector_hash: str
    model_version: str
    raw_xgb_score: float
    raw_iso_score: float
    shap_values: dict[str, float]  # Signed contributions to the XGBoost margin.


def load_verified_artifact(artifact_path: Path, version_path: Path) -> dict[str, Any]:
    """Check bundle consistency. Both local files must come from a trusted source."""
    manifest = json.loads(version_path.read_text(encoding="utf-8"))
    artifact = artifact_path.read_bytes()
    if hashlib.sha256(artifact).hexdigest() != manifest.get("artifact_sha256"):
        raise ValueError("Model artifact digest does not match its manifest")

    model = pickle.loads(artifact)
    for key in ("version", "feature_columns", "metrics", "blend_alpha", "calibrator_type", "data_source"):
        if manifest.get(key) != model.get(key):
            raise ValueError(f"Model manifest mismatch for {key}")
    if not model.get("version"):
        raise ValueError("Missing model version")
    columns = model.get("feature_columns")
    if not columns or len(set(columns)) != len(columns) or not set(columns) <= set(SUPPORTED_MODEL_COLUMNS):
        raise ValueError("Invalid model feature columns")
    if model["xgb"].get_booster().feature_names != list(columns):
        raise ValueError("Model feature order differs from fitted booster")
    required_encoders = {
        "ProductCD": "product_encoder", "card4": "card4_encoder", "card6": "card6_encoder",
        "P_emaildomain": "email_domain_encoder", "DeviceType": "device_type_encoder",
        "DeviceInfo": "device_info_encoder",
    }
    for column, encoder in required_encoders.items():
        if column in columns and not isinstance(model.get(encoder), dict):
            raise ValueError(f"Missing fitted encoder for {column}")
    return model


def tree_contributions(classifier: XGBClassifier, rows: np.ndarray) -> np.ndarray:
    """Explain the same prefix of trees used by predict_proba after early stopping."""
    booster = classifier.get_booster()
    best = getattr(classifier, "best_iteration", None)
    end = best + 1 if best is not None else booster.num_boosted_rounds()
    inputs = DMatrix(rows, feature_names=booster.feature_names, nthread=1)
    # The last column is the expected margin (intercept).
    return booster.predict(inputs, pred_contribs=True, iteration_range=(0, end))


class FraudModel:
    """Wrap the fitted encoders, classifier and probability calibration."""

    def __init__(self, artifact_path: str | Path, version_path: str | Path):
        self._artifact_path = Path(artifact_path)
        self._version_path = Path(version_path)
        self._model: dict[str, Any] | None = None

    def load(self) -> None:
        model = load_verified_artifact(self._artifact_path, self._version_path)
        self._model = model
        self._feature_columns = tuple(model["feature_columns"])
        # Check inference, calibration and explanation compatibility at startup.
        self.score(FeatureVector())
        logger.info("Model loaded: version=%s", self.version)

    @property
    def version(self) -> str:
        return self._model["version"] if self._model else "unknown"

    def score(self, fv: FeatureVector) -> ScoringResult:
        """Score a payment and explain the classifier before calibration."""
        if self._model is None:
            raise RuntimeError("Model not loaded. Call load() first.")

        X = np.array([fv.to_array(self._feature_columns)], dtype=np.float32)
        if not np.isfinite(X).all():
            raise ValueError("Model features must be finite")
        xgb = self._model["xgb"]
        xgb_raw = float(xgb.predict_proba(X)[0, 1])

        iso = self._model.get("iso")
        iso_normalized = 0.0
        blend_alpha = float(self._model["blend_alpha"])
        if iso is not None and blend_alpha < 1.0:
            numeric_indices = [i for i, col in enumerate(self._feature_columns) if col not in CATEGORICAL_COLUMNS]
            iso_raw_score = float(iso.score_samples(X[:, numeric_indices])[0])
            iso_mean = self._model["iso_mean"]
            iso_std = self._model["iso_std"]
            iso_z = (iso_mean - iso_raw_score) / iso_std
            iso_normalized = float(np.clip((iso_z + 2) / 4, 0, 1))
        blended = blend_alpha * xgb_raw + (1.0 - blend_alpha) * iso_normalized

        calibrator = self._model["calibrator"]
        if self._model["calibrator_type"] == "platt":
            p_fraud = float(calibrator.predict_proba([[blended]])[0, 1])
        else:
            p_fraud = float(calibrator.predict([blended])[0])
        if not 0 <= p_fraud <= 1:
            raise ValueError("Calibrator returned an invalid probability")

        shap_vals = tree_contributions(xgb, X)[0, :-1]
        if not np.isfinite(shap_vals).all():
            raise ValueError("Classifier returned non-finite contributions")
        shap_dict = dict(zip(self._feature_columns, map(float, shap_vals), strict=True))
        reasons = shap_values_to_reasons(shap_dict, top_n=3)

        return ScoringResult(
            p=p_fraud,
            reasons=reasons,
            feature_vector_hash=fv.to_hash(self._feature_columns),
            model_version=self.version,
            raw_xgb_score=xgb_raw,
            raw_iso_score=iso_normalized,
            shap_values=shap_dict,
        )


# ── Singleton instance ────────────────────────────────────────────────────────
# Loaded once by main.py lifespan; imported everywhere else.

_model_instance: FraudModel | None = None


def get_model() -> FraudModel:
    global _model_instance
    if _model_instance is None:
        raise RuntimeError("Model not initialized. Ensure lifespan startup ran.")
    return _model_instance


def init_model(artifact_path: str | Path, version_path: str | Path) -> FraudModel:
    """Called once during app startup."""
    global _model_instance
    model = FraudModel(artifact_path, version_path)
    model.load()
    _model_instance = model
    return model
