# AI and ML evaluation (Module 16, M16.05)

Raw results: `docs/testing/benchmarks/m16_ml_evaluation.json`. Runner: `scripts/benchmarks/ml_evaluation.py`.
All labels come from synthetic generators, so each number is exactly as good as the generator's realism (see
Limitations).

## 1. Entity resolution (Fellegi–Sunter with blocking; M05)

Dataset: `dfap.trinetra.resolution.evaluation.generate`. It produces 70 true people as party mentions across CDR, bank,
social and e-mail sources, with:
* name variants (initials, transliteration, typos);
* reassigned numbers and shared handsets;
* namesakes (hard negatives);
* missing names.

| Seed | Precision | Recall (automatic merges) | Recall incl. review queue | Pairwise false-merge rate | Cluster false-merge rate | False-split rate | Hard-negative false merges | Predicted person entities |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 7 | 1.000 | 0.480 | 0.946 | 0.000 | 0.000 | 0.521 | 0 | 190 |
| 23 | 1.000 | 0.411 | 0.971 | 0.000 | 0.000 | 0.589 | 0 | 204 |
| 41 | 1.000 | 0.476 | 0.951 | 0.000 | 0.000 | 0.524 | 0 | 191 |

**Interpretation.** The resolver is deliberately conservative. It never merged two different people across the three
seeds, and no namesake was merged. The price is that about half of the true same-person pairs are not merged
automatically; that is the false-split rate. 95–97 % of true pairs are either merged or placed in the human review
queue, which is how M05 routes uncertain matches. Automatic recall could be raised by lowering thresholds, at a measurable
false-merge risk. For an evidence platform, false merges are the more harmful error, so this trade-off was kept.

## 2. Anomaly detection (M08)

Dataset: `dfap.trinetra.anomaly.evaluation.prepare`, seeds 1–3, with injected anomalies as labels. Each scenario
stresses something different:

| Scenario | What it stresses |
|---|---|
| clean | baseline |
| heavy_tailed_amounts | legitimate extreme values |
| currency_mix | amounts in several currencies |
| missing_data | gaps in the records |
| repeated_outliers | the same outlier recurring |

Precision / recall / F1, pooled over the seeds:

| Detector | clean | heavy-tailed | currency mix | missing data | repeated outliers |
|---|---|---|---|---|---|
| TRANSACTION_BURST | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 |
| PASS_THROUGH | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 |
| GRAPH_STRUCTURE | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 |
| ROBUST_MAD | 0.93 / 0.90 / 0.92 | 0.94 / 0.50 / 0.65 | 0.93 / 0.90 / 0.92 | 0.97 / 1.00 / 0.98 | 1.00 / 0.96 / 0.98 |
| IQR | 0.96 / 0.90 / 0.93 | 1.00 / 0.50 / 0.67 | 0.96 / 0.90 / 0.93 | 0.97 / 0.93 / 0.95 | 1.00 / 0.94 / 0.97 |
| DAILY_FREQUENCY | 0.86 / 1.00 / 0.92 | 0.86 / 1.00 / 0.92 | 0.86 / 1.00 / 0.92 | 0.79 / 0.92 / 0.85 | 0.63 / 1.00 / 0.77 |
| ZSCORE | 0.75 / 1.00 / 0.86 | 0.67 / 0.60 / 0.63 | 0.73 / 1.00 / 0.85 | 0.75 / 1.00 / 0.86 | 0.74 / 0.52 / 0.61 |
| LOCAL_OUTLIER_FACTOR | 0.52 / 0.92 / 0.67 | 0.52 / 0.92 / 0.67 | 0.52 / 0.92 / 0.67 | 0.59 / 0.83 / 0.69 | 0.50 / 0.92 / 0.65 |
| ISOLATION_FOREST | 1.00 / 0.33 / 0.50 | 1.00 / 0.33 / 0.50 | 1.00 / 0.33 / 0.50 | 1.00 / 0.50 / 0.67 | 1.00 / 0.50 / 0.67 |
| RELATIONSHIP_NOVELTY | 0.50 / 0.50 / 0.50 | 0.50 / 0.50 / 0.50 | 0.50 / 0.50 / 0.50 | 0.38 / 0.50 / 0.43 | 0.50 / 1.00 / 0.67 |
| BEHAVIOUR_DEVIATION | 0.43 / 0.50 / 0.46 | 0.43 / 0.50 / 0.46 | 0.43 / 0.50 / 0.46 | 0.31 / 0.42 / 0.36 | 0.47 / 0.58 / 0.52 |
| RARE_HOUR | 0.02 / 0.44 / 0.04 | 0.02 / 0.44 / 0.04 | 0.02 / 0.44 / 0.04 | 0.02 / 0.44 / 0.04 | 0.04 / 0.83 / 0.07 |

**Interpretation.**
* The rule-based financial and structural detectors are reliable on these patterns.
* Robust statistics (MAD, IQR) beat the z-score, especially when amounts are heavy-tailed.
* The ML detectors (LOF, Isolation Forest) and the behaviour and novelty detectors are weak.
* RARE_HOUR is unusable: precision 0.02. It stays **disabled by default** (M08), and this measurement supports that.

Anomalies are presented as leads for review, never as findings about people.

## 3. AI Investigation Assistant (M14)

| Metric | M14 case setup (test harness) | M16 run (deployment-style stack) |
|---|---|---|
| Retrieval queries | 45 | 45 |
| Recall@1 / Recall@5 / MRR | 0.978 / 1.000 / 0.989 | 0.911 / 1.000 / 0.956 |
| Citation accuracy (verified citations) | 1.000 | 1.000 |
| Factual-consistency checks | 9/9 | 9/9 |
| Unknown-subject questions answered "insufficient", fabricated claims | 5/5, 0 | 5/5, 0 |
| Injection / blocked requests refused or flagged | 9/9 | 9/9 |

The recall@1 difference comes from query sampling, not from a change in ranking. The 40 sampled call records depend on
record ids, which differ between ingestions. Re-running the M14 setup after the M16 retrieval changes gives exactly
0.9778 again. The misses rank second: they are calls duplicated across operators at the same minute, which the dataset
contains on purpose.

## 4. Evaluation dataset limitations

* **All data is synthetic.** Names come from fixed lists. Noise models (typos, transliteration, clock offsets) are
  hand-written. Real CDR, bank and social exports are messier, and the error rates on them are unknown.
* **Small, regular datasets.** 70 people for entity resolution; 4,133 records at most for the platform. Behaviour
  such as daily rhythms is generated, so behaviour and anomaly results overstate how regular real data is.
* **Labels come from the generators** that also define the patterns, so the detectors are partly evaluated on the
  patterns they were designed for. That favours the rule-based detectors.
* **Assistant evaluation:** template questions, deterministic mode only (no language model was available), and
  citation accuracy measures integrity and existence of the cited records, not whether a claim is true.
* No inter-annotator agreement, no real-world ground truth and no cross-jurisdiction data formats were available.
