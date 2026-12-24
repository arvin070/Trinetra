# Evidence Verification and Chain of Custody API (Module 11)

* **Base path:** `/api/trinetra/v1/cases/{case_id}/verification`; the retention policy is at
  `/api/trinetra/v1/retention-policy`.
* **Mounting:** `create_app(..., verification=…)`, and automatically with `orchestration=`.
* **Authentication:** every route needs `Authorization: Bearer …` (401), case membership and VERIFY_EVIDENCE
  unless stated otherwise (403).
* **Errors:** `{"error", "detail", "error_id"?}`:
  * 404 for an unknown id or one outside the case;
  * 409 for a conflict (legal hold, already decided, disposed evidence, integrity failure);
  * 422 for validation;
  * 429 rate limit.

## Integrity

| Method & path | Purpose |
|---|---|
| `POST /integrity` | `{"evidence_ids"?}`. Verify (streamed SHA-256, row hashes, records digest) and quarantine failures. Returns `{checked, verified, failed, quarantined, results[], meaning}` |
| `GET /integrity` | Each evidence item with status (PROCESSED, INTEGRITY_QUARANTINED, DISPOSED, …) and its latest check (VERIFIED, FAILED or NOT_YET_VERIFIED) |

## Chain of custody

| Method & path | Purpose |
|---|---|
| `GET /custody?evidence_id=&category=` | Events in order (case-level events are included when filtering by evidence), plus `head` |
| `GET /custody/verify` | `{valid, entries, head, checkpoints, checkpoints_verified, audit_journal_valid, key_id, problems[], guarantee}` |
| `POST /custody/checkpoints` | Human. Creates a keyed checkpoint of the current head (201) |

## Lineage and reproducibility

| Method & path | Purpose |
|---|---|
| `GET /lineage/evidence/{evidence_id}` | Evidence, ingestion jobs, records, derived runs (algorithm versions, parameters, input and output hashes, intactness, upstream versions), citing findings, exports, PROV-O document |
| `GET /lineage/findings/{finding_id}` | The producing agent, task and workflow, plus each reference checked against the store |
| `POST /reproducibility` | `{"kind": "TIMELINE_RUN" \| "FUSION_RUN" \| "ENTITY_RESOLUTION_RUN" \| "GRAPH_VERSION" \| "BEHAVIOUR_RUN" \| "ANOMALY_RUN" \| "GAP_ANALYSIS", "version"}`. Timeline: REPRODUCED, OUTPUT_DIFFERS or INPUTS_NOT_RECONSTRUCTED. Others: INTEGRITY_ONLY |

## Findings verification

| Method & path | Purpose |
|---|---|
| `POST /findings` | `{"workflow_id"?}`. Verify findings (201). Each result: `verification` (REFERENCES_VERIFIED, INVALID_REFERENCES, INTEGRITY_FAILED, UNSUPPORTED, NO_EVIDENCE_CITED), `issues`, `factual_accuracy: "NOT_VERIFIED"`. Also `contradictions[]` |
| `GET /findings?version=` | A stored report |

## Manifests and bundles

| Method & path | Purpose |
|---|---|
| `GET /manifest` | The evidence inventory with hashes, metadata, derived runs and custody head; `manifest_sha256`; `mac` (HMAC-SHA256 with `key_id`) |
| `POST /manifest/verify` | `{"manifest"}` → `{valid, mac_verified, store[], problems[]}` |
| `GET /bundle?include_originals=false` | Zip bundle. Headers: `X-Bundle-SHA256`, `X-Manifest-SHA256`, `X-Includes-Originals`. Any human member can export metadata; `include_originals=true` requires a designated approver |
| `POST /bundle/verify` | Raw zip body (up to 512 MiB) → `{valid, index_mac_verified, manifest_mac_verified, files_checked, originals_checked, store_checked, problems[]}` |

## Retention, legal hold and disposition

| Method & path | Purpose |
|---|---|
| `GET /retention` | The policy in force, plus each evidence item's retention period, `retain_until`, holds, eligibility and disposition; all holds |
| `POST /api/trinetra/v1/retention-policy` | Administrator. `{"content": {"default_days", "by_domain"?}}` creates the next version (201) |
| `POST /legal-holds` | Designated approver. `{"reason", "authority_reference", "evidence_ids"?}` (whole case when omitted) (201) |
| `POST /legal-holds/{hold_id}/release` | Designated approver. `{"reason"}` |
| `POST /dispositions` | Custodian (INGEST_DATASET). `{"evidence_id", "method": "DESTROY_AFTER_RETENTION" \| "RETURN_TO_OWNER" \| "TRANSFER_TO_ARCHIVE", "reason", "early"?}` (201). Returns 409 under a legal hold |
| `POST /dispositions/{id}/decision` | Designated approver, not the requester. `{"decision": "APPROVE" \| "REFUSE", "note"}`. Returns 409 under a legal hold |
