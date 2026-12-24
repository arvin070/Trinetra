# Forensic Reporting API (Module 12)

Mounted by `create_app(..., orchestration=orc)` (or `reporting=`), under `/api/trinetra/v1`. Every route
needs `Authorization: Bearer <token>` and is rate limited per credential. Errors use the standard TRINETRA
error body: 401 unauthenticated, 403 not allowed (including separation of duties and redaction below the
role's floor), 404 not found or not in this case, 409 lifecycle conflict or stale `expected_version`,
422 invalid input, and 409 `EVIDENCE_INTEGRITY_FAILURE` when finalization finds a citation or evidence problem.

A report is addressed under its own case only; asking for it under another case returns 404.
Architecture: [../architecture/FORENSIC_REPORTING_AGENT.md](../architecture/FORENSIC_REPORTING_AGENT.md).

## Reports

| Method and path | Who | Body / query | Result |
|---|---|---|---|
| `POST /cases/{case}/reports` | Human with VERIFY_EVIDENCE | `{template_id?, workflow_id?, objectives?: [str], use_model?: bool}` | 201, the new DRAFT report (id, number, version 1, content hash, validation counts, summary mode, template, checkpoint) |
| `GET /cases/{case}/reports` | Case member with VIEW_REQUEST | | Every report of the case with status, current version and validation counts |
| `GET /cases/{case}/reports/{id}` | VIEW_REQUEST | `?version=&redaction=NONE\|PARTIAL\|FULL` | The version's content, redacted by role (default: the least redaction the role allows) |
| `GET /cases/{case}/reports/{id}/versions` | VIEW_REQUEST | | Version number, time, author, reason, content SHA-256 |
| `GET /cases/{case}/reports/{id}/history` | VIEW_REQUEST | | Hash-chained history entries and `integrity: {valid, entries, head}` |

Reports produced by the STANDARD_INVESTIGATION workflow are created by the agent (step `forensic_reporting`);
their id is in the step's result artifacts (`report_id`, `report_api`).

## Review lifecycle

| Method and path | Who | Body | Effect |
|---|---|---|---|
| `POST .../{id}/investigator-review` | Human with VERIFY_EVIDENCE | `{expected_version, observations?: [str \| {text, evidence_refs?}], dispositions?: {finding_id: {disposition: ACCEPTED\|DISPUTED\|EXCLUDED, reason}}, note?}` | New DRAFT version marked as investigator-reviewed. Observation references are validated |
| `POST .../{id}/regenerate` | Human with VERIFY_EVIDENCE | `{expected_version, use_model?}` | New DRAFT version from the current stored outputs; needs a new investigator review |
| `POST .../{id}/submit` | Human with VERIFY_EVIDENCE | `{expected_version, note?}` | UNDER_REVIEW. 409 unless the current version had an investigator review |
| `POST .../{id}/review` | Designated approver with AUTHORIZE_REQUEST, not an author, reviewer, submitter or the workflow's initiator | `{expected_version, decision: APPROVE\|REQUEST_REVISION, comment}` | APPROVED (bound to the content SHA-256; decides the workflow's FINAL_REPORT checkpoint when there is one) or REVISION_REQUESTED |
| `POST .../{id}/finalize` | Designated approver (same separation of duties) | `{expected_version, comment}` | FINALIZED after re-verifying every cited evidence item and citation; immutable afterwards |

The workflow checkpoint can also be decided through `POST /approvals/{approval_id}/approve` or `/reject` (Module 04):
APPROVED applies the same rules to the report (it must be UNDER_REVIEW); REJECTED returns an
UNDER_REVIEW or APPROVED report for revision and blocks the workflow step.

## Exports and citations

| Method and path | Who | Query / body | Result |
|---|---|---|---|
| `GET .../{id}/export` | VIEW_REQUEST | `?format=json\|pdf\|docx&version=&redaction=` | The file. Headers: `X-Trinetra-Report-State` (DRAFT, UNDER_REVIEW, REVISION_REQUESTED, APPROVED, FINALIZED), `X-Trinetra-Redaction`, `X-Trinetra-Document-SHA256`, `X-Trinetra-File-SHA256`, `Content-Disposition`, `Cache-Control: no-store`. Recorded in `trinetra_report_exports` and the custody chain |
| `POST .../{id}/citations/verify` | Human with VERIFY_EVIDENCE | `{citation_id? \| citation_token?, version?}` | The citation's evidence, record, source and row number, and a fresh check: `valid`, `issues`, `integrity` |

Redaction policies (`NONE`, `PARTIAL`, `FULL`) and the role rules are described in the architecture
document, section 9. Exports use at least the template's `minimum_redaction`.

## Templates

| Method and path | Who | Body | Result |
|---|---|---|---|
| `GET /report-templates` | Any user with VIEW_REQUEST | | Every version of every template |
| `GET /report-templates/{template_id}/history` | VIEW_REQUEST | | The versions of one template |
| `POST /report-templates/{template_id}` | Administrator | `{content: {title, report_type, sections, options?, notes?, retired?}}` | 201, the new version (versions are immutable) |

`options`: `max_statements_per_section` (1-5000), `include_figures`, `include_citation_appendix`,
`minimum_redaction`, `summary_sentences` (1-12). `sections` must include `case_information`, `integrity`,
`gaps_limitations` and `references`.

## Workflow parameters

`POST /workflows` accepts two new parameters for STANDARD_INVESTIGATION: `report_template` (a template id)
and `report_use_model` (boolean; uses the configured model gateway, validated, with deterministic fallback).

## Events

`REPORT_GENERATED` (agent step completed) and `REPORT_STATUS_CHANGED` (`report_id`, `report_number`,
`from_status`, `to_status`, `report_version`) on the event bus.
