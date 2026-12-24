# Behaviour analysis API (Module 07)

Base path: `/api/trinetra/v1/cases/{case_id}/behaviour`. It is mounted by
`create_app(..., behaviour=…)` and included automatically with `orchestration=` and
`build_services(...).app()`.

* **Authentication:** every route needs `Authorization: Bearer …` (401) and case membership (403).
* **Rate limit:** per credential (429).
* **Errors:** `{"error", "detail", "error_id"?}`.
* **Version:** `version` defaults to the latest.

| Method & path | Purpose |
|---|---|
| `POST /run` | `{"interval": "day" \| "week" \| "month"}` (optional). Run or refresh analysis from the latest ER run (201). `unchanged: true` when inputs did not change |
| `GET /` | Run summary: subjects, findings by kind, baselines established and insufficient, subjects reused and recomputed, interpretation |
| `GET /versions` | All runs |
| `GET /subjects?offset=&limit=` | Analysed subjects with temporal profile, domains, features and graph context |
| `GET /subjects/{entity_id}` | One subject: profile, every baseline (including INSUFFICIENT_DATA with its reason), findings |
| `GET /subjects/{entity_id}/features?feature=` | Feature series per interval with values, observation counts and record ids (missing intervals are absent) |
| `GET /subjects/{entity_id}/activity` | Module 13 visualization contract: `series` (`{feature: [{x, y}]}`), `hour_histogram_utc`, `weekday_histogram`, change `markers`, interpretation |
| `GET /findings?kind=&entity_id=&status=&offset=&limit=` | Behavioural findings |
| `GET /findings/{finding_id}` | One finding with statement, values, method, uncertainty, alternative explanations and evidence references |

Example finding, copied from a run on synthetic seed 3 (one evidence reference shown):

```json
{"kind": "ACTIVITY_CHANGE", "status": "INFERRED",
 "statement": "Recorded calls changed from a median of 14 to 4 per week from 2026-W10 (decrease).",
 "values": {"after_median": 4.0, "before_median": 14.0, "candidates_tested": 11, "direction": "DECREASE",
            "feature": "calls", "p_adjusted": 0.00937, "p_value": 0.000852, "ratio": 0.31, "split_index": 8,
            "split_interval": "2026-W10"},
 "method": "Mann-Whitney U over all admissible splits, Bonferroni-adjusted",
 "uncertainty": {"case_volume_ratio": 1.25, "p_adjusted": 0.00937, "p_value": 0.000852},
 "alternative_explanations": ["A change in the subject's recorded activity in this evidence.",
                              "Evidence for the comparison periods may be incomplete or collected differently."],
 "evidence_refs": [{"case_id": "CASE-2026-001", "evidence_id": "EVD-8ADAB7B9302455DBBD19",
                    "record_id": "REC-A13514479A615A96BAD2",
                    "row_sha256": "178782876a2c684e36a19a32d968f1f07b29c4c32b5a5120c772ca5aead9b034"}]}
```

Real-time: `BEHAVIOUR_ANALYSIS_COMPLETED` events on the case stream
`WS /api/trinetra/v1/cases/{case_id}/stream` (Module 04).
