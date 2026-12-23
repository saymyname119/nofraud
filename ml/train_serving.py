"""Train on fields with a matching representation in IEEE-CIS and live payments."""

import argparse
from pathlib import Path

from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from xgboost import XGBClassifier

from app.scoring.features import SERVING_FEATURE_COLUMNS
from ml.train import ARTIFACT_DIR, build_features, compute_global_shap, load_data, save_artifact, time_split


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, help="Folder with the IEEE-CIS training CSVs")
    parser.add_argument("--output-dir", type=Path, default=ARTIFACT_DIR / "serving")
    args = parser.parse_args()

    raw = load_data(data_dir=args.data_dir)
    train, y_train, calibration, y_cal, test, y_test = time_split(raw, raw, raw["isFraud"].astype(int))
    X_train, encoders = build_features(train)
    encoders = {key: encoders[key] for key in (
        "card4_encoder", "card6_encoder", "email_domain_encoder", "device_type_encoder",
    )}
    X_cal, _ = build_features(calibration, fitted_encoders=encoders)
    X_test, _ = build_features(test, fitted_encoders=encoders)
    X_train = X_train[SERVING_FEATURE_COLUMNS]
    X_cal = X_cal[SERVING_FEATURE_COLUMNS]
    X_test = X_test[SERVING_FEATURE_COLUMNS]

    classifier = XGBClassifier(
        objective="binary:logistic", eval_metric="aucpr", n_estimators=160,
        max_depth=3, learning_rate=0.08, subsample=0.9,
        scale_pos_weight=(len(y_train) - int(y_train.sum())) / int(y_train.sum()),
        early_stopping_rounds=20, random_state=42, n_jobs=4,
    )
    classifier.fit(X_train, y_train, eval_set=[(X_cal, y_cal)], verbose=False)
    calibrator = IsotonicRegression(out_of_bounds="clip").fit(
        classifier.predict_proba(X_cal)[:, 1], y_cal,
    )
    scores = calibrator.predict(classifier.predict_proba(X_test)[:, 1])
    metrics = {
        "roc_auc": float(roc_auc_score(y_test, scores)),
        "pr_auc": float(average_precision_score(y_test, scores)),
        "brier": float(brier_score_loss(y_test, scores)),
    }
    print(f"Serving model holdout ({len(y_test):,} rows): {metrics}")
    save_artifact(
        classifier, None, None, None, 1.0, calibrator, "isotonic",
        encoders, metrics, compute_global_shap(classifier, X_train), "transaction_csv",
        artifact_dir=args.output_dir, feature_columns=SERVING_FEATURE_COLUMNS,
        version_prefix="xgb-shared",
    )


if __name__ == "__main__":
    main()
