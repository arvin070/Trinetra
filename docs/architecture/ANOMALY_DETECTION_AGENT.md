# Anomaly Detection Agent (program Module 08)

Agent `A10-ANOMALY-DETECTION`, version `trinetra.anomaly.v1`, policy `trinetra.anomaly.policy.v1`.
Capability `ANOMALY_DETECTION`. It declares `depends_on = [ENTITY_RESOLUTION, LINK_ANALYSIS,
BEHAVIOUR_ANALYSIS]`, and uses the latest graph and behaviour versions when they exist.

Code: `dfap/trinetra/anomaly/{framework,units,detectors,service,api,synthetic,evaluation}.py`.
Migration: `009_anomaly_detection.sql`.

## 1. Audit (M08.01)

| Existing component | Finding | Decision |
|---|---|---|
| `dfap/m3/anomaly.py` `AnomalyEngine` | IsolationForest (random_state 42, contamination auto) and robust-z component scores over WP2 feature parquets; outputs "AI_GENERATED_LEAD" | Configuration and the "score is not a probability" rule **reused**; the parquet inputs do not exist for TRINETRA records |
| `dfap/investigation/detectors.py` | `robust_z_score` (median/MAD); IsolationForest min-max "risk score" | `robust_z_score` **reused**. The min-max "risk score" is **not** reused: it presents a relative rank as risk |
| `dfap/m3/baseline.py` | Robust per-entity baselines | Already reused by M07; M07 deviations are reused here |
| Reported baseline | `docs/M3_EVALUATION.md`: legacy pipeline PR-AUC 0.680, precision 0.494, recall 0.625, F1 0.547, FPR 0.182 (20 seeds, its own benchmark) | Cited as the existing baseline. It is not re-run here (a different dataset and unit of analysis), so the figures are not directly comparable |

Verification before starting: full regression **1130 passed** (M01–M07).

## 2. Framework (M08.02)

```mermaid
flowchart LR
  R[(records M02)] --> U[units: subject events,<br/>values, accounts, day coverage]
  E[(ER run M05)] --> U
  G[(graph M06)] --> I[DetectionInput]
  B[(behaviour M07)] --> I
  U --> I
  P[policy] --> I
  I --> D{registry}
  D --> S[statistical]
  D --> T[temporal / sequence]
  D --> M[ML transient]
  D --> GR[graph]
  S & T & M & GR --> A[anomalies: score + threshold,<br/>features, evidence, alternatives]
  A --> Q[review queue] --> V[(append-only reviews)]
```

* **Input** (`DetectionInput`): per-subject events with domain values, accounts with incoming and outgoing transfers, per-domain day coverage, the graph, the behaviour output, and the policy.
* **Output** (`Detection` stored as an anomaly):
  * `anomaly_id`, detector, detector version, `model_id`, kind, level (EVENT, PATTERN, ENTITY_INTERVAL, ENTITY, GRAPH) and domain;
  * the entity, and a statement;
  * `score` with `score_type` and the `threshold` crossed, `severity_ratio = score / threshold`, and `score_is_probability: false`;
  * `features` (value, reference, deviation, unit, reference kind);
  * evidence references, alternative explanations, status and interpretation.
* **Registry** (`DetectorRegistry`): 12 detectors. The policy selects which ones run and sets every threshold.
* **Policy validation:** unknown keys and non-positive values are refused, and so are keys that would train or persist models (§7).

## 3. Detectors (M08.03–M08.07)

| Detector | Kind | Unit | Method | Default |
|---|---|---|---|---|
| ROBUST_MAD | statistical | record value | robust z on log1p, per subject and feature (min 20 records); MAD = 0 falls back to 1.2533 × mean absolute deviation | **on**, z ≥ 4.5 |
| IQR | statistical | record value | Tukey distance above Q3 in IQRs | off (comparison) |
| ZSCORE | statistical | record value | mean/sd z | off (fails under masking, §5) |
| RARE_HOUR | temporal | record | hour (UTC, ±1 h band) holding ≤ max(2, 1 %) of the subject's records | off (precision ≈ 0.02) |
| TRANSACTION_BURST | temporal | subject | max count in a 120 min window vs Poisson at the subject's active-day rate, Bonferroni over days | **on**, α 0.01 |
| PASS_THROUGH | sequence | account | incoming transfer followed within 24 h by outgoing within 10 % of the amount, ≥ 2 times | **on** |
| DAILY_FREQUENCY | temporal | subject-day | count vs same-weekday median (weekly seasonality) on covered days only; Poisson, Bonferroni | **on**, α 0.001 |
| BEHAVIOUR_DEVIATION | temporal | subject-week | M07 count-feature baseline deviations, reused with M07's status and alternatives | **on** |
| LOCAL_OUTLIER_FACTOR | ML | subject | LOF on 8 robust-scaled activity-profile features, robust z of the outlier factor | **on**, z ≥ 3.5 |
| ISOLATION_FOREST | ML | subject | IsolationForest (200 trees, random_state 42) on the same features | off (recall 0.33–0.50) |
| GRAPH_STRUCTURE | graph | party | distinct counterparts and interaction volume through the party's identifiers (OBSERVED/VERIFIED edges), robust z on log1p | **on**, z ≥ 3.5 |
| RELATIONSHIP_NOVELTY | graph | party | counterparts first observed in the latest 25 % of the case window, ≥ 5 new and ≥ 3 established, robust z | **on**, z ≥ 3.5 |

**Insufficient data.** Groups below the minimum size are not scored, and the count is reported as `insufficient_groups`. The ML and graph detectors abstain (`INSUFFICIENT_DATA`) with fewer than 15 subjects.

**Distribution differences.** Each value is compared only with the same subject's history of the same feature and currency, on a log scale. A heavy but ordinary user is never measured against light users. Currencies are never mixed or converted; the currency-mix scenario scores exactly like the clean one.

**Missing observations.** Days without case evidence for a domain are excluded from daily-frequency baselines. They are not read as zero.

**Seasonality.** Daily counts are compared with the same weekday.

**Graph.** Unusual graph position is never read as wrongdoing. Every graph anomaly leads with the explanation: "An unusual position in the graph is not evidence of wrongdoing: businesses, shared phones, switchboards and family organisers are hubs."

## 4. Explainability and safeguards (M08.08, M08.13)

Every anomaly carries:
* the detector-native score and its threshold;
* the three features that differ most (ML), or the value against the subject's own reference (statistical);
* the algorithm, detector version and `model_id`;
* evidence references with row SHA-256;
* alternative explanations;
* the interpretation statement:

> An anomaly score measures how unusual a record, pattern or relationship is relative to this case's
> own evidence under the stated method. It is not a probability of misconduct, does not establish
> intent or wrongdoing, and does not identify anyone as an offender. Every anomaly requires
> investigator review.

`guard_text` rejects labelling or accusatory wording. It covers the M07 profiling list plus "fraud", "money mule", "laundering", "perpetrator", "illicit" and similar terms. An anomaly with no evidence reference is dropped. All processing is local: no detector or model transmits evidence, and the agent declares `external_transmission = false`.

## 5. Model selection (M08.04, M08.14)

Full results: [M08_MODEL_EVALUATION.md](../testing/M08_MODEL_EVALUATION.md). The rule was the best mean F1 over five scenarios (3 seeds each):

* **ROBUST_MAD at 4.5 was chosen for values.**
  * ZSCORE at 4.0 was slightly better with one outlier per subject (clean F1 0.97 against 0.92).
  * With three outliers per subject its recall fell to 0.35, through masking. ROBUST_MAD at 4.5 kept F1 0.98.
  * IQR at k = 3 was close (mean F1 0.89, the same as ROBUST_MAD). ROBUST_MAD was preferred because it reuses the existing robust-z implementation and its score reads as a z.
* **LOF was chosen over IsolationForest for entity profiles.**
  * LOF recall was 0.83–0.92, against 0.33–0.50 for IsolationForest.
  * All of LOF's false positives were subjects carrying another injected anomaly. On these data its precision against any injected anomaly was 1.0.

## 6. Review (M08.09)

* **Decisions:** `ACCEPTED`, `REJECTED_FALSE_POSITIVE` or `NEEDS_MORE_REVIEW`, with a reason of 5–2000 characters, from a **human** principal (`CaseGuard.require_human`).
* **Storage:** reviews are append-only (triggers block UPDATE and DELETE). The current decision is the latest one, and the full history is queryable.
* **Queue:** unreviewed and NEEDS_MORE_REVIEW anomalies of the latest version, ordered by severity ratio.
* **False-positive tracking:** per detector, using the latest decision per anomaly.
* **Across versions:** anomaly ids are deterministic (detector and unit key), so decisions carry over.
* **Not used for training:** feedback never retrains or retunes a detector.

## 7. Model management (M08.10)

* Every detector configuration is an immutable model record. `model_id` is a hash of the detector, its version, its configuration and the anomaly version. Each anomaly cites its `model_id`.
* The ML detectors are fitted **transiently, per run, unsupervised, on this case's own subjects**. The fit fingerprint (population, features, scikit-learn version, imputed cells, `persisted: false`) is recorded. The fitted estimator is discarded.
* Policy keys that would persist, export or train models on case data or reviews are refused (`persist_fitted_models`, `train_on_case_data`, `train_on_feedback`, `export_model`, `remote_model_endpoint`).
* **Reproducibility:** fixed random state, deterministic ids, and a seeded synthetic evaluation (`dfap.trinetra.anomaly.evaluation.study`).
* **Drift:** for each detector, a two-sample Kolmogorov–Smirnov test compares this run's score distribution with the previous run's (a deterministic sample of up to 1000 scores each). It reports `INSUFFICIENT_DATA` below 30 scores, otherwise `STABLE` or `DRIFT_DETECTED` (p < 0.01).

## 8. Orchestration and incremental runs (M08.11)

* **Version pinning:** the agent pins the ER run from the workflow upstream and refuses stale input. A behaviour run computed from an older ER run is not reused.
* **Events:** `ANOMALY_DETECTED` with `{anomaly_version, anomalies, new}`. Inside a workflow the orchestrator publishes it; for a direct run, the service does.
* **Findings:** anomalies become workflow findings with `review_required: true` and `score_is_probability: false`, ranked by severity.
* **Context:** the shared context records them under `anomalies`.
* **Retries:** handled by the orchestrator (transient errors). The run is idempotent: the input digest covers ER, records, graph, behaviour and policy, so an unchanged input returns the existing version.
* **Incremental runs:** each version reports `delta` (new, persisting, no longer detected) against the previous one. Detectors re-run in full; they are linear and take under 0.3 s together on 12k records (§9).

## 9. Performance

Measured on synthetic cases (Python 3.13, 12 CPUs; [M08_performance.json](../testing/M08_performance.json)):

* **Per detector:** 0.001–0.14 s.
* **Whole service run:** 0.76 s for 30 subjects and 12.4k records; 3.41 s for 120 subjects and 48.9k records. An unchanged re-run takes 0.41 s and 1.88 s.
* **Upstream pipeline** (ingestion, fusion, ER, graph, behaviour): 6.1 s and 27.5 s.

## 10. Limitations

* Synthetic evaluation only; real-world rates are not established.
* **Heavy tails:** with heavy-tailed amounts (σ = 1.2), a 25× value is only about 2.7 σ on the log scale, and ROBUST_MAD recall falls to 0.50.
* **RARE_HOUR** cannot separate injected night activity from ordinary random-hour activity in these data, and stays off. Hours are UTC.
* **RELATIONSHIP_NOVELTY** recall is 0.5–1.0, depending on the seed.
* **BEHAVIOUR_DEVIATION** precision is 0.31–0.47. Most of its false positives are real weekly increases caused by other injected anomalies.
* **ML** needs at least 15 subjects with at least 30 events each. Its explanations are per-feature robust deviations, not model attributions.
* Network records that carry only a name, a username and a private IP make M05 score all their pairs (a quadratic number of review items). Mobile IPDR usually carries an IMEI, which avoids this. It is recorded as an open M05 limitation.
