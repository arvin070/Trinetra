# Anomaly detection API (Module 08)

Base path: `/api/trinetra/v1/cases/{case_id}/anomalies`. It is mounted by `create_app(..., anomaly=…)`
and included automatically with `orchestration=`.

* **Authentication:** every route needs `Authorization: Bearer …` (401) and case membership (403).
* **Reviews:** need a human principal.
* **Rate limit:** per credential (429).
* **Errors:** `{"error", "detail", "error_id"?}`.
* **Version:** `version` defaults to the latest.

| Method & path | Purpose |
|---|---|
| `POST /run` | `{"policy": {...}}` (optional overrides of `DEFAULT_POLICY`). Run detection on the latest ER, graph and behaviour (201); `unchanged: true` when the inputs did not change. Training or persistence keys → 422 |
| `GET /` | Anomalies, filterable by `detector`, `domain`, `level`, `entity_id`, `status`, `review_status` (UNREVIEWED, ACCEPTED, REJECTED_FALSE_POSITIVE, NEEDS_MORE_REVIEW) and `min_severity`; `offset` and `limit` (≤ 500); ordered by severity ratio |
| `GET /summary` | Counts by detector, domain and level; per-detector status, units scored, insufficient groups and transient training fingerprint; drift; interpretation |
| `GET /versions` | All runs |
| `GET /delta` | New, persisting and no-longer-detected anomaly ids against the previous version |
| `GET /models` | Model records used by the run (model_id, configuration, training scope, registration time), all available detectors, policy, drift |
| `GET /review-queue?detector=&offset=&limit=` | Unreviewed and NEEDS_MORE_REVIEW anomalies, most severe first |
| `GET /feedback` | Latest decisions per detector and reviewed false-positive rate |
| `GET /{anomaly_id}` | One anomaly with score, threshold, features, evidence references, alternatives, model and current review |
| `POST /{anomaly_id}/reviews` | `{"decision": "ACCEPTED" \| "REJECTED_FALSE_POSITIVE" \| "NEEDS_MORE_REVIEW", "reason": "..."}` (201), human only |
| `GET /{anomaly_id}/reviews` | Review history (append-only) |

Example anomaly, copied from a run on synthetic seed 1 (two long text fields shortened with "…"):

```json
{"anomaly_id": "ANM-1201D33565065F4986F9", "detector": "ROBUST_MAD", "detector_version": "1",
 "model_id": "MDL-A018597AEA8DD107A31D", "kind": "STATISTICAL", "level": "EVENT", "domain": "FINANCIAL",
 "entity_id": "ENT-DA2487C0ABEE5D0CA072", "entity_label": "Divya Quinn",
 "statement": "Record REC-6E8D9DB8645A51FDA958 has amount 61,032 INR, against a typical 2,959 INR for this subject (43 records; robust z 8.2).",
 "score": 8.22, "score_type": "ROBUST_Z", "threshold": 4.5, "severity_ratio": 1.8267, "score_is_probability": false,
 "direction": "HIGH",
 "features": [{"feature": "amount:INR", "value": 61031.79, "reference": 2958.82, "deviation": 8.22, "unit": "INR",
               "reference_kind": "subject median", "scale": "log1p"}],
 "evidence_refs": [{"case_id": "CASE-2026-001", "evidence_id": "EVD-D5F77CC6A67057FA9396",
                    "record_id": "REC-6E8D9DB8645A51FDA958",
                    "row_sha256": "4e0130d661b608e5d8fbf1867be47a9598cc99dda6dfed7a0f7cb4fe420afc80"}],
 "alternative_explanations": ["A legitimate one-off event (a large purchase, a long call, a backup or software update).", "…"],
 "status": "INFERRED", "first_detected_version": 1,
 "values": {"at": "2026-03-10T14:03:00Z", "feature": "amount:INR", "group_size": 43},
 "interpretation": "An anomaly score measures how unusual a record, pattern or r …",
 "review": null}
```

Real-time: `ANOMALY_DETECTED` events on the case stream `WS /api/trinetra/v1/cases/{case_id}/stream`
(Module 04).
