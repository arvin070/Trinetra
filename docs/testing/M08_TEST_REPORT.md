# Module 08 test report: Anomaly Detection Agent

Date: 2026-12-23. Python 3.13.18. All data synthetic (`dfap.trinetra.anomaly.synthetic`).

## Results

| Suite | Result |
|---|---|
| `tests/test_trinetra_anomaly.py` (new) | 21 passed (3 consecutive runs, about 35 s each) |
| M04, M06 and M07 suites (assertions updated: A10 is operational, so the pending example and the BLOCKED step move to timeline reconstruction) | passed |
| **Full regression** `pytest tests` | **1151 passed**, 0 failed (656.5 s); baseline before M08 was 1130 |
| Frontend `node --test` | 3 passed |
| pyflakes on `dfap/trinetra/anomaly/` and the new test file | clean |

## Coverage of the M08 requirements

| Requirement | Test |
|---|---|
| Unified framework, registry, policy validation, model records | `test_registry_policy_and_model_records` |
| Robust statistics with tied values (MAD = 0) | `test_robust_z_handles_tied_values` |
| Per-subject scale (distribution differences); insufficient data | `test_value_outliers_use_each_subjects_own_scale` |
| Statistical detection on injected values | `test_value_detectors_find_injected_values` |
| Bursts, pass-through sequences, daily frequency with weekday seasonality | `test_burst_pass_through_and_daily_frequency` |
| Missing observations are not zeros | `test_daily_frequency_ignores_days_without_evidence`, `test_burst_requires_history` |
| ML detectors: transient fit, explanations, abstention | `test_machine_learning_detectors_are_transient_and_abstain` |
| Graph anomalies explained without inferring wrongdoing | `test_graph_detectors_explain_without_inferring_wrongdoing` |
| Explainability: score ≠ probability, model id, evidence hashes | `test_every_anomaly_is_explained_and_evidence_backed` |
| No labelling of individuals (5 cases) | `test_labelling_language_is_rejected` |
| Review queue, accept/reject/more review, history, FP tracking, human only, append-only | `test_investigator_review_queue_and_false_positive_tracking` |
| Versions, delta, reviews carried over, drift, model registry, no case training, stale ER | `test_incremental_versions_reviews_carry_over_and_drift` |
| Requires ER; case isolation; authentication | `test_requires_resolution_and_case_access` |
| M04 registration, DAG order, events, context, API through orchestration | `test_orchestration_integration` |
| API: filters, detail, summary, models, queue, reviews, feedback, validation | `test_api_routes` |
| Labeled targets (seed 3) | `test_labeled_evaluation_targets` |

## Labeled evaluation and benchmarking

See [M08_MODEL_EVALUATION.md](M08_MODEL_EVALUATION.md), which covers 5 scenarios × 3 seeds, threshold sweeps and performance. Results at the default policy, clean scenario:

* **ROBUST_MAD:** P 0.93, R 0.90.
* **TRANSACTION_BURST, PASS_THROUGH, GRAPH_STRUCTURE:** F1 1.0.
* **DAILY_FREQUENCY:** P 0.86, R 1.0.
* **LOF:** P 0.52, R 0.92. All of its false positives carry another injected anomaly.
* **RELATIONSHIP_NOVELTY:** P 0.5, R 0.5.

Service run time: 0.76 s for 12.4k records and 3.41 s for 48.9k records.

## Defects found and fixed during M08

| Defect | Fix |
|---|---|
| With more than half the values tied, MAD = 0, and the reused `robust_z_score` fell back to a standard deviation inflated by the outliers themselves, which hid graph hubs | `robust_z_all` falls back to 1.2533 × the mean absolute deviation |
| A z-score chosen on single-outlier data lost 65 % of its recall with three outliers per subject (masking) | Added the repeated-outlier scenario; selected ROBUST_MAD |
| DAILY_FREQUENCY at α 0.01: precision 0.46 | α 0.001 (precision 0.86, same recall) |
| RARE_HOUR precision ≈ 0.02 | Disabled by default; available by policy |
| Synthetic IPDR without an IMEI made M05 score every name-only pair (25k review items, 75 MB per run) | Data carries IMEI, as mobile IPDR does; the M05 behaviour is recorded as a limitation |

## Limitations

* Synthetic data only, with strong injected patterns.
* With 3 seeds, individual rates are coarse.
* See the architecture document, §10.
