# Module 10 test report: Legal Data Request Agent

Date: 2026-12-23. Python 3.13.18. All data synthetic (`dfap.trinetra.timeline.synthetic`,
`dfap.trinetra.ldra.synthetic`). The test template's legal basis is marked "SYNTHETIC TEST TEXT - NOT A LEGAL
BASIS" and cites no real law.

## Results

| Suite | Result |
|---|---|
| `tests/test_trinetra_ldra.py` (new) | 12 passed on each of 3 consecutive runs (about 3.2 s each) |
| M04 orchestration suite (2 assertions updated: A24 is operational and A07 is healthy without LDRM; with A24 present, EVIDENCE_GAP_RESOLUTION completes instead of COMPLETED_WITH_LIMITATIONS; the LDRM drafting path in test 23c is unchanged and still passes) | 29 passed |
| M09 timeline, M06 knowledge graph, M07 behaviour suites | passed |
| **Full regression** `pytest tests` | **1175 passed**, 0 failed (595.9 s); baseline before M10 was 1163 |
| Frontend `node --test` | 3 passed |
| pyflakes on `dfap/trinetra/ldra/`, the new test file and the modified orchestration files | clean (`dfap/trinetra/api.py` has an unused `JSONResponse` import from before M10) |

## Fault injection

Each of these safeguards was disabled in turn, the suite was run, and the change was then reverted:

| Safeguard disabled | Tests that failed |
|---|---|
| Separation-of-duties check | `test_approval_rejection_and_revision_workflow` |
| DRAFT marking (every document APPROVED) | `test_document_generation_and_exports`, `test_approval_rejection_and_revision_workflow` |
| Removing the single-use admission grant | `test_complete_workflow_with_authorized_response` |

## Coverage of the M10 requirements

| Requirement (M10.13) | Test |
|---|---|
| Evidence gap identification: coverage, conflicts, untimed rows, undeclared zones, counterpart accounts; questions with resolution paths; traceable references; minimum scope; no legal text; determinism | `test_gap_analysis_identifies_missing_and_conflicting_evidence` |
| Redundant, unsupported, excessive and merged recommendations | `test_recommendations_flag_redundant_unsupported_and_excessive`, `test_unsupported_recommendations_cannot_be_drafted` |
| Template validation: admin only, placeholders, versions, legal review, author ≠ reviewer, built-in never reviewed, retire, immutability | `test_template_management_versions_and_legal_review` |
| Document generation (all M10.05 fields), JSON/PDF/DOCX, DRAFT marking, deterministic bytes | `test_document_generation_and_exports` |
| Validation: recipient, categories, window, scope beyond support, tampered evidence reference, unsupported target, legal reference warning, stale version, approval needs reviewed template and authorization | `test_request_validation` |
| Approval and rejection workflows: revision request, re-submission, approval bound to version, earlier versions stay drafts, rejection, closure, separation of duties | `test_approval_rejection_and_revision_workflow` |
| Authorization and audit: authentication, case isolation, role checks, hash-chain verification and forged-entry detection, immutability triggers, audit journal | `test_authorization_isolation_and_tamper_evident_history` |
| No transmission capability (static import check) | `test_no_transmission_capability_in_ldra` |
| Received evidence integration: issue recording, M02 ingestion with a single-use AUTHORISED grant, scope check, incremental workflow, events, redundancy afterwards, closure | `test_complete_workflow_with_authorized_response` |
| Orchestration: A24 → A07 → approval checkpoint; context; events; the checkpoint does not approve requests | `test_orchestration_gap_identification_and_drafting` |
| API routes, raw-body response upload, export headers | `test_api_routes` |

## Completion validation (M10.15): the full workflow on synthetic evidence

Run on `timeline.synthetic.generate()`: 289 records from 5 sources, after fusion, entity resolution and the
timeline.

| Step | Result |
|---|---|
| Evidence gap | 13 gaps: coverage 1, conflicting timestamps 8, missing timestamps 1, undeclared zone 1, unobserved counterpart accounts 2. Also 9 questions and 9 DRAFTABLE recommendations. The coverage recommendations target operator A's 3 missing days (2026-10-21 → 10-24) |
| Draft request | From the `+15556100000` coverage recommendation, on a legally reviewed synthetic template. The first validation reports only `MISSING_RECIPIENT`; after the investigator adds the recipient, version 2 is valid |
| Authorized human review | Submitted by inv-001. Self-approval is refused. Approved by legal-001 with the synthetic authorization; the approval is bound to v2's SHA-256 |
| Approved document export | JSON (7.4 kB), PDF (8.0 kB) and DOCX (3.0 kB), each marked APPROVED and audited. Issue recorded by sup-001 (REGISTERED_POST, external reference) |
| Simulated authorized response | 10 records for the target and period, including 1 deliberately outside the period |
| Evidence ingestion | Through M02 with a single-use `AUTHORISED` grant: COMPLETED. Scope: 9 in scope and 1 outside the period (flagged and preserved). The request moves to RESPONSE_RECEIVED |
| Incremental analysis | INCREMENTAL_EVIDENCE_ANALYSIS completed (7 tasks). A new gap analysis marks the same recommendation REDUNDANT (REDUNDANT_WITH_EXISTING_REQUEST, PARTIALLY_COVERED_IN_CASE). The request is closed; its history chain (6 entries before closure) verifies |

## Performance

| Records | Analysis | Unchanged re-run | Create draft | PDF export |
|---|---|---|---|---|
| 289 | 0.009 s | 0.007 s | 0.005 s | 0.001 s |
| 1,031 | 0.032 s | 0.027 s | 0.015 s | 0.001 s |
| 2,908 | 0.115 s | 0.076 s | 0.044 s | 0.001 s |

## Defects found and fixed during M10

| Defect | Fix |
|---|---|
| **M09:** ENTITY_OBSERVATION_GAP counted any source of the domain as "still recording". After a narrowly scoped response about one number, every other person looked silent, and LDRA recommended 5 more requests (scope creep) | An entity's silence counts only while the sources that record that entity continue (`timeline/gaps.py`) |
| Gaps without a single source (entity gaps) had no supporting records, so their recommendations were UNSUPPORTED | Edge records are taken from any source for those gaps |
| PARTIALLY_COVERED_IN_CASE counted the recommendation's own supporting records (inbound transfers, the conflicting calls) | The supporting records are excluded; for a bank account only its own records (as actor) count |

## Legal and technical limitations

* TRINETRA gives no legal advice. It does not verify that the stated authority exists or covers the
  request, and a TRINETRA approval is an internal review record.
* The legal basis is only administrator-entered, legally reviewed template text. Its correctness is the
  reviewer's responsibility.
* Recipients are free text and are not checked against the LDRM provider registry.
* Response authenticity is recorded (hash, importer, provider reference) but not proven.
* The scope check matches identifiers and periods only, not record categories.
* Redundancy is checked against TRINETRA requests and case records only, not against LDRM or external
  requests.
* Gap heuristics are validated on synthetic data only.
* The PDF writer covers Latin-1 text only.
