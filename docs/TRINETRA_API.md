# TRINETRA HTTP API (v1)

Base path `/api/trinetra/v1`. Every route requires `Authorization: Bearer <token>`
resolved by the host `AuthAdapter`, plus membership of the case in the path and
the stated permission. Mount with `bootstrap.build_services(...).app()` or
`create_app(engine=…, fusion=…, resolution=…)`; `create_app(service)` keeps the
original M01 routes (see [TRINETRA_M01_API.md](TRINETRA_M01_API.md)).

Entity resolution routes (run modes, status, filtered and paginated entities, evidence, history, candidates,
conflicts, review tasks, review decisions) are documented in [api/ENTITY_RESOLUTION_API.md](api/ENTITY_RESOLUTION_API.md).
Knowledge graph routes are documented in [api/GRAPH_API.md](api/GRAPH_API.md).
Behaviour analysis routes are documented in [api/BEHAVIOUR_ANALYSIS_API.md](api/BEHAVIOUR_ANALYSIS_API.md).
Anomaly detection routes are documented in [api/ANOMALY_DETECTION_API.md](api/ANOMALY_DETECTION_API.md).
Timeline routes are documented in [api/TIMELINE_API.md](api/TIMELINE_API.md).
Legal Data Request Agent routes are documented in [api/LDRA_API.md](api/LDRA_API.md).
Evidence verification and chain-of-custody routes are documented in [api/EVIDENCE_VERIFICATION_API.md](api/EVIDENCE_VERIFICATION_API.md).
Forensic report routes (generation, review, approval, finalization, redacted exports, templates) are documented in
[api/REPORTING_API.md](api/REPORTING_API.md).
Investigation Command Centre routes (`/me`, `/command-centre/overview`, `/cases` management, `/cases/{case}/admissions`,
`/cases/{case}/agent-board`, `/cases/{case}/security`, `/audit`, and the server-sent-events stream
`/cases/{case}/events/live`) are documented in [frontend/COMMAND_CENTRE.md](frontend/COMMAND_CENTRE.md).
Security routes (`/auth/login`, `/auth/logout`, `/auth/session`, `/auth/password`, `/auth/mfa/*`, `/admin/users…`,
`/security/rbac`, `/security/posture`, `/security/privacy`, `/security/maintenance`) are documented in
[security/ACCESS_CONTROL.md](security/ACCESS_CONTROL.md) and [security/SECURITY_ARCHITECTURE.md](security/SECURITY_ARCHITECTURE.md); mount them with `create_app(..., security=…)`.
AI Investigation Assistant routes (`/cases/{case}/assistant`, conversations, messages and their server-sent-events
stream, stateless queries, citations, proposed actions, `/assistant/providers`) are documented in
[architecture/AI_INVESTIGATION_ASSISTANT.md](architecture/AI_INVESTIGATION_ASSISTANT.md); mount them with `create_app(..., assistant=…)`.
Orchestration routes (agents, workflows, approvals, context, WebSocket stream) are documented in
[api/ORCHESTRATION_API.md](api/ORCHESTRATION_API.md); mount them with `create_app(..., orchestration=…)`.

Errors use one shape: `{"error": "<CODE>", "detail": "<public text>", "error_id": "ERR-…"}`.
Codes: `AUTHENTICATION_REQUIRED` 401, `ACCESS_DENIED` 403, `NOT_FOUND` 404,
`CONFLICT` / `EVIDENCE_INTEGRITY_FAILURE` 409, `INVALID_SOURCE` / `VALIDATION_FAILED` 422,
`CAPACITY_EXCEEDED` 429 (with `Retry-After`), `INTERNAL_ERROR` 500 (no internals).
Upload bodies over the limit return 413.

## Evidence ingestion

| Method & path | Permission | Purpose |
|---|---|---|
| `POST /cases/{case_id}/evidence?source_name=&grant_id=[&declared_domain=&source_timezone=&day_first=&reference_year=&default_country_code=&default_currency=&field_overrides=]` | `INGEST_DATASET` | Raw bytes in the body. Returns 202 `{evidence_id, job_id, status, source_sha256}` |
| `GET /cases/{case_id}/evidence` | `VERIFY_EVIDENCE` | Evidence list with status and detected domain |
| `GET /cases/{case_id}/evidence/{evidence_id}` | `VERIFY_EVIDENCE` | Metadata, integrity check, processing history, jobs |
| `GET /cases/{case_id}/evidence/{evidence_id}/original` | `VERIFY_EVIDENCE` | Original bytes (audited read) |
| `GET /cases/{case_id}/jobs/{job_id}` | `VERIFY_EVIDENCE` | Status (`QUEUED`, `RUNNING`, `COMPLETED`, `COMPLETED_WITH_REJECTIONS`, `QUARANTINED`, `FAILED`), live progress, validation report, error summary |
| `GET /cases/{case_id}/records?evidence_id=&offset=&limit=&include_duplicates=` | `VERIFY_EVIDENCE` | `trinetra.evidence.v1` records (limit 1–1000) |
| `GET /cases/{case_id}/quarantine?evidence_id=` | `VERIFY_EVIDENCE` | Source- and record-level quarantine entries with pointers and reason codes |

**Admission grant.** `grant_id` must name a host-issued `AdmissionGrant` for the
same case, file name and SHA-256, approved by a human designated approver with
`AUTHORIZE_REQUEST`, unexpired, with basis `SYNTHETIC`, `ANONYMISED` or
`AUTHORISED`. `source_domain` in the grant is either the declared domain or
`AUTO` (auto-detection approved). Without a valid grant nothing is stored.

**Quarantine reasons.** `UNSUPPORTED_FORMAT`, `MALFORMED_SOURCE`,
`SCHEMA_NOT_DETECTED`, `SCHEMA_AMBIGUOUS`, `REQUIRED_FIELDS_UNMAPPED`,
`MALFORMED_RECORD_RATIO_EXCEEDED` (source); `MISSING_REQUIRED_FIELD`,
`INVALID_TIMESTAMP`, `AMBIGUOUS_TIMESTAMP`, `INVALID_IDENTIFIER`,
`INVALID_AMOUNT`, `INVALID_DURATION`, `COLUMN_COUNT_MISMATCH`,
`MALFORMED_JSON_LINE`, `UNRECOGNIZED_LOG_LINE`, … (record). Quarantined
originals are still preserved and readable.

**Validation report** (`job.report`): format, headers, mapping (domain, field
map, confidence, status, candidates, unmapped headers), counts of seen /
accepted / rejected / duplicate records, rejection reasons, timestamp status
counts, warning summary, records digest, parser/engine/schema versions.

## Fusion

| Method & path | Permission | Purpose |
|---|---|---|
| `POST /cases/{case_id}/fusion/runs` | `VERIFY_EVIDENCE` | Run the Digital Footprint Fusion Agent. Returns the new version, or the latest with `unchanged: true` if evidence and reviews are unchanged |
| `GET /cases/{case_id}/fusion/runs/{version or latest}` | `VERIFY_EVIDENCE` | Stored run (hash-verified) with `delta` against the previous version |
| `GET /cases/{case_id}/fusion/review-queue` | `VERIFY_EVIDENCE` | Correlations needing review |
| `POST /cases/{case_id}/fusion/correlations/{correlation_id}/review` | `VERIFY_EVIDENCE`, human | Body `{"decision": "ACCEPT"\|"REJECT", "reason": "…"}`; applied on the next run |
| `GET /cases/{case_id}/fusion/runs` | `VERIFY_EVIDENCE` | Version history: run id, version, author, input/review digests, output hash and delta of every run (no bodies) |
| `GET /cases/{case_id}/fusion/calibration` | `VERIFY_EVIDENCE` | Calibration in force: `NONE`, `SERVICE_DEFAULT`, `CASE` or `WITHDRAWN`, with its method, training size, label source, Brier and ECE |
| `POST /cases/{case_id}/fusion/calibration` | `VERIFY_EVIDENCE`, human | Body `{"reason": "…"}`. Fits a Platt calibrator on this case's ACCEPT/REJECT decisions on probabilistic correlations in the latest run (≥ 20, both classes, else 422). Applied on the next run, which becomes a new version |
| `POST /cases/{case_id}/fusion/calibration/withdraw` | `VERIFY_EVIDENCE`, human | Body `{"reason": "…"}`. Returns the case to uncalibrated belief; history is kept (append-only) |

Correlation types: `CO_ATTRIBUTED`, `OBSERVED_WITH`, interactions (`CALLED`,
`TRANSFERRED_TO`, `EMAILED`, `INTERACTED_WITH`, `CONNECTED_TO`, `ACCESSED`,
`ASSOCIATED_WITH`), `SAME_IDENTIFIER_ACROSS_SOURCES`, `POSSIBLE_SAME_IDENTIFIER`,
`TEMPORAL_CO_OCCURRENCE`, `IDENTIFIER_ATTRIBUTION_CONFLICT`. Statuses:
`CONFIRMED`, `INFERRED`, `CANDIDATE`, `REJECTED`, `CONTRADICTED`,
`CONFIRMED_BY_REVIEW`, `REJECTED_BY_REVIEW`. Each carries `source_refs`
(case, evidence, record, row SHA-256), `features` with masses, `confidence`
(`belief`, `disbelief`, `uncertainty`, `conflict`, `calibration`) and an
`explanation`. Accepting an `IDENTIFIER_ATTRIBUTION_CONFLICT` means "alias";
rejecting it means "shared identifier".

Calibration: `confidence.belief` is Dempster-Shafer evidence mass. When a
calibration is in force, probabilistic correlations also carry
`confidence.calibrated_probability` and the run's `calibration` block names
the calibration id, training size, label source and whether its metrics are
in-sample. The accept/candidate/reject rule always uses `belief`: calibration
adds a probability, it does not change which correlations are accepted. The
calibration id is part of a run's inputs (`input.calibration_id`), so fitting
or withdrawing one yields a new version.

## Entity resolution

| Method & path | Permission | Purpose |
|---|---|---|
| `POST /cases/{case_id}/entities/resolve` | `VERIFY_EVIDENCE` | Run the Entity Resolution Agent (versioned, idempotent) |
| `GET /cases/{case_id}/entities?entity_type=` | `VERIFY_EVIDENCE` | `PERSON`, `ORGANIZATION`, `PHONE`, `EMAIL`, `FINANCIAL_ACCOUNT`, `IP_ADDRESS`, `DEVICE`, `SOCIAL_ACCOUNT`, `ACCOUNT_USERNAME` |
| `GET /cases/{case_id}/entities/{entity_id}` | `VERIFY_EVIDENCE` | Canonical profile, mentions with source refs, match links and features, contradictions, related review items |
| `GET /cases/{case_id}/entities/review-queue` | `VERIFY_EVIDENCE` | `POSSIBLE_MATCH`, `SHARED_IDENTIFIER_CONFLICT`, `SHARED_INFRASTRUCTURE`, `POSSIBLE_SAME_IDENTIFIER`, `CONSTRAINT_CONFLICT` |
| `POST /cases/{case_id}/entities/merge` | `VERIFY_EVIDENCE`, human | `{"entity_ids": [...], "reason": "…"}` — same entity type only |
| `POST /cases/{case_id}/entities/split` | `VERIFY_EVIDENCE`, human | `{"entity_id": "…", "mention_ids": [...], "reason": "…"}` |
| `POST /cases/{case_id}/entities/operations/{operation_id}/undo` | `VERIFY_EVIDENCE`, human | `{"reason": "…"}` |

Operations are append-only and take effect on the next `resolve`. Cross-case
comparison is a service method (`EntityResolutionService.compare_across_cases`)
that requires membership of both cases and a `CrossCaseAuthorization` approved by
an independent human approver; it returns candidates only and never merges.
