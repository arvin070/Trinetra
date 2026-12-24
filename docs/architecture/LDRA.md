# Legal Data Request Agent (program Module 10)

The Legal Data Request Agent (LDRA) prepares evidence requests. It does not send them. It has two agents,
with version `trinetra.ldra.v2` (v1 was the Module 04 drafting-only adapter):

| Agent | Capability | Role |
|---|---|---|
| `A24-EVIDENCE-GAP-IDENTIFICATION` | `EVIDENCE_GAP_IDENTIFICATION` | Finds missing and conflicting evidence and unresolved questions; recommends minimum-scope requests |
| `A07-LEGAL-DATA-REQUEST` | `LEGAL_REQUEST_DRAFTING` | Creates DRAFT requests from those recommendations, or from investigator-supplied gaps |

Code: `dfap/trinetra/ldra/{model,analysis,templates,documents,validation,service,api,synthetic}.py`.
Migration: `011_ldra.sql`. The lifecycle and the roles are described in
[LEGAL_REQUEST_WORKFLOW.md](LEGAL_REQUEST_WORKFLOW.md), and the routes in [../api/LDRA_API.md](../api/LDRA_API.md).

Everything here is deterministic, and no model or LLM is used. Each output has to trace back to evidence and
must carry no legal wording of its own, so a generative model would add risk without adding any value.

## 1. Audit (M10.01)

| Existing component | Finding | Decision |
|---|---|---|
| LDRM `dfap/ldrm_subsystem` (about 10k lines) | Full lawful-request lifecycle: 22 states through SENT and INGESTED. Provider registry, connectors (email, API, SFTP, sandbox), dispatch guard, signing, response verification | **Kept unchanged** as the provider and dispatch system. LDRA never calls its dispatch, connector or provider code; a static test enforces this |
| LDRM `ScopeValidator` | Dataset ↔ target compatibility, identifier formats, bounded aware windows, categories, justification | **Reused** for every target in a request |
| LDRM `PackageService` | Canonical JSON and SHA-256 of a request version | The same canonical-JSON-and-SHA-256 approach is used for request versions, approvals and documents (via TRINETRA's `canonical_json`) |
| LDRM enums | `DatasetType`, `TargetType`, `AuthorityType` | **Reused** |
| LDRM `AccessPolicy` and permissions | CREATE_REQUEST, EDIT_DRAFT, SUBMIT_REQUEST, REVIEW_LEGAL, AUTHORIZE_REQUEST, DISPATCH_REQUEST, RECEIVE_RESPONSE, INGEST_DATASET, CLOSE_REQUEST; separation of duties between creator and authorizer | **Reused** through `CaseGuard`. The separation rule is extended to editors and submitters |
| LDRM `AdvisoryService` | Duplicate and overlap advice across LDRM requests | Not reused: it reads the LDRM repository. LDRA checks overlap against its own requests and the case records |
| M04 `LegalDataRequestAgent` (A07) | Drafts LDRM requests from supplied gaps; a pending A24 | A07 is **extended**: the LDRM path is kept for supplied gaps when an LDRM service is wired. A24 is **implemented** |
| M04 `EVIDENCE_GAP_RESOLUTION` workflow | gap identification → drafting, with a `LEGAL_DATA_REQUEST` approval checkpoint for a designated approver | **Reused** unchanged. The checkpoint lets drafts proceed; it does not approve any request (each request is reviewed on its own) |
| M04 `INCREMENTAL_EVIDENCE_ANALYSIS` | Re-analysis scoped to new `evidence_ids` | **Reused**: an imported response starts it |
| M02 ingestion and `AdmissionGrant` | Evidence is admitted only with a human-approved grant bound to the bytes | **Reused**: a response is ingested through M02 with a single-use grant derived from the approved request |
| M09 timeline gaps | Structured gaps with LDRA-shaped candidates (`provider_id: null`) | **Consumed** |
| Document generators | None in the repository. The legacy `forensic_case_packet` produces JSON packets; no PDF or DOCX library is installed | Small built-in PDF and DOCX writers (no new dependency) |

Verification before starting: full regression **1163 passed** (M01–M09).

## 2. Evidence gap analysis (M10.02)

A24 reads the latest stored, hash-checked outputs and the case records:

* the timeline (M09);
* entity resolution (M05);
* footprint fusion (M03);
* anomaly detection (M08), together with its review decisions.

| Gap kind | Source | Question it raises and how it can be answered |
|---|---|---|
| `TIMELINE_SOURCE_COVERAGE_GAP`, `TIMELINE_ENTITY_OBSERVATION_GAP` | M09 gaps with candidates | What happened in the unobserved period → legal request |
| `TIMELINE_MISSING_TIMESTAMP`, `TIMELINE_TIMEZONE_UNDECLARED` | M09 | Ask the source's custodian for a corrected export or the time zone → source correction, not a legal request |
| `CONFLICTING_TIMESTAMP` | M09 conflicts | Unexplained conflict: which recorded time is correct → legal request. Explained by a clock offset: one question per offset finding → source correction |
| `UNOBSERVED_COUNTERPART_ACCOUNT` | Case records | An account receives transfers but none of its own records are in the case; where the funds went is unknown → legal request |
| `CONTRADICTORY_EVIDENCE` | M03 contradicted correlations | → investigator review |
| `REVIEWER_EVIDENCE_REQUEST` | M05 reviewer `REQUEST_EVIDENCE` actions | → investigator review |
| Questions only | M05 review items and conflicts; unreviewed M08 anomalies (top 20 by severity) | → investigator review |

Each gap, question and recommendation carries:

* the source agent and finding id;
* the evidence references (record, evidence, row SHA-256);
* a plain statement of why it matters.

Gaps describe what the case lacks. They are never findings about a person.

## 3. Recommendation engine (M10.03)

| Objective | Window (minimum) | Category |
|---|---|---|
| `COMPLETE_SOURCE_COVERAGE` | The gap's days | The dataset's primary category (`call_detail_records`, `ip_session_records`, `account_statement`, `account_activity_log`) |
| `COMPLETE_ENTITY_OBSERVATION` | The entity's silent days | Primary category |
| `RESOLVE_TIMESTAMP_CONFLICT` | Both recorded times ± 60 min | Primary category |
| `TRACE_FUNDS_ONWARD` | First receipt day to last receipt + 7 days | `account_statement` |

Each recommendation has:

* the objective;
* the investigative question;
* the justification;
* the supporting evidence;
* one target identifier from the evidence;
* the window and a single category.

It never names a recipient: a person chooses the provider.

After merging recommendations for the same dataset and target whose windows overlap, each one is checked:

| Status | Reason |
|---|---|
| `UNSUPPORTED` | The target does not occur in the case records, or there is no supporting record. It cannot be drafted |
| `REDUNDANT` | An active TRINETRA request (or a closed approved one) covers the same dataset, target and overlapping period. It cannot be drafted |
| `NEEDS_SCOPE_REVIEW` | The window exceeds 31 days |
| `DRAFTABLE` | Ready to draft. A `PARTIALLY_COVERED_IN_CASE` warning means the case already holds records for that target and period from other sources; the recommendation's own supporting records are not counted, and for an account only its own records count |

## 4. Templates (M10.04)

Templates are immutable versions: an update is a new version. Template ids are global, and each template
declares its jurisdiction and the datasets it covers.

* **Roles:** only an administrator creates template versions. A designated human legal reviewer (with
  REVIEW_LEGAL) marks a specific version `LEGALLY_REVIEWED` or `RETIRED`, with a review reference. The
  author cannot review their own version.
* **Placeholders:** limited to a fixed set: `case_reference`, `request_number`, `request_version`,
  `dataset_type`, `recipient_name`, `period_start`, `period_end`.
* **No fabricated law:** TRINETRA writes no legal reference. The only legal basis a document can carry is
  the `legal_basis` text an administrator entered in a template version that was then legally reviewed.
  * The built-in `GENERIC-UNREVIEWED` template has no legal basis and can never be marked reviewed, so
    requests on it cannot be approved.
  * Free text that looks like a statute reference ("Section 91", "u/s", "Act, 1973") in a request raises
    the warning `LEGAL_REFERENCE_IN_FREE_TEXT`.
  * Generated text is tested to contain none.

## 5. Documents and exports (M10.05, M10.08)

A document is a structured, hash-identified rendering of one request version. It contains:

* case reference;
* purpose and objective;
* investigative justification and question;
* supporting evidence references;
* requested categories with descriptions;
* scope (targets, windows in UTC);
* recipient fields;
* authorization fields (authority type, reference, issuing authority, legal basis and its source);
* the issuing officer and signature, left blank to be completed outside TRINETRA;
* the review and approval record;
* the manual-issue record;
* the template sections;
* a notice that TRINETRA is not a legal authority.

A document is `APPROVED` only when that exact version was approved, because the approval is bound to the
version's content SHA-256. Every other version, including earlier versions of an approved request, is a
`DRAFT`. Each page or heading is marked "DRAFT - NOT APPROVED - NOT FOR ISSUE" or "APPROVED FOR MANUAL
ISSUE - ISSUE IS MADE OUTSIDE TRINETRA…".

Exports are JSON, PDF and DOCX:
* **Writers:** small built-in ones, with deterministic bytes, plain text, no images and no signatures.
* **Audit:** each export records LDRA_DOCUMENT_EXPORTED with the document and file SHA-256.
* **Versions:** every request version stays exportable.

## 6. Validation (M10.06)

Validation runs at three stages. `draft` is advisory; `submit` and `approve` block the transition on any
error.

| Check | Codes |
|---|---|
| Required fields | `MISSING_FIELD` (purpose ≥ 20, justification ≥ 30 characters, dataset, 1–10 targets) |
| LDRM target rules | `SCOPE_INVALID` |
| Categories | `EXCESSIVE_CATEGORIES` ("all"), `UNKNOWN_CATEGORY`, `ADDITIONAL_CATEGORIES` (warning) |
| Scope | `EXCESSIVE_WINDOW` (> 31 days); `SCOPE_EXCEEDS_SUPPORT` (wider than the evidence-supported window by more than 1 day); `UNSUPPORTED_TARGET` |
| Evidence references | `INVALID_EVIDENCE_REFERENCE` (record, evidence and row hash must match a record of the case); `NO_SUPPORTING_EVIDENCE`; `REFERENCES_DO_NOT_MENTION_TARGET` (warning) |
| Redundancy | `REDUNDANT_WITH_EXISTING_REQUEST` |
| Recipient (submit) | `MISSING_RECIPIENT` |
| Template | `TEMPLATE_NOT_FOUND`, `TEMPLATE_DATASET_MISMATCH`, `TEMPLATE_RETIRED`, `TEMPLATE_NOT_LEGALLY_REVIEWED` / `LEGAL_BASIS_MISSING` (errors at approval) |
| Authorization (approve) | `MISSING_AUTHORIZATION` (`authority_type` from LDRM `AuthorityType`, reference, issuing authority); `AUTHORIZATION_EXPIRED` |
| Free text | `LEGAL_REFERENCE_IN_FREE_TEXT` (warning) |

## 7. Responses (M10.09)

A response can be imported only for a request in ISSUED_MANUALLY or RESPONSE_RECEIVED whose approval is still
bound to its current version. The importing person must be a human with RECEIVE_RESPONSE and INGEST_DATASET.

1. **Grant.** LDRA creates a single-use `AdmissionGrant`, valid for 10 minutes. It is bound to the bytes,
   case, filename and domain, uses evidence basis `AUTHORISED`, takes its authority reference from the
   approval and the request number, and names the original approver as `approved_by`. M02 re-checks that
   the approver is still a designated approver on the case, so revoked access blocks the import.
2. **Ingestion.** The file goes through `UniversalIngestionEngine.submit`, which applies the same parsing,
   quarantine and chain of custody as any evidence. The grant is removed afterwards.
3. **Scope check.** Received records are counted as in scope, outside the targets, or outside the period.
   Out-of-scope records are preserved unchanged and flagged for a person to decide on; none are discarded.
4. **Re-analysis.** An authorized `INCREMENTAL_EVIDENCE_ANALYSIS` workflow is started with the importer's own
   credential and `evidence_ids = [new evidence]`. The ADDITIONAL_EVIDENCE_RECEIVED event is published.
5. **Status.** The request moves to RESPONSE_RECEIVED. A response that M02 did not accept is recorded as
   RESPONSE_NOT_ACCEPTED, and the request's status does not change.

## 8. Orchestration (M10.10)

* **`EVIDENCE_GAP_RESOLUTION`:**
  1. A24 runs (it is optional in the workflow).
  2. A07 drafts one request per draftable recommendation (up to 20).
  3. The workflow then waits at the M04 `LEGAL_DATA_REQUEST` checkpoint for a designated approver.
* **Events:**
  * EVIDENCE_GAP_IDENTIFIED (`gap_analysis_version`, `gaps`, `recommendations`);
  * LEGAL_REQUEST_DRAFTED;
  * LEGAL_REQUEST_STATUS_CHANGED on every lifecycle move (`request_id`, `request_number`, `from_status`,
    `to_status`, `request_version`);
  * ADDITIONAL_EVIDENCE_RECEIVED.
* **Shared context:** `evidence_gaps`, `request_recommendations` and `legal_requests`.
* **Findings:**

  | Kind | Status |
  |---|---|
  | `EVIDENCE_GAP_*` | OBSERVED (CONTRADICTED for conflicts) |
  | `UNRESOLVED_*` | UNCERTAIN |
  | `LEGAL_REQUEST_RECOMMENDATION` | INFERRED |

  All of them require review.
* **Compatibility:** when an LDRM `request_service` is wired and the workflow supplies `parameters.gaps`,
  A07 drafts in LDRM exactly as in Module 04.

## 9. Safeguards (M10.12)

| Safeguard | Implementation |
|---|---|
| Case-level authorization | Every operation goes through `CaseGuard`. Requests are found only within their own case (404 elsewhere), and non-members get 403 |
| Approval only by authorized personnel | APPROVE needs AUTHORIZE_REQUEST, a human and a designated approver. REJECT and REQUEST_REVISION need REVIEW_LEGAL or AUTHORIZE_REQUEST |
| Separation of duties | The author, editors and submitter cannot decide on the request. A violation is audited as LDRA_SEPARATION_OF_DUTIES |
| Tamper-evident history | Each `trinetra_ldra_history` entry stores SHA-256(previous hash + canonical entry), and `history` verifies the chain. Triggers make history, versions, approvals, comments, responses, templates and analyses append-only or immutable, and request identity columns immutable. The HMAC-chained audit journal records every action too |
| No unauthorized evidence collection | Responses are accepted only for issued, still-approved requests, through a single-use grant, and are scope-checked. There is no other route into the case |
| No impersonation | Documents leave the issuing officer and signature blank for completion outside TRINETRA. The approval record shows the TRINETRA reviewer's identity, labelled as an internal record. TRINETRA signs nothing |
| Never sends | The package has no network, mail or connector code, and a test parses its imports. No route sends or dispatches. `issued-manually` records an issue performed outside TRINETRA by a person with DISPATCH_REQUEST (method, time, external reference) |
| No bypass of provider controls | No provider is contacted. Recipients are entered by people; responses arrive as files a person imports |

## 10. Performance

Gap analysis and one draft on the synthetic timeline cases, after fusion, ER and timeline:

| Records | Analysis | Unchanged re-run | Create draft | PDF export |
|---|---|---|---|---|
| 289 | 0.009 s | 0.007 s | 0.005 s | 0.001 s |
| 1,031 | 0.032 s | 0.027 s | 0.015 s | 0.001 s |
| 2,908 | 0.115 s | 0.076 s | 0.044 s | 0.001 s |

## 11. Legal and technical limitations

* **No legal advice or verification.** TRINETRA does not know any jurisdiction's law, and it does not check
  that a court order, warrant or other authority exists or covers the request. The authority fields are the
  approver's statements. A TRINETRA approval is an internal review record, not legal authority.
* **Legal basis.** The only legal basis is what an administrator entered and a legal reviewer reviewed.
  Its accuracy is their responsibility.
* **Recipients.** These are free text entered by people. They are not checked against the LDRM provider
  registry, which lives in a separate store.
* **Response authenticity.** LDRA records the file hash, importer and stated provider reference, but it
  cannot prove a file came from the provider. Verify through the provider's official channel.
* **Scope check.** It matches identifier values and time windows only. Content outside the requested
  categories is not detected.
* **Gap kinds.** Only the kinds listed in §2 are found. Coverage heuristics come from M09 and are validated
  on synthetic data only.
* **Redundancy.** It is checked against TRINETRA requests and case records only, not against LDRM requests
  or requests made outside TRINETRA.
* **Templates.** These are plain text with a fixed placeholder set. There is no multi-language rendering.
  The PDF writer covers Latin-1 only; other characters print as `?`. The JSON export keeps them intact.
