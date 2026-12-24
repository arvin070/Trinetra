# TRINETRA M01 API and host integration contract

Contract version: `trinetra.ingestion.v1`. Python factory:
`dfap.trinetra.api.create_app(service)`. There is intentionally no implicitly
configured global application. Supply a `CaseIngestionService` with trusted
AuthAdapter and CaseAdapter implementations, a persistent SQLiteRepository,
a JournalAuditAdapter using the same repository and a stable host-managed key,
a grant lookup, and a private scratch directory. The existing DFAP application
and its routes are unchanged. Do not mount them into this security boundary.

## POST /api/trinetra/v1/cases/{case_id}/sources

- Authentication: `Authorization: Bearer <host-issued credential>`.
- Query: `source_name`, `source_domain`, `grant_id`.
- Body: raw UTF-8 CSV or flat-object JSON bytes, not a filesystem path.
- Permissions: current case membership, active case, `INGEST_DATASET`.
- Source domains: CDR, IPDR, BANK, SOCIAL; the existing parser's event defaults
  remain CALL, IP_SESSION, TRANSACTION, SOCIAL, respectively.
- Default hard profile: 2 MiB input, 10,000 rows, 128 columns; host configuration
  may reduce these limits. One upload per app instance and one parse per service
  instance. Deploy a single worker for this laptop profile.

An `AdmissionGrant` is retrieved only through the host lookup. It binds grant
ID, case ID, exact filename, SHA-256 of the raw bytes, source domain, evidence
basis (SYNTHETIC / ANONYMISED / AUTHORISED), authority reference, human approver,
and timezone-aware expiry. The approver must currently hold AUTHORIZE_REQUEST,
case access, human status and designated-approver status. Approval is checked
again after parsing. User/model-supplied claims of authorisation are insufficient.
Grant persistence, revocation and identity attestation belong to the host;
in-memory grants and mock adapters in tests are synthetic fixtures only.

Success: HTTP 200, an envelope containing contract version, case ID, batch ID,
source name/domain/hash, grant/basis/authority/approver, ingestion actor/time,
events, provenance metadata, and the original row-validation report. The
interpretation marker explicitly describes observed source records rather than
verified real-world facts. Parser helper fields remain available to M02; this
envelope is not a replacement for frozen canonical Parquet schemas.

Exact re-upload of the same name, bytes, and domain in a case returns the
original batch; replay is audited. Different bytes or domain under an existing
name fail with 409. Use the original source identity consistently: DFAP event
IDs include the filename and row index. No automatic renaming or reidentification
is performed. Different cases may contain the same original event IDs and are
distinguished by the case/batch envelope.

## GET /api/trinetra/v1/cases/{case_id}/batches/{batch_id}

Requires an authenticated principal with current membership, active case and
VERIFY_EVIDENCE. Returns the same envelope after verifying its journal-bound
digest, source bytes, and case scope. Querying a valid batch in another case
does not return it, even for a user assigned to both cases. Reads are audited.
There is no API for listing all cases, fetching arbitrary files, approving
grants, executing tools, invoking models, or dispatching external requests.

## Errors and storage guarantees

| Status | Meaning |
|---|---|
| 401 | Missing/invalid credential; Bearer challenge supplied |
| 403 | Case/action/grant/approver access denied |
| 404 | No batch within the authorised case |
| 409 | Conflicting source identity or evidence integrity failure |
| 413 | HTTP upload exceeds byte bound, including chunked bodies |
| 422 | Invalid filename, source domain, structure or service input limit |
| 429 | Current upload or parser slot occupied |

Infrastructure/audit failures do not produce a success response. Evidence and
its acceptance audit commit in the same SQLite transaction. Failed transactions
roll back both. Raw bytes are stored with the case-scoped result. Audit records
contain identifiers and digests, not credentials or raw evidence contents.
Duplicate JSON fields, nested JSON values, nonfinite JSON numbers, invalid UTF-8,
NUL bytes, path-bearing filenames and inconsistent CSV columns are rejected.
Individual semantically invalid rows remain in DFAP's rejection accounting.

## Deployment limitations

This slice does not provision production users, approve real evidence, implement
an identity provider, migrate legacy data, export M02-resolved Parquet artifacts,
or expose a TRINETRA UI. The service accepts trusted adapters; a malicious host
adapter can defeat its own trust boundary. Use private filesystem permissions,
stable externally managed audit keys, and appropriate host storage protection.
The journal is authenticated, but no external checkpoint, encrypted-at-rest
database, or crash/power-loss certification is provided here. Integrity reads
scan journal history and need a later indexed/checkpointed design at scale.
Upload deadlines and deployment-wide rate limits remain host responsibilities.
Full 12 GB laptop and live GPU/model tests remain outstanding.
