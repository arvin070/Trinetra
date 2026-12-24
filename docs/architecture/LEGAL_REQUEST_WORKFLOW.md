# Legal request workflow (program Module 10)

This is the lifecycle of a TRINETRA evidence request, from evidence gap to closure. TRINETRA prepares the
request and records what happens to it. People issue it, outside TRINETRA.

```mermaid
stateDiagram-v2
  [*] --> DRAFT: create (from a recommendation or by hand)
  DRAFT --> DRAFT: edit (new immutable version)
  DRAFT --> UNDER_REVIEW: submit (validation "submit" passes)
  UNDER_REVIEW --> DRAFT: request revision (comment)
  UNDER_REVIEW --> REJECTED: reject (comment)
  UNDER_REVIEW --> APPROVED: approve (validation "approve" passes;\nbound to version hash)
  APPROVED --> ISSUED_MANUALLY: record manual issue\n(method, time, external reference)
  ISSUED_MANUALLY --> RESPONSE_RECEIVED: import response (M02)
  RESPONSE_RECEIVED --> RESPONSE_RECEIVED: further response
  DRAFT --> CLOSED: abandon
  APPROVED --> CLOSED: withdraw before issue
  REJECTED --> CLOSED
  ISSUED_MANUALLY --> CLOSED: no response / withdrawn
  RESPONSE_RECEIVED --> CLOSED
  CLOSED --> [*]
```

Any other move returns 409. Moves are checked inside a transaction against the status and version the
caller read, so a concurrent change also returns 409.

## Roles and permissions

These are LDRM permissions, enforced per case by `CaseGuard`. The users named are the mock adapter's.

| Step | Permission | Also required | Mock users |
|---|---|---|---|
| Run gap analysis | VERIFY_EVIDENCE | — | investigators, supervisor, admin |
| Read gaps, recommendations, requests, documents | VIEW_REQUEST | — | all |
| Create, edit a draft | CREATE_REQUEST, EDIT_DRAFT | human | investigators, admin |
| Submit for review | SUBMIT_REQUEST | human | investigators, admin |
| Comment | VIEW_REQUEST | human | all |
| Request revision, reject | REVIEW_LEGAL (or AUTHORIZE_REQUEST) | human, designated approver, not an author, editor or submitter | legal-001, sup-001 |
| Approve | AUTHORIZE_REQUEST | human, designated approver, not an author, editor or submitter | legal-001, sup-001 |
| Record manual issue | DISPATCH_REQUEST | human | sup-001, admin |
| Import response | RECEIVE_RESPONSE + INGEST_DATASET | human; the original approver must still be a designated approver | investigators, supervisor, admin |
| Close | CLOSE_REQUEST | human; reason of at least 10 characters | investigators, supervisor, admin |
| Create template versions | MANAGE_PROVIDERS (administrator role) | — | admin |
| Review a template version | REVIEW_LEGAL | human, designated approver, not the version's author | legal-001 |

## Step by step

1. **Gap analysis** (`POST /gap-analysis`, or A24 in `EVIDENCE_GAP_RESOLUTION`). It produces a new,
   immutable analysis version when its inputs changed: records, upstream runs, anomaly reviews, request
   statuses or parameters.
2. **Draft.** A draft can be created from 1–10 recommendations of one dataset, or by hand. REDUNDANT and
   UNSUPPORTED recommendations are refused. The draft records the evidence-supported scope
   (`recommended_scope`), so later edits that widen it are flagged. The default template is the built-in
   unreviewed one; choose a legally reviewed, jurisdiction-specific template before approval.
3. **Edit.** Only a DRAFT can be edited. Pass `expected_version`; each edit is a new immutable version.
4. **Submit.** Validation at the `submit` stage must have no errors. A recipient is required (name, plus a
   provider id or address).
5. **Review.** A designated reviewer requests a revision (back to DRAFT, with a REVISION_REQUEST comment) or
   rejects (a REJECTION comment). Every decision needs a comment of at least 10 characters.
6. **Approve.** Validation at the `approve` stage must pass:
   * the template is LEGALLY_REVIEWED and has legal-basis text;
   * the approver supplies `authority_type`, `authority_reference` and `issuing_authority`, and optionally
     `valid_until`.

   The approval is stored bound to the version number and its content SHA-256. Only that version's document
   is APPROVED.
7. **Export.** JSON, PDF or DOCX of any version, each marked DRAFT or APPROVED and audited.
8. **Issue (outside TRINETRA).** An authorized person issues the approved document through the official
   channel. A person with DISPATCH_REQUEST then records it with `issued-manually`:
   * a method from `REGISTERED_POST`, `COURIER`, `IN_PERSON`, `MANUAL_PORTAL`, `OFFICIAL_EMAIL_SENT_MANUALLY`,
     `GOVERNMENT_GATEWAY_MANUAL`, `OTHER_MANUAL`;
   * the issue time, which cannot be before the approval or in the future;
   * the issuing office's external reference.
9. **Response.** The lawfully obtained response file is imported through `POST /responses`, which goes
   through M02 ingestion with a single-use grant derived from the approval. Its scope is checked against the
   approved targets and periods. An incremental investigation workflow starts unless `trigger_analysis=false`
   is passed.
10. **Close**, with a reason.

## Workflow approval checkpoint versus request approval

In `EVIDENCE_GAP_RESOLUTION`, the M04 `LEGAL_DATA_REQUEST` checkpoint is a designated approver's decision that
the drafted requests may proceed. It does **not** approve any request. Each request still goes through its
own review and approval, with authorization fields, and the test suite checks that every request is still
DRAFT after the workflow completes.

## History and audit

* **History:** every action appends a `trinetra_ldra_history` entry: actor, action, from and to status,
  request version and payload. Each entry is hash-chained to the previous one. `GET /history` returns the
  entries and the chain verification (`valid`, `entries`, `head` or `broken_at_seq`).
* **Records:** comments, approvals, responses and versions are append-only tables.
* **Audit journal:** each action is also written to the HMAC-chained TRINETRA audit journal
  (`LDRA_REQUEST_CREATED`, `LDRA_SUBMITTED_FOR_REVIEW`, `LDRA_APPROVED`, `LDRA_ISSUED_MANUALLY`,
  `LDRA_RESPONSE_IMPORTED`, `LDRA_DOCUMENT_EXPORTED`, `LDRA_SEPARATION_OF_DUTIES`, …).
