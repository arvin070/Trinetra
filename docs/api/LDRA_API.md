# Legal Data Request Agent API (Module 10)

* **Base path:** case routes are under `/api/trinetra/v1/cases/{case_id}/ldra`; templates are under
  `/api/trinetra/v1/ldra/templates`.
* **Mounting:** the routes are mounted by `create_app(..., ldra=…)`, and automatically with `orchestration=`.
* **Authentication:** every route needs `Authorization: Bearer …` (401), plus the permissions in
  [LEGAL_REQUEST_WORKFLOW.md](../architecture/LEGAL_REQUEST_WORKFLOW.md) (403).
* **Errors:** `{"error", "detail", "error_id"?}`:
  * 422 validation (the failing validation codes are listed in `detail`);
  * 404 for an id outside the case;
  * 409 for an invalid lifecycle move or a stale version;
  * 429 rate limit.
* **No sending:** no route sends a request.

## Gap analysis

| Method & path | Purpose |
|---|---|
| `POST /gap-analysis` | Run the analysis (201). Returns `{version, unchanged, summary, interpretation, limitations, output_sha256}` |
| `GET /gap-analysis` | All analysis versions |
| `GET /gaps`, `GET /questions`, `GET /recommendations` | `?version=&status=&offset=&limit=` (limit ≤ 500). `status` filters recommendations: DRAFTABLE, NEEDS_SCOPE_REVIEW, REDUNDANT, UNSUPPORTED |

## Requests

| Method & path | Purpose |
|---|---|
| `POST /requests` | `{"recommendation_ids": [...], "template_id"?, "template_version"?, "analysis_version"?}` or `{"content": {...}}` for a manual draft (201) |
| `GET /requests?status=` | Requests of the case |
| `GET /requests/{id}` | The request: current content, content SHA-256, approval in force, manual-issue record, response count, next statuses, validation |
| `PATCH /requests/{id}` | `{"changes": {...}, "expected_version": n}`. DRAFT only. Editable fields: `purpose`, `justification`, `question`, `targets`, `supporting_evidence`, `recipient`, `template`, `priority`, `dataset_type` |
| `GET /requests/{id}/versions` | Every immutable version with its SHA-256 |
| `POST /requests/{id}/validate` | `{"stage": "draft" \| "submit" \| "approve", "authorization"?}` → `{valid, errors, warnings, issues[]}` |
| `POST /requests/{id}/submit` | DRAFT → UNDER_REVIEW |
| `POST /requests/{id}/review` | `{"decision": "APPROVE" \| "REJECT" \| "REQUEST_REVISION", "comment", "authorization"?, "expected_version"?}`. `authorization` = `{authority_type, authority_reference, issuing_authority, valid_until?, note?}` (required for APPROVE) |
| `GET`, `POST /requests/{id}/comments` | `{"text"}`. Append-only |
| `POST /requests/{id}/issued-manually` | `{"method", "issued_at", "external_reference", "note"?}`. Records an issue performed outside TRINETRA |
| `POST /requests/{id}/responses?source_name=&received_at=&provider_reference=&source_timezone=&trigger_analysis=true` | Raw file body (201). Ingested through M02. Returns `{response_id, accepted, evidence_id, ingestion, scope, incremental_workflow_id, request}` |
| `GET /requests/{id}/responses` | Imported responses with ingestion job, scope check and workflow id |
| `POST /requests/{id}/close` | `{"reason"}` |
| `GET /requests/{id}/history` | `{entries[], chain: {valid, entries, head \| broken_at_seq}}` |
| `GET /requests/{id}/export?format=json\|pdf\|docx&version=` | The document. Headers: `X-Document-State` (DRAFT or APPROVED), `X-Request-Version`, `X-Document-SHA256`, `X-Content-SHA256`, `Content-Disposition` (`…-v{n}-draft.pdf` or `…-approved.pdf`) |

## Templates

| Method & path | Purpose |
|---|---|
| `GET /api/trinetra/v1/ldra/templates` | All template versions with status (DRAFT_UNREVIEWED, LEGALLY_REVIEWED, RETIRED) and reviews |
| `POST /api/trinetra/v1/ldra/templates` | Administrator only. `{"template_id", "content": {title, jurisdiction, dataset_types, language?, sections[{key, heading, body}], legal_basis: null \| {text, references?}, notes?}}`. Each call creates the next version (201) |
| `POST /api/trinetra/v1/ldra/templates/{id}/versions/{v}/review` | Legal reviewer only. `{"decision": "LEGALLY_REVIEWED" \| "RETIRED", "reference", "note"?}` (201) |

## Example recommendation

From the synthetic timeline case (seed 7), `GET /recommendations?status=DRAFTABLE`. The identifiers are
fabricated.

```json
{"recommendation_id": "LRC-F58DE7719C82570C82E1", "objective": "TRACE_FUNDS_ONWARD",
 "objective_text": "Establish how funds received by an account referenced in the evidence were used",
 "question": "How were the funds received by account ACC7100003 used in the 7 days after they arrived?",
 "dataset_type": "BANK", "target": {"target_type": "BANK_ACCOUNT", "target_value": "ACC7100003"},
 "start_time": "2026-10-26T00:00:00Z", "end_time": "2026-11-05T00:00:00Z",
 "requested_categories": ["account_statement"],
 "justification": "Account ACC7100003 receives 2 transfer(s) in the case evidence between 2026-10-26T11:47:00Z and 2026-10-28T14:39:00Z, but the case holds no records of that account's own transactions; the use of those funds is not observed. The statement for the receipt period and the following 7 days is the minimum needed to observe onward movement.",
 "supporting_evidence": [
   {"case_id": "CASE-2026-001", "evidence_id": "EVD-4D49305FE4C9534B96E7", "record_id": "REC-15AB57C31FF35576A5AF",
    "row_sha256": "b9eb7c65fe5a114210d09ec3d966398452f6b296443b541c1aec15511fb9d8df", "source_name": "tl_bank.csv"},
   {"case_id": "CASE-2026-001", "evidence_id": "EVD-4D49305FE4C9534B96E7", "record_id": "REC-6BBB25195BCF5E1A9335",
    "row_sha256": "d87b3729399bcbb710db21981ab3f91c8f62e62859d7525d54c426605608ff0d", "source_name": "tl_bank.csv"}],
 "source_findings": [], "gap_ids": ["LGP-CF1645BE53ED581D88D6"], "source_evidence_id": null,
 "recipient": null, "coverage_in_case": {"records_in_window": 0, "sources": []}, "status": "DRAFTABLE", "issues": []}
```

## Example question

The `evidence_refs` field (10 records) is left out here:

```json
{"question_id": "LQN-A06E7DBFD14954BEA321", "kind": "SOURCE_CLOCK_OFFSET",
 "question": "Is the time zone of source EVD-7ADB99DA463C53C5A81C misdeclared? Its custodian can confirm the zone the timestamps were recorded in.",
 "why": "Source EVD-7ADB99DA463C53C5A81C records matched events 5 h 30 min later than the other source for 6 same-content events (spread 0 s); the offset matches a time-zone offset, so a misdeclared or undeclared source time zone is likely.",
 "resolution_path": "SOURCE_CORRECTION", "source_findings": ["TLG-13CCF02C568252EEB702"], "gap_id": null,
 "linked_recommendations": []}
```
