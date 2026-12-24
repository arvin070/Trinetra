# Module 05 benchmark report — Entity Resolution Agent

Raw results: [M05_benchmark.json](M05_benchmark.json), produced by
`scripts/benchmark_trinetra_entity_resolution.py --sizes 1000,10000,100000,1000000 --memory-gb 6 --timeout 2400`.

* **Environment:** 12th Gen Intel Core i5-12450HX, 12 logical CPUs, 15.3 GiB RAM (11.7 GiB available at start), Linux (Arch, kernel 7.3.8), Python 3.13.18, single process (`workers=1`).
* **Data:** synthetic only, so these figures are **not** evidence of real-world accuracy.

## 1. Labeled evaluation (end to end through ingestion, `generate_extended`)

The data includes correct matches with name noise, namesakes, households sharing a handset, joint
accounts, NAT addresses, reassigned numbers, initial-only aliases, duplicate rows, missing names, and
contradictory records (a person's own phone under someone else's name).

| Seed | People | Precision | Recall (auto) | Recall incl. review | False-merge rate | Candidate recall | Seconds |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 7 | 60 | 1.000 | 0.483 | 0.960 | 0.0 | 0.997 | 2.1 |
| 11 | 60 | 1.000 | 0.463 | 0.954 | 0.0 | 0.999 | 2.0 |
| 23 | 60 | 1.000 | 0.458 | 0.921 | 0.0 | 0.997 | 1.8 |
| 7 | 150 | 1.000 | 0.443 | 0.949 | 0.0 | 0.995 | 6.2 |
| 31 | 300 | 1.000 | 0.438 | 0.916 | 0.0 | 0.988 | 12.7 |

* No hard negative was merged: namesakes, households, joint accounts, NAT addresses and reassigned numbers all stayed separate (`false_merges_by_truth_prefix` is empty in every run).
* **False-split rate** (true pairs not auto-merged) is 0.52–0.56, and the **person split rate** is 1.0. Every multi-mention person keeps at least one mention apart, typically the e-mail mention, which shares no strong identifier with any other source.
* This is the cost of the safety-first policy. The split pairs are mostly in the review queue, which is why review-inclusive recall is 0.92–0.96.
* Seconds include ingestion-independent resolution plus materialization and Python memory tracing (tracemalloc slows the run).

## 2. Calibration study

* **Setup:** Platt scaling was fitted on seeds 3, 5 and 7 and tested on held-out seeds 11 and 13 (60 people each).
* **Held-out data:** 9,193 labeled scored pairs, 1,841 of them true matches.

| | Brier | ECE (10 bins) |
|---|---:|---:|
| `model_posterior` (uncalibrated) | 0.0546 | 0.0549 |
| Platt-calibrated | 0.0549 | 0.0570 |

**Finding:** on this synthetic noise model the documented m/u posterior is already close to
calibrated, and Platt scaling does not improve it (it is marginally worse). The outputs therefore
stay labeled `MODEL_POSTERIOR_UNCALIBRATED`, and the service applies a calibrator only when a host
supplies one fitted on labeled data from its own domain. This result does not show that the
posterior is calibrated on real evidence.

## 3. Scale (resolver core on pre-normalized synthetic records, `synthetic_records`)

Each size runs in its own process with an address-space limit of 6 GiB and a 2,400 s timeout.
"99 %" is a full run on 99 % of the records; "+1 %" is an incremental run adding the remaining 1 %.

| Target | Records | Mentions | Full (99 %) | Incremental (+1 %) | Re-scored / reused pairs | Full (100 %) | Incremental = full | Peak RSS |
|---:|---:|---:|---:|---:|---:|---:|:---:|---:|
| 1,000 | 985 | 959 | 0.39 s | 0.16 s | 383 / 23,184 | 0.33 s | yes | 0.23 GiB |
| 10,000 | 9,894 | 9,521 | 5.11 s | 2.40 s | 4,106 / 137,960 | 4.42 s | yes | 0.98 GiB |
| 100,000 | — | — | — | — | — | — | — | **not completed**: `MemoryError` at the 6 GiB address-space limit |
| 1,000,000 | — | — | — | — | — | — | — | **not completed**: failed while building units at the 6 GiB limit |

Quality at scale (labeled):

| Records | Precision | Recall (auto) | Recall incl. review | False-merge rate | Candidate recall | Posterior Brier / ECE |
|---:|---:|---:|---:|---:|---:|---:|
| 985 | 1.000 | 0.434 | 0.943 | 0.0 | 0.995 | 0.031 / 0.030 |
| 9,894 | 1.000 | 0.440 | 0.927 | 0.0 | 0.986 | 0.051 / 0.043 |

Candidate generation:
* At 10k records, blocking produced 4,106 of 45.3 million possible new-record pairs in the incremental run, a reduction ratio of 0.99991. No block exceeded the size limit.
* Candidate-generation recall falls slightly with size, from 0.995 to 0.986. The fabricated syllable names make larger populations harder for prefix and phonetic keys.

**Not tested:** 100,000 and 1,000,000 records, because they could not be completed on this host
within a 6 GiB limit. Memory grows roughly linearly at about 0.1 MiB of resident memory per record
(0.98 GiB at 10k). This comes from Python dictionaries for mentions, units, full pair decisions,
profiles and relationship layers, all held in memory. Supporting those sizes needs a streaming or
columnar representation and pair decisions spilled to SQLite. That is recorded as an unresolved
issue rather than estimated.

## 4. Performance work in this module

| Change | Effect (1,953 records) |
|---|---|
| Fast rejection path (names disagree, nothing shared) stored compactly | most pairs skip feature computation |
| Memoized `dfap.linkage` Jaro-Winkler, name levels, normalization, identifier classes | Jaro-Winkler calls 534k → 168k at 20k records |
| Precomputed per-mention identifier sets | removes per-pair set construction |
| Combined | 7.2 s → 0.94 s |
| Optional `workers` (fork, chunked) | 19.6k records 10.7 s → 9.2 s with 4 workers; output identical; limited because scoring is no longer dominant |
