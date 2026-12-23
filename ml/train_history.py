"""Train from chronological histories reconstructed from real IEEE-CIS transactions."""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from app.scoring.features import HISTORY_MODEL_COLUMNS
from app.scoring.history import HISTORY_24HR, HISTORY_DEFAULTS, HISTORY_RATIO, HISTORY_WINDOWS
from ml.train import ARTIFACT_DIR, compute_global_shap, load_data, save_artifact
from ml.train_serving import fit_serving_model, holdout_metrics, serving_splits

# The public dataset has no verified instrument ID. Use a conservative proxy
# for training groups only. The combined key is never a model input.
PROXY_COLUMNS = ("card1", "card2", "card3", "card4", "card5", "card6", "addr1", "addr2")
REQUIRED_PROXY_COLUMNS = ["card1", "card2", "addr1"]


def ieee_history_features(raw: pd.DataFrame) -> pd.DataFrame:
    """Build each row from strictly earlier payments in its inferred group."""
    feature_data = {
        column: np.full(len(raw), default, dtype=np.float32)
        for column, default in HISTORY_DEFAULTS.items()
    }
    candidates = raw.loc[:, [*PROXY_COLUMNS, "TransactionDT", "TransactionAmt"]].reset_index(drop=True)
    known = candidates[REQUIRED_PROXY_COLUMNS].notna().all(axis=1)
    eligible = candidates.loc[known].sort_values("TransactionDT", kind="stable")
    groups = eligible.groupby(list(PROXY_COLUMNS), sort=False, dropna=False).indices
    positions = eligible.index.to_numpy()
    times = eligible["TransactionDT"].to_numpy(dtype=np.int64)
    amounts = eligible["TransactionAmt"].to_numpy(dtype=np.float64)

    for group in groups.values():
        if len(group) < 2:
            continue
        rows = positions[group]
        group_times = times[group]
        group_amounts = amounts[group]
        before = np.searchsorted(group_times, group_times, side="left")
        starts = {
            column: np.searchsorted(group_times, group_times - seconds, side="left")
            for column, seconds in HISTORY_WINDOWS.items()
        }
        for column, start in starts.items():
            feature_data[column][rows] = before - start

        start_24hr = starts[HISTORY_24HR]
        recent_count = before - start_24hr
        prefix = np.concatenate(([0.0], np.cumsum(group_amounts)))
        recent_amount = prefix[before] - prefix[start_24hr]
        feature_data[HISTORY_RATIO][rows] = np.divide(
            group_amounts * recent_count,
            recent_amount,
            out=np.ones_like(group_amounts),
            where=recent_amount > 0,
        )
    return pd.DataFrame(feature_data, index=raw.index)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, help="Folder with the IEEE-CIS training CSVs")
    parser.add_argument("--output-dir", type=Path, default=ARTIFACT_DIR / "history")
    args = parser.parse_args()

    raw = load_data(data_dir=args.data_dir, extra_transaction_columns=PROXY_COLUMNS)
    history = ieee_history_features(raw)
    splits, encoders = serving_splits(raw)
    train, calibration, test = [
        (features.join(history).loc[:, HISTORY_MODEL_COLUMNS], labels)
        for features, labels in splits
    ]
    model, calibrator = fit_serving_model(train, calibration)
    X_test, y_test = test
    scores = calibrator.predict(model.predict_proba(X_test)[:, 1])
    metrics = holdout_metrics(y_test, scores)
    print(f"History-model holdout ({len(y_test):,} rows): {metrics}")
    print(f"Holdout rows with prior proxy activity in 24h: {int((X_test[HISTORY_24HR] > 0).sum()):,}")
    save_artifact(
        model, None, None, None, 1.0, calibrator, "isotonic",
        encoders, metrics, compute_global_shap(model, train[0]), "ieee_cis_card_address_proxy_history",
        artifact_dir=args.output_dir, feature_columns=HISTORY_MODEL_COLUMNS,
        version_prefix="xgb-history",
    )


if __name__ == "__main__":
    main()
