# AegisPay model evaluation

The metrics below were reproduced on the final chronological split of the labeled [IEEE-CIS Fraud Detection training data](https://www.kaggle.com/competitions/ieee-fraud-detection/data), using the categorical encoders stored with each model.

| Dataset | Transactions |
| --- | ---: |
| Full labeled data | 590,540 |
| Model training | 413,378 |
| Calibration | 88,581 |
| Held-out evaluation | 88,581 |
| Held-out transactions labeled fraud | 3,083 |

| Model | ROC-AUC | Average precision | Brier score |
| --- | ---: | ---: | ---: |
| Bundled artifact, xgb+iso-2026.08.25-1558 | 0.846505 | 0.370405 | 0.026033 |
| Separate full-data retraining run | 0.837674 | 0.339021 | 0.027059 |

The bundled model uses isotonic calibration and an XGBoost blend weight of 1.0. Its version, metrics, and artifact SHA-256 are recorded in [the manifest](ml/artifact/version.json). [Global SHAP values](ml/artifact/global_shap.json) are mean absolute contributions from 500 training rows sampled with seed 42 and scored with the bundled XGBoost model. The three largest in that sample were C5 (0.5732), transaction amount (0.2667), and D2 (0.2606).

These are offline discrimination and calibration metrics. The serving pipeline derives velocity from Razorpay events, while the Kaggle pipeline uses anonymized dataset features as proxies. The dashboard reports recorded hold volume, verification counts, and decision volume. Actual payment outcomes would require chargeback or review labels.

## Reproduce a training run

In a separate working copy with the Python requirements installed, place the Kaggle training CSVs in a folder and run:

```powershell
python ml/train.py --data-dir 'C:/datasets/ieee-fraud-detection'
```

The command writes a replacement model and metadata to `ml/artifact/`. The full-data run used the default three XGBoost search trials and evaluated the last 15% of dated transactions. Use `--synthetic` only for an explicitly synthetic development run.

To inspect the simulated policy without updating the YAML configuration:

```powershell
python ml/evaluate.py --data-dir 'C:/datasets/ieee-fraud-detection' --no-update
```

The cost sweep models holds and captures with configured friction, review cost, efficacy, and recovery assumptions. It selects and compares cutoff policies on the same data, so its cost difference is an exploratory estimate.
