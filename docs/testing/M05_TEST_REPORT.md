# Module 05 test report — Entity Resolution Agent

Date: 2026-12-23. Host: Linux x86-64, 12 cores, 15 GB RAM, Python 3.13.18 (project `venv/`).
Data: synthetic only.

## Results

| Run | Command | Result |
|---|---|---|
| Before M05 (baseline; M01–M04) | `venv/bin/python -m pytest tests -q -p no:cacheprovider` | **1045 passed**, 0 failed, 573.7 s |
| New M05 suite | `pytest tests/test_trinetra_entity_resolution_m05.py` | **53 passed** |
| Existing ER suite (unchanged expectations) | `pytest tests/test_trinetra_entity_resolution.py` | **23 passed** |
| All TRINETRA suites (M01–M05) and the compatibility gate | `pytest tests/test_trinetra_*.py tests/test_foundation_compatibility.py` | **283 passed**, 0 failed, 15.8 s |
| Earlier ER safety benchmark | `scripts/evaluate_trinetra_entity_resolution.py` | precision 1.0 and false-merge rate 0 on all five runs (unchanged) |
| Fusion benchmark (M03 non-regression) | `scripts/evaluate_trinetra_fusion.py` | unchanged: 0 false correlations; held-out Brier 0.142 → 0.097 |
| **Full regression after M05** | `venv/bin/python -m pytest tests -q -p no:cacheprovider` | **1098 passed**, 0 failed, 0 errors, 0 skipped, 737 warnings, 578.3 s |

1098 − 1045 = 53 new tests. No existing test was deleted, skipped or weakened. The 23 existing ER tests pass with their original
assertions. The `probability` key they read is kept as a deprecated alias of `model_posterior`.

## Coverage of the mandatory list (`tests/test_trinetra_entity_resolution_m05.py`)

| # | Area | Test |
|---:|---|---|
| 01 | Entity schema validation | `test_01_entity_schema_validation` (pydantic `validate_output`) |
| 02 | Identifier normalization | `test_02_identifier_normalization` (21 cases: international, invalid, Unicode full-width, ambiguous), `test_02b_…` (rules, lossy opt-in, Unicode names) |
| 03 | Exact identifier matching | `test_03_exact_identifier_matching` |
| 04 | Fuzzy matching | `test_04_fuzzy_matching_metrics_and_no_name_only_merges` |
| 05 | Candidate generation | `test_05_candidate_generation_explanations_and_exclusions` |
| 06 | Blocking effectiveness | `test_06_blocking_effectiveness_on_labeled_data` |
| 07 | Probabilistic linkage | `test_07_probabilistic_linkage_explained_and_uncalibrated_by_default` |
| 08 | Missing attributes | `test_08_missing_attributes_are_not_disagreements` |
| 09 | Conflicting attributes | `test_09_conflicting_attributes_are_reported` |
| 10 | Shared phone numbers | `test_10_shared_phone_with_disagreeing_names` |
| 11 | Shared financial accounts | `test_11_shared_financial_account_is_not_identity` |
| 12 | Shared IP addresses | `test_12_shared_ip_alone_never_merges` |
| 13 | Shared devices | `test_13_shared_devices` |
| 14 | Reassigned identifiers | `test_14_reassigned_identifier_validity_periods` |
| 15 | Duplicate records | `test_15_duplicate_records` |
| 16 | Incorrect transitive merging | `test_16_no_unchecked_transitive_merging` |
| 17 | Canonical profile generation | `test_17_canonical_profile_generation` |
| 18–19 | Merge and split operations | `test_18_19_reversible_merge_and_split_with_lineage` |
| 20 | Human review decisions | `test_20_human_review_decisions`, `test_20b_review_tasks_reopen_when_evidence_changes` |
| 21 | Evidence provenance | `test_21_evidence_provenance` |
| 22 | Incremental entity resolution | `test_22_incremental_resolution` |
| 23 | Entity versioning | `test_23_entity_versioning_and_retention` |
| 24 | Concurrent entity updates | `test_24_concurrent_entity_updates` |
| 25 | Case-level authorization | `test_25_case_level_authorization` |
| 26 | Cross-case isolation | `test_26_cross_case_isolation` |
| 27 | Orchestration integration | `test_27_orchestration_integration` |
| 28 | API integration | `test_28_api_integration` |
| 29 | Agent cancellation and recovery | `test_29_cancellation_and_recovery` |
| 30 | Existing DFAP regression tests | full suite: 1098 passed |
| — | Security: log masking | `test_security_log_masking_and_no_raw_evidence_in_logs` |
| — | Labeled evaluation safety targets | `test_labeled_evaluation_safety_targets`, `test_synthetic_records_scale_path_is_consistent` |

## Defects found and fixed during M05

| Defect | Effect | Fix |
|---|---|---|
| The family-name rule only compared the last token | "Duarte Suresh" (a swapped-order variant) looked compatible with "L. Duarte"; 6 false merges on seed 23 | Order-independent shared-surname alignment |
| Transitive check used only Jaro-Winkler < 0.60 | "Asha Rao" ~ "A. Rao" ~ "Anil Rao" chained into one entity | Any disagreement between two full given names blocks the merge |
| Incremental mode compared stored parameters with `==` | Tuples come back from JSON as lists, so stored runs never ran incrementally | Compare canonical JSON |
| Module 02 phone normalization lacked NFKC | Full-width digits were INVALID | NFKC in `_clean` (shared by all sources) |
| Single observations an hour apart were labeled "possible reassignment" | A household handset was misdescribed | Sequential use needs a 72 h dormant gap (configurable) |
| Unbounded per-pair work | 7.2 s for 1,953 records | Fast rejection path, memoization, precomputed identifier classes: 0.94 s |
| *(found in M07, 2026-12-23)* Hundreds of identical mentions per subject were scored pairwise | 1.2 GB database per ER run on behaviour-scale CDR data (about 200k pair decisions) | Mentions with an identical signature (same normalized name and identifier set with a strong identifier or device, unconstrained, PERSON) collapse to one representative (`IDENTICAL_MENTION_SIGNATURE`); transitive consistency is checked over distinct names. Result: 29 MB, 0.31 s; all M05 tests and benchmark targets unchanged (precision 1.0, false-merge rate 0) |

## Security validation

| Check | Result |
|---|---|
| Unauthenticated / forged / other-case access to entities, runs, reviews, status | 401 / 403 (`test_25`, `test_28`) |
| Entity of another case requested by id | 404 (`test_26`) |
| Review decision fields outside the allow-list | 422 (`test_28`) |
| Supporting evidence not belonging to the reviewed entity | refused (`test_20`) |
| Protected attribute correction (religion) | refused (`test_20`) |
| Review actions, lineage, operations: UPDATE/DELETE | refused by triggers (`test_20`, `test_23`) |
| E-mail and phone values in log output | masked (`test_security_…`) |
| Investigator rejection overridden by new evidence | not overridden; the task is reopened instead (`test_20b`) |
| Partial run written after cancellation | none written (`test_29`) |

## End-to-end demonstration (synthetic, `generate_extended(7, 60)`)

STANDARD_INVESTIGATION on 4 sources with 395 records:
* **Steps:** evidence check → integrity verification → fusion → entity resolution completed. The workflow ended BLOCKED at link analysis, as designed, because Module 06 is pending.
* **Resolution:** 824 entities, of which 173 are persons. Of 1,436 non-trivial pair decisions: 412 high-confidence auto-merges, 544 ambiguous, 137 conflicting evidence, 339 insufficient evidence.
* **Review:** 226 review tasks opened, and 10 non-blocking merge approvals requested.
* **Conflicts:** 366 detected, including 65 shared identifiers, 3 reassigned, 20 fusion attribution conflicts and 29 potential incorrect merges.
* **Events:** ENTITY_MATCH_PROPOSED, ENTITY_CONFLICT_DETECTED, ENTITY_REVIEW_REQUIRED and ENTITY_RESOLUTION_COMPLETED published.
* **Module 06 interface:** `entity_interface` artifact emitted for link analysis.

Evaluation and scale results are in [M05_BENCHMARK_REPORT.md](M05_BENCHMARK_REPORT.md).
