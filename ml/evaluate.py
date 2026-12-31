"""Verify frozen IEEE-CIS models and compare policies on a chronological holdout."""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
import yaml

from app.config import get_amount_thresholds, get_verify_threshold_ratio
from app.scoring.features import CATEGORICAL_COLUMNS, HISTORY_MODEL_COLUMNS, FEAT_AMOUNT
from app.scoring.history import HISTORY_5MIN, HISTORY_24HR, HISTORY_RATIO
from app.scoring.model import load_verified_artifact
from ml.train import ARTIFACT_DIR, build_features, load_data, time_split, blend_scores
from ml.train_history import PROXY_COLUMNS, ieee_history_features
from ml.train_serving import holdout_metrics

logger = logging.getLogger(__name__)
CONFIG_PATH = ROOT / "config.yaml"


def load_artifact(artifact_dir: Path = ARTIFACT_DIR) -> dict:
    return load_verified_artifact(artifact_dir / "model.pkl", artifact_dir / "version.json")


def predict_split(artifact, features):
    """Apply the original model, optional anomaly blend and calibration."""
    columns = artifact["feature_columns"]
    scores = artifact["xgb"].predict_proba(features[columns])[:, 1]
    alpha = artifact["blend_alpha"]
    if artifact.get("iso") is not None and alpha < 1:
        numeric = [col for col in columns if col not in CATEGORICAL_COLUMNS]
        iso_scores = artifact["iso"].score_samples(features[numeric].to_numpy())
        scores = blend_scores(scores, iso_scores, artifact["iso_mean"], artifact["iso_std"], alpha)
    calibrator = artifact["calibrator"]
    if artifact["calibrator_type"] == "platt":
        return calibrator.predict_proba(scores.reshape(-1, 1))[:, 1]
    return calibrator.predict(scores)


def evaluation_splits(artifact, fast=False, synthetic=False, data_dir=None):
    """Rebuild history before splitting so earlier transactions remain visible."""
    history = artifact["feature_columns"] == HISTORY_MODEL_COLUMNS
    if history and (fast or synthetic):
        raise ValueError("Card-history verification requires the complete chronological data")
    raw = load_data(fast=fast, force_synthetic=synthetic, data_dir=data_dir,
                    extra_transaction_columns=PROXY_COLUMNS if history else ())
    _, train_y, cal, cal_y, test, test_y = time_split(raw, raw, raw["isFraud"].astype(int))
    recent = ieee_history_features(raw) if history else None

    def transform(rows):
        features, _ = build_features(rows, fitted_encoders=artifact)
        return features.join(recent) if history else features

    return len(train_y), (transform(cal), cal_y), (transform(test), test_y)


def get_test_predictions(artifact: dict, fast=False, synthetic=False, data_dir=None):
    _, _, (test, labels) = evaluation_splits(artifact, fast, synthetic, data_dir)
    return predict_split(artifact, test), labels.to_numpy(), test[FEAT_AMOUNT].to_numpy()


def nearest_rate_cutoff(scores: np.ndarray, target_rate: float) -> float:
    """Choose one observed score. Ties stay together and equal errors favor fewer flags."""
    scores = np.asarray(scores, dtype=np.float64)
    if scores.ndim != 1 or not scores.size or not np.isfinite(scores).all():
        raise ValueError("Expected a nonempty vector of finite calibration scores")
    if not 0 < target_rate < 1 or scores.min() < 0 or scores.max() > 1:
        raise ValueError("Invalid target rate or probabilities")
    values, sizes = np.unique(scores, return_counts=True)
    cumulative = np.cumsum(sizes[::-1])
    best = np.argmin(np.abs(cumulative - target_rate * len(scores)))
    return float(values[::-1][best])


def review_cutoffs(calibration_scores: np.ndarray) -> tuple[float, float]:
    """Approximate 5% combined review and 1% hold on calibration scores only."""
    verify = nearest_rate_cutoff(calibration_scores, 0.05)
    hold = nearest_rate_cutoff(calibration_scores, 0.01)
    if not 0 < verify < hold:
        raise ValueError("Calibration scores cannot distinguish the two review bands")
    return verify, hold


def screening_report(scores, labels, verify_cutoff, hold_cutoff):
    """Evaluate fixed thresholds, excluding velocity and all other policy overrides."""
    labels = np.asarray(labels)
    scores = np.asarray(scores, dtype=np.float64)
    screened = scores >= verify_cutoff
    hold = scores >= hold_cutoff
    positives = int(labels.sum())

    def summary(mask):
        flagged = int(mask.sum())
        true_positives = int(labels[mask].sum())
        return {
            "count": flagged,
            "labeled_fraud": true_positives,
            "fraction": flagged / len(labels),
            "precision": true_positives / flagged if flagged else None,
            "recall": true_positives / positives if positives else None,
        }

    return {
        "CAPTURE": summary(~screened),
        "VERIFY": summary(screened & ~hold),
        "HOLD": summary(hold),
        "combined_review": summary(screened),
    }


def fixed_budget_comparison(features, raw_scores, labels):
    """Compare ranking policies at identical workload, using row order for remaining ties."""
    labels = np.asarray(labels)
    budget = len(labels) // 20
    recent = features[HISTORY_5MIN].to_numpy()
    relative = features[HISTORY_RATIO].to_numpy()
    by_activity = np.argsort(-recent, kind="stable")
    by_activity_and_amount = np.lexsort((-relative, -recent))
    by_model = np.argsort(-np.asarray(raw_scores), kind="stable")

    def found(order):
        return int(labels[order[:budget]].sum())

    return {
        "review_budget": budget,
        "five_minute_count_only": found(by_activity),
        "count_then_amount_ratio": found(by_activity_and_amount),
        "raw_xgboost": found(by_model),
        "count_at_boundary": int(recent[by_activity[budget - 1]]) if budget else None,
        "count_ties_at_boundary": int((recent == recent[by_activity[budget - 1]]).sum()) if budget else 0,
        "five_or_more_prior": int((recent >= 5).sum()),
        "fraud_with_five_or_more_prior": int(labels[recent >= 5].sum()),
    }


def card_rule_impact(features, scores, labels, verify_cutoff, limit):
    """Isolate incremental proxy-card review. Customer email identities are unavailable."""
    already_screened = np.asarray(scores) >= verify_cutoff
    burst = features[HISTORY_5MIN].to_numpy() >= limit
    added = burst & ~already_screened
    return {
        "prior_count_limit": limit,
        "extra_reviews": int(added.sum()),
        "extra_labeled_fraud": int(np.asarray(labels)[added].sum()),
        "total_screened": int((already_screened | burst).sum()),
    }


def prior_amount_policy(scores, labels, amounts):
    """Reconstruct the earlier tier experiment in unconverted source amount units."""
    hold = np.select([amounts <= 500, amounts <= 5000], [0.77, 0.17], default=0.50)
    return screening_report(scores, labels, hold * 0.6, hold)


def expected_cost_scalar(p: float, amount: float, hold: bool, cost_params: dict) -> float:
    """Expected cost for one transaction given action (hold vs allow)."""
    L = amount * (1 - cost_params["recovery_rate"])
    F = cost_params["friction_cost"]
    c = cost_params["review_cost"]
    h = cost_params["hold_efficacy"]
    if hold:
        # Cost of holding: some fraud still slips through, plus friction and review cost
        return p * (1 - h) * L + (1 - p) * F + c
    else:
        # Cost of allowing: expected fraud loss
        return p * L


def sweep_threshold_for_bucket(
    p_fraud: np.ndarray,
    amounts: np.ndarray,
    cost_params: dict,
    n_thresholds: int = 50,
) -> float:
    """
    Sweep thresholds ∈ [0,1] for transactions in this amount bucket.
    Pick the threshold that minimises total expected cost on the validation set.
    """
    thresholds = np.linspace(0.01, 0.99, n_thresholds)
    best_thresh = thresholds[0]
    best_cost = float("inf")

    for thresh in thresholds:
        holds = p_fraud >= thresh
        total_cost = sum(
            expected_cost_scalar(float(p), float(a), bool(h), cost_params)
            for p, a, h in zip(p_fraud, amounts, holds)
        )
        if total_cost < best_cost:
            best_cost = total_cost
            best_thresh = float(thresh)

    return round(best_thresh, 3)


def run_sweep(p_fraud: np.ndarray, amounts: np.ndarray) -> list[dict]:
    """
    Run the cost sweep for each amount bucket.
    Returns the threshold table as a list of dicts (matching config.yaml format).
    """
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    cost_params = cfg["cost_params"]

    logger.info(f"Running cost sweep on {len(p_fraud):,} validation transactions...")

    thresholds = []
    prev_max = 0.0

    for bucket in get_amount_thresholds():
        max_amt = bucket["max_amount"]
        # Mask to this bucket (> prev_max, <= max_amt)
        bucket_mask = (amounts > prev_max) & (
            amounts <= max_amt if max_amt != float("inf") else np.ones(len(amounts), dtype=bool)
        )

        if bucket_mask.sum() < 10:
            logger.warning(f"Bucket max={max_amt}: only {bucket_mask.sum()} samples, keeping configured threshold")
            thresh = float(bucket["min_fraud_prob"])
        else:
            thresh = sweep_threshold_for_bucket(
                p_fraud[bucket_mask], amounts[bucket_mask], cost_params=cost_params
            )

        label = f"{int(prev_max):,}–{int(max_amt):,}" if max_amt != float("inf") else f"{int(prev_max):,}+"
        logger.info(f"  Bucket {label}: optimal threshold = {thresh:.3f}")

        thresholds.append({
            "max_amount": max_amt,
            "min_fraud_prob": thresh,
        })
        prev_max = max_amt

    return thresholds


def update_config(verify: float, hold: float) -> None:
    """Persist an explicitly requested calibration-split policy update."""
    cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    cfg["thresholds"]["amount_buckets"] = [{"max_amount": float("inf"), "min_fraud_prob": hold}]
    cfg["thresholds"]["verify_threshold_ratio"] = verify / hold
    CONFIG_PATH.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-dir", type=Path, default=ARTIFACT_DIR / "history")
    parser.add_argument("--fast", action="store_true", help="Use a 10% development sample for legacy models")
    parser.add_argument("--synthetic", action="store_true", help="Use synthetic legacy development data")
    parser.add_argument("--data-dir", type=Path, help="Folder containing the IEEE-CIS training CSVs")
    parser.add_argument("--check", action="store_true", help="Require agreement with stored metrics")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--update", action="store_true", help="Write the pooled calibration cutoffs to config.yaml")
    group.add_argument("--no-update", action="store_true", help="Leave config.yaml unchanged (default)")
    args = parser.parse_args()
    if (args.update or args.check) and (args.synthetic or args.fast):
        parser.error("Verification and policy updates require the complete labeled dataset")

    artifact = load_artifact(args.artifact_dir)
    train_size, (cal, cal_labels), (test, labels) = evaluation_splits(
        artifact, args.fast, args.synthetic, args.data_dir,
    )
    history = artifact["feature_columns"] == HISTORY_MODEL_COLUMNS
    if args.update and not history:
        parser.error("Only the history model can set the application policy")
    if history:
        calibration_scores = predict_split(artifact, cal)
        verify, hold = review_cutoffs(calibration_scores)

    scores = predict_split(artifact, test)
    metrics = holdout_metrics(labels, scores)
    report = {
        "version": artifact["version"],
        "data": "synthetic" if args.synthetic else "sample" if args.fast else "CSV",
        "train_rows": train_size,
        "calibration_rows": len(cal_labels),
        "holdout_rows": len(labels),
        "holdout_fraud": int(labels.sum()),
        "prevalence": float(labels.mean()),
        "metrics": metrics,
    }
    if history:
        report["cutoffs"] = {"verify": verify, "hold": hold, "verify_threshold_ratio": verify / hold}
        report["calibration"] = screening_report(calibration_scores, cal_labels, verify, hold)
        report["holdout"] = screening_report(scores, labels, verify, hold)
        report["prior_amount_policy"] = prior_amount_policy(scores, labels, test[FEAT_AMOUNT].to_numpy())
        report["prior_proxy_activity_24h"] = int((test[HISTORY_24HR] > 0).sum())
        raw_scores = artifact["xgb"].predict_proba(test[artifact["feature_columns"]])[:, 1]
        report["fixed_budget_fraud_found"] = fixed_budget_comparison(test, raw_scores, labels)
        # Keep the research benchmark fixed even when a merchant changes policy.
        report["proxy_card_rule_impact"] = card_rule_impact(test, scores, labels, verify, 5)
    print(json.dumps(report, indent=2, allow_nan=False))
    if args.check:
        for metric, value in metrics.items():
            if not np.isclose(value, artifact["metrics"][metric], atol=1e-6, rtol=0):
                raise SystemExit(f"Frozen holdout mismatch for {metric}")
        if history and args.artifact_dir.resolve() == (ARTIFACT_DIR / "history").resolve():
            bands = get_amount_thresholds()
            if len(bands) != 1 or bands[0]["max_amount"] != float("inf"):
                raise SystemExit("Configured policy must pool amounts to reproduce the reported cutoffs")
            configured_hold = bands[0]["min_fraud_prob"]
            configured_verify = configured_hold * get_verify_threshold_ratio()
            if (configured_verify, configured_hold) != (verify, hold):
                raise SystemExit("Configured cutoffs differ from the calibration result")
    if args.update:
        update_config(verify, hold)


if __name__ == "__main__":
    main()
