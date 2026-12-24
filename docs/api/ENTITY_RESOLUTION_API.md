# Entity resolution API (Module 05)

Base `/api/trinetra/v1`, which is the TRINETRA convention; the proposed bare `/api/v1/...` is not
used, so as not to collide with the legacy DFAP API. Mounted by `create_app(..., resolution=…)` and
`build_services(...).app()`.

* **Authentication and authorization:** every route needs `Authorization: Bearer …` (401) and membership of the case (403). Decisions need a human reviewer.
* **Errors:** `{"error", "detail", "error_id"?}`.
* **Rate limit:** per credential digest (429).
* **Pagination:** `offset` ≥ 0, `limit` 1–500.
* **OpenAPI tag:** `entity-resolution`.

| Method & path | Purpose |
|---|---|
| `POST /cases/{case_id}/entity-resolution/run` | `{"mode": "auto" \| "incremental" \| "full"}`. Run the agent and return the versioned run (201). `unchanged: true` if nothing changed |
| `POST /cases/{case_id}/entities/resolve` | Unchanged M02-era route (= `run` with `auto`) |
| `GET /cases/{case_id}/entity-resolution/status` | Latest version, `up_to_date`, summary, review-task counts, calibration, fusion input, candidate-generation statistics, last 10 executions |
| `GET /cases/{case_id}/entities?entity_type=&status=&verification=&q=&offset=&limit=&version=` | Entity profiles (a list, compatible with the earlier API); `X-Total-Count` header; `q` searches the folded display name or value |
| `GET /cases/{case_id}/entities/{entity_id}?version=` | Profile plus related review items, review tasks and conflicts |
| `GET /cases/{case_id}/entities/{entity_id}/evidence?offset=&limit=` | Evidence references (record id, row SHA-256, field, role, time); originals stay behind the evidence API |
| `GET /cases/{case_id}/entities/{entity_id}/history` | Versions (lineage), successors, and every decision with previous and applied run versions |
| `GET /cases/{case_id}/entity-resolution/candidates?outcome=&entity_id=&offset=&limit=` | Pair decisions with features, similarity scores, matching and conflicting attributes, evidence references, and a `comparison` block for side-by-side views |
| `GET /cases/{case_id}/entity-resolution/conflicts?kind=&offset=&limit=` | Conflicts (see [review workflow](../architecture/ENTITY_REVIEW_WORKFLOW.md)) |
| `GET /cases/{case_id}/entity-resolution/review-tasks?status=` | `OPEN`, `RESOLVED`, `REOPENED`, `OBSOLETE` |
| `GET /cases/{case_id}/entities/review-queue` | Current review queue (earlier route) |
| `POST /cases/{case_id}/entity-resolution/review` | One decision (below) |
| `POST /cases/{case_id}/entities/merge` | `{"entity_ids": [...], "reason": "...", "review_id"?}` |
| `POST /cases/{case_id}/entities/split` | `{"entity_id", "mention_ids": [...], "reason", "review_id"?}` |
| `POST /cases/{case_id}/entities/operations/{operation_id}/undo` | `{"reason"}` |

## Review request

```json
POST /api/trinetra/v1/cases/CASE-2026-001/entity-resolution/review
{"action": "ACCEPT", "review_id": "ERR-5E11B21F176C58C4A893",
 "reason": "Alias confirmed in recorded statement",
 "supporting_evidence": [{"evidence_id": "EVD-…", "record_id": "REC-…"}]}
```

| Field | Used by |
|---|---|
| `action` | `ACCEPT`, `REJECT`, `REQUEST_EVIDENCE`, `MERGE`, `SPLIT`, `CORRECT_ATTRIBUTE`, `DISPUTE` |
| `entity_ids` or `review_id` | all (ACCEPT/REJECT: two entities) |
| `mention_ids` | `SPLIT` (moved mentions), `DISPUTE` (optional subset) |
| `attribute`, `value` | `CORRECT_ATTRIBUTE` (`canonical_name` only) |
| `supporting_evidence` | records of the reviewed entities; required for `CORRECT_ATTRIBUTE` |
| `gap` | `REQUEST_EVIDENCE`, in the LDRA format (`target_type`, `target_value`, `dataset_type`, `provider_id`, `start_time`, `end_time`, `justification`) |
| `reason` | required explanation (1–2000 characters) |

Unknown fields are rejected (422). The response is the stored decision with
`applies_on_next_run: true`.

## Candidate item (abridged)

```json
{"pair": ["MEN-…", "MEN-…"], "entity_ids": ["ENT-…", "ENT-…"], "outcome": "AMBIGUOUS_MATCH",
 "rule": "FS_REVIEW_BAND", "model_posterior": 0.62, "probability_basis": "MODEL_POSTERIOR_UNCALIBRATED",
 "calibrated_probability": null, "match_weight": 6.4,
 "features": [{"feature": "name", "level": "EXACT", "similarity": 1.0,
               "scores": {"jaro_winkler": 1.0, "levenshtein": 1.0, "token_sort": 1.0, "token_set": 1.0,
                          "bigram_dice": 1.0, "phonetic": 1.0, "transliteration_equal": true}},
              {"feature": "strong_identifier", "state": "DISAGREE", "weight": -1.6}, "…"],
 "matching_attributes": ["name"], "conflicting_attributes": ["strong_identifier"],
 "evidence_refs": [{"case_id": "…", "evidence_id": "…", "record_id": "…", "row_sha256": "…"}],
 "explanation": "Plausible match without a strong shared identifier …",
 "comparison": {"features": {"name": "EXACT", "strong_identifier": "DISAGREE"}, "similarity_scores": {"…": 1.0}}}
```

## Real-time events

These are published on the M04 event bus, case-scoped, and available through
`WS /api/trinetra/v1/cases/{case_id}/stream` and `GET /workflows/{id}/events`:
* `ENTITY_CREATED`, `ENTITY_UPDATED`, `ENTITY_MERGED`, `ENTITY_SPLIT`;
* `ENTITY_MATCH_PROPOSED`, `ENTITY_CONFLICT_DETECTED`, `ENTITY_REVIEW_REQUIRED`;
* `ENTITY_RESOLUTION_COMPLETED`.

Payload: `{er_run_version, entity_ids (≤ 200 per event), count, chunk, review_ids | conflict_ids | mode}`.

Inside a workflow, the orchestrator announces completion, so it is not duplicated. These contracts
prepare the Module 13 Entity Explorer: profiles, type filters, evidence views, candidate
comparisons, confidence and uncertainty fields, conflicting attributes, review queues, merge and
split history, version history and execution progress.
