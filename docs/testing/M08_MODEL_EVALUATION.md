# Module 08 model evaluation: Anomaly Detection Agent

Generated 2026-12-23T08:47:42Z from `dfap.trinetra.anomaly.evaluation.study()`; raw results in [M08_evaluation.json](M08_evaluation.json). Python 3.13.18, 12 CPUs.

## Dataset

* **Generator:** `dfap.trinetra.anomaly.synthetic.generate`, with fabricated identifiers.
* **Per case:** 30 subjects over 12 weeks; calls, transfers and IPDR sessions at per-subject scales; 3 % of normal events at a random hour.
* **Injected anomalies:**
  * 4 EXTREME_AMOUNT (25× typical), 3 LONG_CALL (20×), 3 LARGE_UPLOAD (60× bytes sent);
  * 3 RARE_HOUR (2 transfers at 02–04 UTC);
  * 2 BURST (10 transfers in 90 min) and 2 PASS_THROUGH (3 forwarded transfers);
  * 2 HUB, 2 NOVEL (15 new counterparts in the last 3 weeks) and 2 SPIKE (12 extra calls in a day).
* **Seeds:** [1, 2, 3] per scenario.
* **Every case goes through the real pipeline:** M02 ingestion, M03 fusion, M05 ER, M06 graph and M07 behaviour.

**Scenarios:**

* **clean**
* **currency_mix:** half the subjects in USD at about 1/80 of the INR scale
* **heavy_tailed_amounts:** amount σ = 1.2 on the log scale
* **missing_data:** no IPDR evidence in weeks 5–6, and 10 % of amounts blank
* **repeated_outliers:** three extreme amounts per EXTREME_AMOUNT subject, to test masking

**Metric definitions:**

* **Value detectors:** units are (record, feature).
* **Burst and pass-through:** units are subjects or accounts; a detection counts as correct when it cites records of that injected pattern.
* **Daily and behaviour deviations:** units are subject-days or subject-weeks; a detection counts as correct when it cites injected SPIKE or BURST records.
* **ML and graph:** units are subjects; the positives are HUB and NOVEL (HUB only for GRAPH_STRUCTURE, NOVEL only for RELATIONSHIP_NOVELTY).
* **Pooling:** precision, recall, F1 and the false-positive rate (FP / negative units scored) are pooled over the seeds.
* **"FP, other injected":** false positives on subjects that carry a *different* injected anomaly.

## Results at the default policy

### clean

Records per case: 12428, 12480, 12469. Upstream pipeline: 6.54, 6.87, 7.27 s.

| Detector | Default | Precision | Recall | F1 | FPR | TP | FP | FN | FP, other injected | Seconds/run |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| ROBUST_MAD | on | 0.931 | 0.900 | 0.915 | 3.60e-05 | 27 | 2 | 3 | — | 0.022 |
| IQR | off | 0.964 | 0.900 | 0.931 | 1.80e-05 | 27 | 1 | 3 | — | 0.019 |
| ZSCORE | off | 0.750 | 1.000 | 0.857 | 1.82e-04 | 30 | 10 | 0 | — | 0.014 |
| RARE_HOUR | off | 0.020 | 0.444 | 0.038 | 1.07e-02 | 8 | 395 | 10 | — | 0.012 |
| TRANSACTION_BURST | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | — | 0.006 |
| PASS_THROUGH | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | — | 0.002 |
| DAILY_FREQUENCY | on | 0.857 | 1.000 | 0.923 | 8.50e-05 | 12 | 2 | 0 | 1 | 0.097 |
| BEHAVIOUR_DEVIATION | on | 0.429 | 0.500 | 0.462 | 1.13e-03 | 6 | 8 | 6 | 7 | 0.000 |
| LOCAL_OUTLIER_FACTOR | on | 0.524 | 0.917 | 0.667 | 1.28e-01 | 11 | 10 | 1 | 10 | 0.026 |
| ISOLATION_FOREST | off | 1.000 | 0.333 | 0.500 | 0.000 | 4 | 0 | 8 | 0 | 0.144 |
| GRAPH_STRUCTURE | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | 0 | 0.003 |
| RELATIONSHIP_NOVELTY | on | 0.500 | 0.500 | 0.500 | 3.23e-02 | 3 | 3 | 3 | 3 | 0.005 |

### currency_mix

Records per case: 12428, 12480, 12469. Upstream pipeline: 7.41, 7.67, 8.19 s.

| Detector | Default | Precision | Recall | F1 | FPR | TP | FP | FN | FP, other injected | Seconds/run |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| ROBUST_MAD | on | 0.931 | 0.900 | 0.915 | 3.60e-05 | 27 | 2 | 3 | — | 0.025 |
| IQR | off | 0.964 | 0.900 | 0.931 | 1.80e-05 | 27 | 1 | 3 | — | 0.019 |
| ZSCORE | off | 0.732 | 1.000 | 0.845 | 2.00e-04 | 30 | 11 | 0 | — | 0.013 |
| RARE_HOUR | off | 0.020 | 0.444 | 0.038 | 1.07e-02 | 8 | 395 | 10 | — | 0.010 |
| TRANSACTION_BURST | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | — | 0.006 |
| PASS_THROUGH | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | — | 0.001 |
| DAILY_FREQUENCY | on | 0.857 | 1.000 | 0.923 | 8.50e-05 | 12 | 2 | 0 | 1 | 0.094 |
| BEHAVIOUR_DEVIATION | on | 0.429 | 0.500 | 0.462 | 1.13e-03 | 6 | 8 | 6 | 7 | 0.000 |
| LOCAL_OUTLIER_FACTOR | on | 0.524 | 0.917 | 0.667 | 1.28e-01 | 11 | 10 | 1 | 10 | 0.013 |
| ISOLATION_FOREST | off | 1.000 | 0.333 | 0.500 | 0.000 | 4 | 0 | 8 | 0 | 0.138 |
| GRAPH_STRUCTURE | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | 0 | 0.003 |
| RELATIONSHIP_NOVELTY | on | 0.500 | 0.500 | 0.500 | 3.23e-02 | 3 | 3 | 3 | 3 | 0.004 |

### heavy_tailed_amounts

Records per case: 12428, 12480, 12469. Upstream pipeline: 7.4, 7.74, 7.68 s.

| Detector | Default | Precision | Recall | F1 | FPR | TP | FP | FN | FP, other injected | Seconds/run |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| ROBUST_MAD | on | 0.938 | 0.500 | 0.652 | 1.80e-05 | 15 | 1 | 15 | — | 0.020 |
| IQR | off | 1.000 | 0.500 | 0.667 | 0.000 | 15 | 0 | 15 | — | 0.018 |
| ZSCORE | off | 0.667 | 0.600 | 0.632 | 1.64e-04 | 18 | 9 | 12 | — | 0.013 |
| RARE_HOUR | off | 0.020 | 0.444 | 0.038 | 1.07e-02 | 8 | 395 | 10 | — | 0.011 |
| TRANSACTION_BURST | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | — | 0.008 |
| PASS_THROUGH | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | — | 0.001 |
| DAILY_FREQUENCY | on | 0.857 | 1.000 | 0.923 | 8.50e-05 | 12 | 2 | 0 | 1 | 0.092 |
| BEHAVIOUR_DEVIATION | on | 0.429 | 0.500 | 0.462 | 1.13e-03 | 6 | 8 | 6 | 7 | 0.000 |
| LOCAL_OUTLIER_FACTOR | on | 0.524 | 0.917 | 0.667 | 1.28e-01 | 11 | 10 | 1 | 10 | 0.013 |
| ISOLATION_FOREST | off | 1.000 | 0.333 | 0.500 | 0.000 | 4 | 0 | 8 | 0 | 0.140 |
| GRAPH_STRUCTURE | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | 0 | 0.002 |
| RELATIONSHIP_NOVELTY | on | 0.500 | 0.500 | 0.500 | 3.23e-02 | 3 | 3 | 3 | 3 | 0.005 |

### missing_data

Records per case: 11220, 11353, 11414. Upstream pipeline: 7.37, 7.27, 7.45 s.

| Detector | Default | Precision | Recall | F1 | FPR | TP | FP | FN | FP, other injected | Seconds/run |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| ROBUST_MAD | on | 0.968 | 1.000 | 0.984 | 2.10e-05 | 30 | 1 | 0 | — | 0.018 |
| IQR | off | 0.966 | 0.933 | 0.949 | 2.10e-05 | 28 | 1 | 2 | — | 0.017 |
| ZSCORE | off | 0.750 | 1.000 | 0.857 | 2.06e-04 | 30 | 10 | 0 | — | 0.012 |
| RARE_HOUR | off | 0.023 | 0.444 | 0.044 | 1.00e-02 | 8 | 334 | 10 | — | 0.009 |
| TRANSACTION_BURST | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | — | 0.006 |
| PASS_THROUGH | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | — | 0.001 |
| DAILY_FREQUENCY | on | 0.786 | 0.917 | 0.846 | 1.34e-04 | 11 | 3 | 1 | 3 | 0.084 |
| BEHAVIOUR_DEVIATION | on | 0.312 | 0.417 | 0.357 | 1.48e-03 | 5 | 11 | 7 | 11 | 0.000 |
| LOCAL_OUTLIER_FACTOR | on | 0.588 | 0.833 | 0.690 | 8.97e-02 | 10 | 7 | 2 | 7 | 0.013 |
| ISOLATION_FOREST | off | 1.000 | 0.500 | 0.667 | 0.000 | 6 | 0 | 6 | 0 | 0.137 |
| GRAPH_STRUCTURE | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | 0 | 0.003 |
| RELATIONSHIP_NOVELTY | on | 0.375 | 0.500 | 0.429 | 5.38e-02 | 3 | 5 | 3 | 5 | 0.004 |

### repeated_outliers

Records per case: 12413, 12113, 12712. Upstream pipeline: 7.95, 7.94, 8.34 s.

| Detector | Default | Precision | Recall | F1 | FPR | TP | FP | FN | FP, other injected | Seconds/run |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| ROBUST_MAD | on | 1.000 | 0.963 | 0.981 | 0.000 | 52 | 0 | 2 | — | 0.021 |
| IQR | off | 1.000 | 0.944 | 0.971 | 0.000 | 51 | 0 | 3 | — | 0.020 |
| ZSCORE | off | 0.737 | 0.518 | 0.609 | 1.83e-04 | 28 | 10 | 26 | — | 0.015 |
| RARE_HOUR | off | 0.038 | 0.833 | 0.072 | 1.04e-02 | 15 | 381 | 3 | — | 0.011 |
| TRANSACTION_BURST | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | — | 0.006 |
| PASS_THROUGH | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | — | 0.001 |
| DAILY_FREQUENCY | on | 0.632 | 1.000 | 0.774 | 2.98e-04 | 12 | 7 | 0 | 7 | 0.094 |
| BEHAVIOUR_DEVIATION | on | 0.467 | 0.583 | 0.518 | 1.19e-03 | 7 | 8 | 5 | 5 | 0.000 |
| LOCAL_OUTLIER_FACTOR | on | 0.500 | 0.917 | 0.647 | 1.41e-01 | 11 | 11 | 1 | 11 | 0.014 |
| ISOLATION_FOREST | off | 1.000 | 0.500 | 0.667 | 0.000 | 6 | 0 | 6 | 0 | 0.141 |
| GRAPH_STRUCTURE | on | 1.000 | 1.000 | 1.000 | 0.000 | 6 | 0 | 0 | 0 | 0.003 |
| RELATIONSHIP_NOVELTY | on | 0.500 | 1.000 | 0.667 | 6.45e-02 | 6 | 6 | 0 | 6 | 0.004 |

## Threshold sensitivity (pooled F1 by scenario)

### DAILY_FREQUENCY (`daily_alpha`; default 0.001)

| Value | clean | currency_mix | heavy_tailed_amounts | missing_data | repeated_outliers | mean F1 |
|---|---:|---:|---:|---:|---:|---:|
| 0.0001 | 0.960 (P 0.923, R 1.000) | 0.960 (P 0.923, R 1.000) | 0.960 (P 0.923, R 1.000) | 0.870 (P 0.909, R 0.833) | 0.846 (P 0.786, R 0.917) | 0.919 |
| 0.001 | 0.923 (P 0.857, R 1.000) | 0.923 (P 0.857, R 1.000) | 0.923 (P 0.857, R 1.000) | 0.846 (P 0.786, R 0.917) | 0.774 (P 0.632, R 1.000) | 0.878 |
| 0.01 | 0.632 (P 0.462, R 1.000) | 0.632 (P 0.462, R 1.000) | 0.632 (P 0.462, R 1.000) | 0.667 (P 0.500, R 1.000) | 0.545 (P 0.375, R 1.000) | 0.621 |
| 0.05 | 0.348 (P 0.210, R 1.000) | 0.348 (P 0.210, R 1.000) | 0.348 (P 0.210, R 1.000) | 0.387 (P 0.240, R 1.000) | 0.296 (P 0.174, R 1.000) | 0.345 |

### GRAPH_STRUCTURE (`graph_z_threshold`; default 3.5)

| Value | clean | currency_mix | heavy_tailed_amounts | missing_data | repeated_outliers | mean F1 |
|---|---:|---:|---:|---:|---:|---:|
| 2.5 | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 |
| 3.0 | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 |
| 3.5 | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 |
| 4.0 | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 |

### IQR (`iqr_k`; default 3.0)

| Value | clean | currency_mix | heavy_tailed_amounts | missing_data | repeated_outliers | mean F1 |
|---|---:|---:|---:|---:|---:|---:|
| 1.5 | 0.214 (P 0.120, R 1.000) | 0.213 (P 0.119, R 1.000) | 0.176 (P 0.099, R 0.800) | 0.204 (P 0.114, R 1.000) | 0.289 (P 0.169, R 1.000) | 0.219 |
| 2.0 | 0.625 (P 0.455, R 1.000) | 0.625 (P 0.455, R 1.000) | 0.434 (P 0.340, R 0.600) | 0.638 (P 0.469, R 1.000) | 0.711 (P 0.551, R 1.000) | 0.606 |
| 2.5 | 0.938 (P 0.882, R 1.000) | 0.938 (P 0.882, R 1.000) | 0.720 (P 0.900, R 0.600) | 0.882 (P 0.789, R 1.000) | 0.947 (P 0.900, R 1.000) | 0.885 |
| 3.0 | 0.931 (P 0.964, R 0.900) | 0.931 (P 0.964, R 0.900) | 0.667 (P 1.000, R 0.500) | 0.949 (P 0.966, R 0.933) | 0.971 (P 1.000, R 0.944) | 0.890 |
| 4.0 | 0.636 (P 1.000, R 0.467) | 0.636 (P 1.000, R 0.467) | 0.286 (P 1.000, R 0.167) | 0.571 (P 1.000, R 0.400) | 0.615 (P 1.000, R 0.444) | 0.549 |

### ISOLATION_FOREST (`ml_z_threshold`; default 3.5)

| Value | clean | currency_mix | heavy_tailed_amounts | missing_data | repeated_outliers | mean F1 |
|---|---:|---:|---:|---:|---:|---:|
| 2.0 | 0.600 (P 0.750, R 0.500) | 0.600 (P 0.750, R 0.500) | 0.600 (P 0.750, R 0.500) | 0.545 (P 0.600, R 0.500) | 0.667 (P 0.778, R 0.583) | 0.602 |
| 2.5 | 0.667 (P 1.000, R 0.500) | 0.667 (P 1.000, R 0.500) | 0.667 (P 1.000, R 0.500) | 0.632 (P 0.857, R 0.500) | 0.632 (P 0.857, R 0.500) | 0.653 |
| 3.0 | 0.667 (P 1.000, R 0.500) | 0.667 (P 1.000, R 0.500) | 0.667 (P 1.000, R 0.500) | 0.667 (P 1.000, R 0.500) | 0.632 (P 0.857, R 0.500) | 0.660 |
| 3.5 | 0.500 (P 1.000, R 0.333) | 0.500 (P 1.000, R 0.333) | 0.500 (P 1.000, R 0.333) | 0.667 (P 1.000, R 0.500) | 0.667 (P 1.000, R 0.500) | 0.567 |

### LOCAL_OUTLIER_FACTOR (`ml_z_threshold`; default 3.5)

| Value | clean | currency_mix | heavy_tailed_amounts | missing_data | repeated_outliers | mean F1 |
|---|---:|---:|---:|---:|---:|---:|
| 2.0 | 0.629 (P 0.478, R 0.917) | 0.629 (P 0.478, R 0.917) | 0.629 (P 0.478, R 0.917) | 0.727 (P 0.571, R 1.000) | 0.611 (P 0.458, R 0.917) | 0.645 |
| 2.5 | 0.667 (P 0.524, R 0.917) | 0.667 (P 0.524, R 0.917) | 0.667 (P 0.524, R 0.917) | 0.727 (P 0.571, R 1.000) | 0.629 (P 0.478, R 0.917) | 0.671 |
| 3.0 | 0.667 (P 0.524, R 0.917) | 0.667 (P 0.524, R 0.917) | 0.667 (P 0.524, R 0.917) | 0.667 (P 0.556, R 0.833) | 0.629 (P 0.478, R 0.917) | 0.659 |
| 3.5 | 0.667 (P 0.524, R 0.917) | 0.667 (P 0.524, R 0.917) | 0.667 (P 0.524, R 0.917) | 0.690 (P 0.588, R 0.833) | 0.647 (P 0.500, R 0.917) | 0.667 |

### RARE_HOUR (`rare_hour_max_share`; default 0.01)

| Value | clean | currency_mix | heavy_tailed_amounts | missing_data | repeated_outliers | mean F1 |
|---|---:|---:|---:|---:|---:|---:|
| 0.005 | 0.042 (P 0.022, R 0.444) | 0.042 (P 0.022, R 0.444) | 0.042 (P 0.022, R 0.444) | 0.045 (P 0.024, R 0.444) | 0.079 (P 0.041, R 0.833) | 0.050 |
| 0.01 | 0.038 (P 0.020, R 0.444) | 0.038 (P 0.020, R 0.444) | 0.038 (P 0.020, R 0.444) | 0.044 (P 0.023, R 0.444) | 0.072 (P 0.038, R 0.833) | 0.046 |
| 0.02 | 0.036 (P 0.019, R 0.444) | 0.036 (P 0.019, R 0.444) | 0.036 (P 0.019, R 0.444) | 0.043 (P 0.022, R 0.444) | 0.068 (P 0.035, R 0.833) | 0.044 |

### RELATIONSHIP_NOVELTY (`graph_z_threshold`; default 3.5)

| Value | clean | currency_mix | heavy_tailed_amounts | missing_data | repeated_outliers | mean F1 |
|---|---:|---:|---:|---:|---:|---:|
| 2.5 | 0.400 (P 0.333, R 0.500) | 0.400 (P 0.333, R 0.500) | 0.400 (P 0.333, R 0.500) | 0.400 (P 0.333, R 0.500) | 0.667 (P 0.500, R 1.000) | 0.453 |
| 3.0 | 0.429 (P 0.375, R 0.500) | 0.429 (P 0.375, R 0.500) | 0.429 (P 0.375, R 0.500) | 0.400 (P 0.333, R 0.500) | 0.667 (P 0.500, R 1.000) | 0.471 |
| 3.5 | 0.500 (P 0.500, R 0.500) | 0.500 (P 0.500, R 0.500) | 0.500 (P 0.500, R 0.500) | 0.429 (P 0.375, R 0.500) | 0.667 (P 0.500, R 1.000) | 0.519 |
| 4.0 | 0.222 (P 0.333, R 0.167) | 0.222 (P 0.333, R 0.167) | 0.222 (P 0.333, R 0.167) | 0.222 (P 0.333, R 0.167) | 0.615 (P 0.571, R 0.667) | 0.301 |

### ROBUST_MAD (`mad_threshold`; default 4.5)

| Value | clean | currency_mix | heavy_tailed_amounts | missing_data | repeated_outliers | mean F1 |
|---|---:|---:|---:|---:|---:|---:|
| 3.0 | 0.408 (P 0.256, R 1.000) | 0.403 (P 0.252, R 1.000) | 0.307 (P 0.196, R 0.700) | 0.377 (P 0.233, R 1.000) | 0.472 (P 0.309, R 1.000) | 0.393 |
| 3.5 | 0.690 (P 0.526, R 1.000) | 0.690 (P 0.526, R 1.000) | 0.486 (P 0.409, R 0.600) | 0.667 (P 0.500, R 1.000) | 0.761 (P 0.614, R 1.000) | 0.659 |
| 4.0 | 0.923 (P 0.857, R 1.000) | 0.923 (P 0.857, R 1.000) | 0.706 (P 0.857, R 0.600) | 0.882 (P 0.789, R 1.000) | 0.939 (P 0.885, R 1.000) | 0.875 |
| 4.5 | 0.915 (P 0.931, R 0.900) | 0.915 (P 0.931, R 0.900) | 0.652 (P 0.938, R 0.500) | 0.984 (P 0.968, R 1.000) | 0.981 (P 1.000, R 0.963) | 0.889 |
| 5.0 | 0.830 (P 0.957, R 0.733) | 0.830 (P 0.957, R 0.733) | 0.537 (P 1.000, R 0.367) | 0.873 (P 0.960, R 0.800) | 0.931 (P 1.000, R 0.870) | 0.800 |
| 6.0 | 0.571 (P 1.000, R 0.400) | 0.571 (P 1.000, R 0.400) | 0.235 (P 1.000, R 0.133) | 0.537 (P 1.000, R 0.367) | 0.729 (P 1.000, R 0.574) | 0.529 |

### TRANSACTION_BURST (`alpha`; default 0.01)

| Value | clean | currency_mix | heavy_tailed_amounts | missing_data | repeated_outliers | mean F1 |
|---|---:|---:|---:|---:|---:|---:|
| 0.001 | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 |
| 0.01 | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 |
| 0.05 | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 (P 1.000, R 1.000) | 1.000 |

### ZSCORE (`zscore_threshold`; default 3.5)

| Value | clean | currency_mix | heavy_tailed_amounts | missing_data | repeated_outliers | mean F1 |
|---|---:|---:|---:|---:|---:|---:|
| 2.5 | 0.162 (P 0.088, R 1.000) | 0.161 (P 0.088, R 1.000) | 0.136 (P 0.074, R 0.833) | 0.167 (P 0.091, R 1.000) | 0.252 (P 0.144, R 1.000) | 0.176 |
| 3.0 | 0.504 (P 0.337, R 1.000) | 0.504 (P 0.337, R 1.000) | 0.343 (P 0.240, R 0.600) | 0.531 (P 0.361, R 1.000) | 0.624 (P 0.457, R 0.982) | 0.501 |
| 3.5 | 0.857 (P 0.750, R 1.000) | 0.845 (P 0.732, R 1.000) | 0.632 (P 0.667, R 0.600) | 0.857 (P 0.750, R 1.000) | 0.609 (P 0.737, R 0.518) | 0.760 |
| 4.0 | 0.968 (P 0.938, R 1.000) | 0.968 (P 0.938, R 1.000) | 0.735 (P 0.947, R 0.600) | 0.952 (P 0.909, R 1.000) | 0.507 (P 0.905, R 0.352) | 0.826 |

## Model selection

Selection rule: the best mean F1 over the five scenarios, with robustness to masking required for value detectors.

* **Value outliers: ROBUST_MAD at 4.5.**
  * ZSCORE at 4.0 is marginally better when each subject has one outlier.
  * With three outliers per subject (repeated_outliers), its recall drops to about 0.35, because the outliers inflate the mean and standard deviation (masking). ROBUST_MAD stays at F1 ≈ 0.98.
  * IQR at k = 3 performs about as well as ROBUST_MAD. ROBUST_MAD is kept because it reuses the existing robust-z implementation.
* **Entity profiles: LOCAL_OUTLIER_FACTOR at robust z 3.5.**
  * LOF recall is 0.83–0.92; ISOLATION_FOREST recall is 0.33–0.50, at any threshold tested.
  * All of LOF's false positives are subjects with a different injected anomaly, mostly BURST and EXTREME_AMOUNT, whose activity profiles really are changed.
* **DAILY_FREQUENCY: α 0.001.** The pooled F1 rises from 0.63 at α 0.01 to 0.92 (clean).
* **RARE_HOUR: off.** Precision is about 0.02 at every threshold. In these data a few night transfers look like ordinary random-hour activity, and the detector cannot separate the two.
* **TRANSACTION_BURST, PASS_THROUGH, GRAPH_STRUCTURE:** F1 1.0 in every scenario and insensitive to the thresholds tested. The injected patterns are strong; real data will be harder.
* **RELATIONSHIP_NOVELTY:** precision 0.38–0.50, recall 0.5–1.0. Its false positives are HUB subjects, whose large contact pools also produce late first contacts.
* **BEHAVIOUR_DEVIATION** (M07 reuse): precision 0.31–0.47. Most false positives are weekly increases caused by other injections, such as HUB call volume or EXTREME_AMOUNT weeks.

## Distribution shift and missing data

* **Currency mix:** identical to clean for every per-subject detector. Values are compared only within one subject, feature and currency.
* **Heavy-tailed amounts:** value-detector recall falls (ROBUST_MAD 0.50). A 25× amount is only about 2.7 σ when σ = 1.2, so this loss is inherent, not a defect.
* **Missing data:** daily-frequency precision is 0.79 and recall 0.92. Missing IPDR weeks are excluded, not read as zero. ROBUST_MAD is unaffected (F1 0.98); blank amounts are simply not scored.

## Performance (service run, default policy)

| Subjects | Records | Upstream pipeline (s) | Anomaly run (s) | Unchanged re-run (s) | Anomalies | Peak RSS (MiB) |
|---:|---:|---:|---:|---:|---:|---:|
| 30 | 12428 | 6.07 | 0.761 | 0.414 | 36 | 593 |
| 120 | 48917 | 27.47 | 3.414 | 1.876 | 43 | 1526 |

Source: [M08_performance.json](M08_performance.json). The peak RSS covers the whole test process, including the upstream pipeline.

## Baseline

The legacy DFAP pipeline reports PR-AUC 0.680, precision 0.494, recall 0.625, F1 0.547 and FPR 0.182 on its own 20-seed benchmark ([M3_EVALUATION.md](../M3_EVALUATION.md)). That benchmark uses other data and a different unit of analysis, so its figures are not directly comparable with those above.

## Limitations

* Synthetic data only, with strong injected patterns. Real-world rates are not established.
* Three seeds per scenario, so small counts make individual rates coarse.
* No calibrated probabilities are produced, by design.
