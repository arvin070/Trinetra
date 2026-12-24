# Module 07 test report: Behaviour Analysis Agent

Date: 2026-12-23. Python 3.13.18. All data synthetic (`dfap.trinetra.behaviour.synthetic`).

## Results

| Suite | Result |
|---|---|
| `tests/test_trinetra_behaviour.py` (new) | 18 passed (3 consecutive runs) |
| M04 and M06 suites (tests adjusted for A09 becoming operational) | passed |
| M05 entity resolution suites after the identical-mention fix | 76 passed |
| **Full regression** `pytest tests` | **1130 passed**, 0 failed (660.6 s); baseline before M07 was 1112 |
| Frontend `node --test` | 3 passed |

## Coverage of the M07 requirements

| Requirement | Test |
|---|---|
| Evidence-backed, coverage-aware features | `test_features_are_evidence_backed_and_coverage_aware` |
| Baselines report insufficient data; the sparse subject gets no findings | `test_baselines_report_insufficient_data_instead_of_inventing` |
| No single-interval test on heavy-tailed values | `test_value_features_are_not_tested_per_interval` |
| True changes detected, stable subjects quiet (normal variation) | `test_true_changes_detected_and_stable_subjects_mostly_quiet` |
| Missing data is not read as a decrease | `test_missing_evidence_is_not_read_as_a_decrease` |
| False-positive control under a collection change | `test_collection_change_is_reported_as_uncertain` |
| Periodic patterns and recurring sequences (binomial-tested) | `test_periodicity_and_recurring_sequences` |
| Explainability, evidence hashes, no prohibited wording | `test_findings_are_explainable_and_evidence_backed` |
| Prohibited inference guard (5 cases) | `test_prohibited_inference_is_rejected` |
| Incremental reuse, immutable versions, stale ER pin refused | `test_incremental_runs_reuse_unchanged_subjects` |
| Requires ER; case authorization; forged credential | `test_requires_entity_resolution_and_case_access` |
| M04 registration, DAG order, events, context | `test_orchestration_integration` |
| API: auth, 403, subjects, features, visualization contract, findings, validation | `test_api_routes` |
| Labeled evaluation targets | `test_labeled_evaluation_targets` |

## Labeled evaluation

Source: [M07_evaluation.json](M07_evaluation.json). Five seeds per scenario. Each run has 12 stable,
3 increased, 2 decreased, 1 sparse and 1 sequence subject over 16 weeks.

| Scenario | Detection | Stable subjects with an INFERRED change | Sequence recovered | Runtime per run |
|---|---:|---:|---:|---:|
| clean | 1.00 | 0.033 | 5/5 | 0.87–0.99 s |
| CDR missing in weeks 5–6 | 0.72 | 0.017 | 5/5 | 0.64–0.84 s |
| second operator from week 9 | 0.96 | 0.017 | 5/5 | 1.03–1.21 s |
| change ×2 | 0.96 | 0.033 | 5/5 | 0.74–0.85 s |

## Defects found and fixed during M07

| Defect | Fix |
|---|---|
| Amount deviations against zero- or MAD-free baselines | No per-interval tests on value features |
| Chance co-occurring call/payment pairs reported as sequences | Binomial test against the chance share, Bonferroni over pairs |
| The final, partly covered week read as a decrease | Partially covered edge intervals excluded |
| Total call duration produced false decreases | Replaced by mean duration per call |
| A second operator's data made stable subjects look changed | Records from a new evidence source → UNCERTAIN, naming the source |
| M05: about 1.2 GB per ER run on high-volume subjects | Identical-mention collapse (see the M05 test report) |

## Limitations

Synthetic evaluation only. Hours are UTC. Detection power drops with missing collection.
