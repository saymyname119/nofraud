# AegisPay model evaluation

The default model scored **0.760270 ROC-AUC** and **0.118666 average precision** on 88,581 later IEEE-CIS transactions. The default score cutoffs flagged 5.02% of these transactions and identified 25.46% of labeled fraud. This is an offline screening experiment. Measuring deployed performance requires outcomes such as chargeback or review labels from the deployment population.

## Dataset and model comparison

The [IEEE-CIS Fraud Detection training data](https://www.kaggle.com/competitions/ieee-fraud-detection/data) contains 590,540 labeled transactions. We joined identities by transaction ID and split by transaction time. The earliest 413,378 rows fit the trees and categorical mappings. The next 88,581 supported early stopping, isotonic calibration and policy selection. The last 88,581 provided the evaluation set, including 3,083 positives (3.48%). Early stopping shares the calibration period. An independent model-selection period would help assess how much this reuse affects calibration.

| Frozen model | ROC-AUC | Average precision | Brier score |
| --- | ---: | ---: | ---: |
| [Historical benchmark](ml/artifact/version.json), xgb+iso-2026.08.25-1558 | 0.846505 | 0.370405 | 0.026033 |
| [Shared payment fields](ml/artifact/serving/version.json), xgb-shared-2026.12.23-1353 | 0.736346 | 0.106266 | 0.032209 |
| [Default card history](ml/artifact/history/version.json), xgb-history-2026.12.23-1404 | 0.760270 | 0.118666 | 0.031906 |

Each row comes from reevaluating the checked-in bundle using its frozen encoders. `pr_auc` in the manifests means scikit-learn average precision. The prevalence reference for average precision is 0.034804. The Brier score measures mean squared probability error, with lower values indicating better performance. Adding history to the shared-fields design increased ROC-AUC by 0.023924 and average precision by 0.012400 on this split.

The historical model relies on anonymous IEEE-CIS counters and time offsets with different meanings from payment activity collected by this application. An earlier implementation filled those fields with live transaction counts, producing unreliable scores. The historical artifact's fitted XGBoost weight is 1.0, so the Isolation Forest has zero influence in that bundle. Its metrics describe an archived offline benchmark. [Feature background](https://developer.nvidia.com/blog/leveraging-machine-learning-to-detect-fraud-tips-to-developing-a-winning-kaggle-solution/)

## What changes a score

The baseline uses card network and type, email domain, device type and a disposable-domain flag. The last flag has zero mean absolute contribution in the default model's [stored training sample](ml/artifact/history/global_shap.json). The history model adds counts over the previous 5 minutes, 1 hour and 24 hours, plus the amount divided by the preceding 24-hour average. With no recent card activity, those counts equal zero and the ratio defaults to one. Changing only the raw amount in that case leaves the default model score unchanged. Other payment methods use this same missing-history representation.

Offline, an eight-field card and address proxy groups prior transactions. The proxy requires `card1`, `card2` and `addr1` and uses five additional fields when available. Each window includes its lower boundary and excludes the event timestamp itself, so simultaneous rows cannot count one another. Earlier holdout payments can inform later payments without using their fraud labels. A total of 43,537 evaluation rows had prior proxy activity within 24 hours. Online, the application links card history by provider card ID and currency. The proxy can accidentally group unrelated instruments or split the same instrument across addresses. Cross-market and non-card performance remain open validation questions.

Explanations use signed TreeSHAP effects from the same XGBoost tree prefix as inference. The code sums effects within each category and lists up to three categories that increased the raw classifier margin. These contributions are measured before probability calibration. A category can reflect a missing value, including a zero history count. The separate customer-velocity rule can request verification even when the model score is low.

## Does the model beat a simple rule?

On the same 88,581 later rows, rank the top 4,429 payments (5% rounded down). Break remaining ties by stable row order. A five-minute proxy-card count alone surfaced **137** labeled frauds. Breaking count ties by higher amount relative to the 24-hour mean surfaced **148**. Ranking by raw XGBoost score surfaced **784**. The count boundary was one earlier payment, shared by 4,925 rows. The tie policy matters. These are two simple baselines, with no claim of optimality.

The five-prior-payment rule merits separate scrutiny. **1,017** rows had at least five earlier proxy-card payments in five minutes. **None** had a fraud label. Adding that rule to score-only screening would have added **1,015** reviews and zero additional labeled frauds, raising total screening from 4,446 to **5,461**. This experiment excludes email identity, equal-time arrivals, the breaker and other policy layers. The result cannot establish performance on merchant traffic. The gateway override now requires explicit opt-in. The mock workflow keeps it available for demonstrations.

Run the default evaluation below and inspect the `fixed_budget_fraud_found` and `proxy_card_rule_impact` sections. The ranking uses raw scores and an exact budget. The policy replay uses calibrated cutoffs.

## How review thresholds were chosen

The former amount tiers flagged very few labeled cases when applied directly to unconverted source amounts. This motivated a capacity-based experiment. The target rates are engineering assumptions for the demo. The procedure uses only calibration scores and pools all amounts. For each target, it selects the observed score with the closest fraction at or above it. Tied scores receive the same treatment. Equal errors favor fewer flags.

| Cutoff | Target | Score at or above | Calibration workload | Later workload |
| --- | ---: | ---: | ---: | ---: |
| VERIFY or HOLD | 5% | 0.1534309983253479 | 4,047 (4.57%) | 4,446 (5.02%) |
| HOLD | 1% | 0.22198952734470367 | 993 (1.12%) | 1,239 (1.40%) |

Isotonic calibration creates groups of equal scores. In calibration, 955 payments share the HOLD cutoff. Excluding that group would reduce HOLD from 993 to 38. Actual workloads can exceed either target. The [configuration](config.yaml) encodes these cutoffs as a single amount band and a VERIFY-to-HOLD ratio of 0.6911632281062583.

| Holdout decision from score alone | All rows | Fraud labels | Other labels |
| --- | ---: | ---: | ---: |
| CAPTURE | 84,135 | 2,298 | 81,837 |
| VERIFY | 3,207 | 513 | 2,694 |
| HOLD | 1,239 | 272 | 967 |
| Total | 88,581 | 3,083 | 85,498 |

Combined screening precision was **785 / 4,446 = 17.66%** and recall was **785 / 3,083 = 25.46%**. The policy missed 2,298 positives and flagged 3,661 negatives. The count excludes velocity overrides, lists, the breaker, shadow mode and gateway outcomes.

The earlier three-tier experiment applied raw IEEE-CIS amounts to cutoffs of 0.77 through 500, 0.17 through 5,000 and 0.50 above 5,000, with VERIFY at 60% of each threshold. It flagged 203 rows including 19 positives, giving 9.36% precision and 0.62% recall. The new cutoffs require substantially more review capacity. The source data supplies no validated INR conversion. The old policy's evaluation informed the redesign, so a fresh future period would provide a stronger independent test.

## Verify the frozen artifacts

Install the repository requirements and place `train_transaction.csv` and `train_identity.csv` in a local folder. From the repository root, run the following commands.

```powershell
$dataDir = 'C:/datasets/ieee-fraud-detection'
python -m ml.evaluate --data-dir $dataDir --check
python -m ml.evaluate --data-dir $dataDir --artifact-dir ml/artifact/serving --check
python -m ml.evaluate --data-dir $dataDir --artifact-dir ml/artifact --check
```

The evaluator checks each digest before loading its pickle, validates metadata and fitted feature order, and compares the recomputed metrics to the manifest within 0.000001. The default bundle also checks the configured cutoffs against the calibration procedure. The manifest verifies consistency within a bundle. Use pickle files and manifests from a trusted source.

## Reproduce training

Use separate output folders to preserve the verified artifacts. Fitting writes model bundles and leaves application policy settings alone.

```powershell
python -m ml.train_history --data-dir $dataDir --output-dir build/history
python -m ml.train_serving --data-dir $dataDir --output-dir build/serving
python -m ml.evaluate --data-dir $dataDir --artifact-dir build/history --check
```

The active classifier uses 160 maximum boosting rounds, depth 3, a learning rate of 0.08, a 0.9 row sample, training-set class weighting, 20 rounds of early-stopping patience and random seed 42. Training versions include timestamps. The legacy `ml/train.py` command writes the historical benchmark path and now fits encoders on training rows only. The evaluation commands above are read-only by default. Only an explicit `--update` on a full history run rewrites the policy using calibration scores.
