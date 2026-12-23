"""
app/scoring/model.py — Model artifact loader.

Loads the pickled ML artifact (XGBoost, calibrator, encoders, and an optional
IsolationForest) once at startup. The score() method returns a ScoringResult
with a calibrated probability AND reason codes — never one without the other
(spec §9.1, §11 invariant #3).

The artifact is loaded lazily on first call, but validated at app startup
via the lifespan hook in main.py.
"""
from __future__ import annotations

import hashlib
import json
import logging
import pickle
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from app.scoring.features import CATEGORICAL_COLUMNS, FEATURE_COLUMNS, SUPPORTED_MODEL_COLUMNS, FeatureVector
from app.scoring.reason_codes import ReasonCode, shap_values_to_reasons

logger = logging.getLogger(__name__)

# ── ScoringResult — the indivisible unit of inference output ─────────────────


@dataclass(frozen=True)
class ScoringResult:
    """
    Spec §9.1: score() always returns the probability and its reasons together.
    A caller cannot obtain a score without reasons.
    """
    p: float                          # calibrated P(fraud) ∈ [0,1]
    reasons: list[ReasonCode]         # from the fixed §6.6 vocabulary
    feature_vector_hash: str          # so explanation can be recomputed/defended
    model_version: str
    raw_xgb_score: float              # internal — for audit log only
    raw_iso_score: float              # internal — for audit log only
    shap_values: dict[str, float]     # internal — for audit log, not customer-facing


# ── Model artifact structure ─────────────────────────────────────────────────
# This must match what ml/train.py pickles.

class FraudModel:
    """Wraps the pickled artifact and exposes a single score() method."""

    def __init__(self, artifact_path: str | Path, version_path: str | Path):
        self._artifact_path = Path(artifact_path)
        self._version_path = Path(version_path)
        self._model: dict[str, Any] | None = None
        self._version: str = "unknown"
        self._feature_columns = tuple(FEATURE_COLUMNS)

    def load(self) -> None:
        """Load artifact from disk. Called once at startup."""
        if not self._artifact_path.exists():
            raise FileNotFoundError(
                f"ML artifact not found at {self._artifact_path}. "
                "Run: python ml/train.py  to train and pickle the model."
            )

        logger.info(f"Loading ML artifact from {self._artifact_path}")
        artifact = self._artifact_path.read_bytes()
        self._model = pickle.loads(artifact)
        self._feature_columns = tuple(self._model.get("feature_columns", FEATURE_COLUMNS))
        if not self._feature_columns or not set(self._feature_columns) <= set(SUPPORTED_MODEL_COLUMNS):
            raise ValueError("Model artifact has unsupported feature columns")
        embedded_version = self._model.get("version")
        self._version = embedded_version or "unknown"
        if self._version_path.exists():
            with self._version_path.open(encoding="utf-8") as f:
                version_info = json.load(f)
            declared_digest = version_info.get("artifact_sha256")
            manifest_version = version_info.get("version")
            digest_mismatch = declared_digest and declared_digest != hashlib.sha256(artifact).hexdigest()
            version_mismatch = embedded_version and manifest_version != embedded_version
            if digest_mismatch or version_mismatch:
                logger.warning(
                    "Ignoring model manifest %s because it does not match %s",
                    self._version_path, self._artifact_path,
                )
            elif not embedded_version and manifest_version:
                self._version = manifest_version

        logger.info(f"Model loaded: version={self._version}")

        # Pre-warm SHAP explainer (avoids first-request latency spike)
        self._prewarm_shap()

    def _prewarm_shap(self) -> None:
        """Run a dummy SHAP explanation to JIT-compile the explainer."""
        try:
            import shap
            booster = self._model["xgb"]
            explainer = self._model.get("shap_explainer")
            if explainer is None:
                explainer = shap.TreeExplainer(booster)
                self._model["shap_explainer"] = explainer

            # Dummy row to pre-warm
            dummy = np.zeros((1, len(self._feature_columns)))
            _ = explainer.shap_values(dummy)
            logger.info("SHAP TreeExplainer pre-warmed")
        except Exception as e:
            logger.warning(f"SHAP pre-warm failed (non-fatal): {e}")

    @property
    def version(self) -> str:
        return self._version

    def score(self, fv: FeatureVector) -> ScoringResult:
        """
        Score a single transaction. Returns probability + reasons (indivisible).

        Pipeline (spec §6.1):
          1. XGBoost raw score
          2. Isolation Forest anomaly score
          3. Blend as additional feature
          4. Isotonic calibration → P(fraud)
          5. SHAP TreeExplainer → top reasons
        """
        if self._model is None:
            raise RuntimeError("Model not loaded. Call load() first.")

        import shap

        X = np.array([fv.to_array(self._feature_columns)], dtype=np.float32)

        # Step 1: XGBoost raw score
        xgb = self._model["xgb"]
        xgb_raw = float(xgb.predict_proba(X)[0, 1])

        # Step 2: Isolation Forest anomaly score
        iso = self._model.get("iso")
        iso_normalized = 0.0
        blend_alpha = 1.0
        if iso is not None:
            numeric_indices = [i for i, col in enumerate(self._feature_columns) if col not in CATEGORICAL_COLUMNS]
            iso_raw_score = float(iso.score_samples(X[:, numeric_indices])[0])
            iso_mean = self._model.get("iso_mean")
            iso_std = self._model.get("iso_std")
            if iso_mean is not None and iso_std:
                iso_z = (iso_mean - iso_raw_score) / iso_std
                iso_normalized = float(np.clip((iso_z + 2) / 4, 0, 1))
            else:
                iso_normalized = float(np.clip(-iso_raw_score / 0.7, 0, 1))
            blend_alpha = float(self._model.get("blend_alpha", 0.75))
        blended = blend_alpha * xgb_raw + (1.0 - blend_alpha) * iso_normalized

        # Step 4: Calibration — supports both isotonic and Platt calibrators
        calibrator = self._model["calibrator"]
        calibrator_type = self._model.get("calibrator_type", "isotonic")
        if calibrator_type == "platt" or hasattr(calibrator, "predict_proba"):
            p_fraud = float(calibrator.predict_proba([[blended]])[0, 1])
        else:
            p_fraud = float(calibrator.predict([blended])[0])
        p_fraud = max(0.0, min(1.0, p_fraud))  # clamp to [0,1]

        # Step 5: SHAP values from XGBoost branch
        explainer = self._model.get("shap_explainer")
        if explainer is None:
            explainer = shap.TreeExplainer(xgb)
            self._model["shap_explainer"] = explainer

        shap_vals = explainer.shap_values(X)[0]  # shape: (n_features,)
        shap_dict: dict[str, float] = {
            feat: abs(float(shap_vals[i]))
            for i, feat in enumerate(self._feature_columns)
        }

        # Add isolation forest as a virtual feature for reason mapping
        if iso is not None:
            shap_dict["isolation_forest_score"] = iso_normalized * (1.0 - blend_alpha)

        reasons = shap_values_to_reasons(shap_dict, top_n=3)

        return ScoringResult(
            p=p_fraud,
            reasons=reasons,
            feature_vector_hash=fv.to_hash(self._feature_columns),
            model_version=self._version,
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
