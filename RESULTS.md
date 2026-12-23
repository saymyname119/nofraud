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
| Historical IEEE-CIS benchmark, xgb+iso-2026.08.25-1558 | 0.846505 | 0.370405 | 0.026033 |
| Historical full-data retraining run | 0.837674 | 0.339021 | 0.027059 |
| Shared payment fields baseline, xgb-shared-2026.12.23-1353 | 0.736346 | 0.106266 | 0.032209 |
| Default card-history model, xgb-history-2026.12.23-1404 | 0.760270 | 0.118666 | 0.031906 |

The [historical artifact](ml/artifact/version.json) uses IEEE-CIS anonymized counters and time offsets. Those columns were previously populated with defined live payment counts and time intervals in the app. The two feature sets describe different activity, which caused the sample payment burst to score lower in a controlled comparison. The six prior payments had been passed through correctly. [IEEE-CIS feature description](https://developer.nvidia.com/blog/leveraging-machine-learning-to-detect-fraud-tips-to-developing-a-winning-kaggle-solution/)

The [shared payment fields baseline](ml/artifact/serving/version.json) uses card network, card type, email domain, device type, and a disposable-domain indicator. The [card-history model](ml/artifact/history/version.json) adds counts of strictly earlier payments over 5 minutes, 1 hour, and 24 hours, plus the ratio of the current amount to the mean of earlier amounts over 24 hours. Categorical mappings were fitted on the training split. The dashboard shows the model probability and the separate review policy outcome.

IEEE-CIS omits verified customer and card identifiers. Training histories group real transactions using anonymized card and address attributes as a proxy. Each row uses earlier timestamps only. No fraud labels are used to build the history features. Of the 88,581 holdout payments, 43,537 had at least one earlier matching payment within 24 hours. Online histories use the gateway card ID and currency, so the linkage differs from the offline proxy.

These are offline discrimination and calibration metrics. The dashboard reports recorded hold volume, verification counts, and decision volume. Measuring real payment outcomes requires chargeback or review labels.

## Reproduce a training run

With the Python requirements installed, place the Kaggle training CSVs in a folder. To train the card-history model:

```powershell
python -m ml.train_history --data-dir 'C:/datasets/ieee-fraud-detection' --output-dir 'ml/artifact/history'
```

Run `python -m ml.train_serving --data-dir 'C:/datasets/ieee-fraud-detection'` to reproduce the shared payment fields baseline.

To reproduce the historical benchmark, run the legacy pipeline in a separate working copy:

```powershell
python ml/train.py --data-dir 'C:/datasets/ieee-fraud-detection'
```

The command writes a replacement model and metadata to `ml/artifact/`. The full-data run used the default three XGBoost search trials and evaluated the last 15% of dated transactions. Use `--synthetic` only for an explicitly synthetic development run.

To inspect the historical benchmark's simulated policy without updating the YAML configuration:

```powershell
python ml/evaluate.py --data-dir 'C:/datasets/ieee-fraud-detection' --no-update
```

The cost sweep models holds and captures with configured friction, review cost, efficacy, and recovery assumptions. It selects and compares cutoff policies on the same data, so its cost difference is an exploratory estimate.
