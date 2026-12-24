# Module 12 test report: Forensic Reporting Agent

All data is synthetic: `dfap.trinetra.timeline.synthetic` (5 sources, 289 records, reserved 555 numbers,
RFC 5737 addresses, fabricated names) and the M04 orchestration fixtures. Tampering is simulated by dropping
the protective database triggers first.

## Results

| Suite | Result |
|---|---|
| `tests/test_trinetra_reporting.py` (new) | 14 passed (11 test functions; the model-summary test runs 4 provider behaviours) |
| M04 orchestration suite (assertions updated; see below) | 29 passed |
| M05, M06, M07, M08, M09, M11 suites (wait for the report checkpoint; see below) | passed |
| M10 LDRA suite (document writers moved to `docformat.py`) | 12 passed, unchanged |
| **Full regression** `pytest tests` | **1199 passed**, 1 failed (690 s); baseline before M12 was 1186. The failure (`test_trinetra_foundation.py::test_bootstrap_requires_real_adapters_and_audit_key`) was caused by an edit for the next module made to `bootstrap.py` while the run was in progress (the process mixed old and new code); the file passes 18/18 on the current code |
| pyflakes on `dfap/trinetra/reporting/`, `docformat.py`, the new test file and the modified files | clean (the only findings are two unused imports that predate M10) |

## Changes to existing tests

STANDARD_INVESTIGATION used to end BLOCKED because `forensic_reporting` had no agent. It now runs A23 and the
workflow waits at the step's `FINAL_REPORT` checkpoint (`WAITING_FOR_APPROVAL`) until a designated approver
approves the report. No test was deleted or skipped; the following were updated to that behaviour:

* The wait helpers of the M04 and M11 suites accept `WAITING_FOR_APPROVAL` as a settled state for
  STANDARD_INVESTIGATION runs (`SETTLED`); the M05-M09 integration tests use it.
* M04 `test_01`/`test_02`: A23 is operational and selected for `FORENSIC_REPORTING`; no agent is pending.
* M04 `test_13`: the context lists the FORENSIC_REPORTING output; the workflow is waiting, so the context
  still records it as PENDING (the context records a workflow's status when it finishes, as before).
* M04 `test_14`: the event stream ends with `HUMAN_APPROVAL_REQUIRED` and contains `REPORT_GENERATED`.
* M04 `test_21` keeps its purpose (an unavailable capability never claims success) by having an
  administrator disable A23 first; the workflow is then BLOCKED exactly as before.
* M04 `test_23b` and M11 `test_orchestration...` read step states from `list_tasks` (a workflow's summary
  exists once it finishes).
* M04 `test_24`: the waiting workflow can be cancelled once (200), a second cancel is refused (409).
* M06 and M07: `forensic_reporting` is WAITING_FOR_APPROVAL, not BLOCKED.

## Fault injection

Each safeguard was disabled in turn; the test named failed, and passed again once the code was restored.

| Safeguard disabled | Test that failed |
|---|---|
| Unsupported claims are excluded from findings sections | `test_citation_accuracy_and_unsupported_claim_detection` |
| Identifiers in a statement must occur in its cited records | `test_citation_accuracy_and_unsupported_claim_detection` |
| Separation of duties for approval | `test_separation_of_duties_rejection_and_finalization_blocked_by_tampering` |
| Re-verification of cited evidence at finalization | `test_separation_of_duties_rejection_and_finalization_blocked_by_tampering` |
| Row hashes replaced by citation tokens when redacted | `test_redaction_effectiveness_and_role_policies` |
| FULL redaction of name parts in free text | `test_redaction_effectiveness_and_role_policies` (after a test gap was found and closed: no statement mentioned a surname on its own, so an investigator observation now does) |
| Sentence validation of model summaries | `test_model_summary_is_validated_or_falls_back[hallucinating]` |
| Duplicate merging | `test_findings_aggregation_duplicates_conflicts_and_separation` |
| Submission requires an investigator review | `test_review_approval_and_finalization_workflow` |

## Coverage of the M12 requirements (M12.12)

| Requirement | Test |
|---|---|
| Findings aggregation: duplicate from a second agent merged (with both statements), contradicted finding, cross-agent conflict on a shared record, verification annotations folded, facts and hypotheses separated in sections and summary | `test_findings_aggregation_duplicates_conflicts_and_separation` |
| Citation accuracy: every citation's evidence, record, row number, source pointer and row hash equal the store; citation re-verification by id | `test_citation_accuracy_and_unsupported_claim_detection` |
| Unsupported claims: a phone number absent from the cited record, a nonexistent record, a wrong row hash, an evidence-free claim (ABSTAINED, not a fact); all excluded and listed with reasons | `test_citation_accuracy_and_unsupported_claim_detection` |
| End-to-end report from STANDARD_INVESTIGATION: 15 sections, 3 figures, 8 agent inputs, every claim independently re-verified against its records and identifiers | `test_standard_workflow_report_every_fact_verified_against_source` |
| Review workflow: checkpoint refuses an unreviewed draft, investigator review with validated observations and a disputed finding, stale version, investigators cannot approve, revision request, approval bound to the content hash through the checkpoint (workflow completes), finalization, hash-chained history, immutability in the database, custody entries and events | `test_review_approval_and_finalization_workflow` |
| Separation of duties (a supervisor who submitted cannot approve), checkpoint rejection, standalone approval and revocation, tampering after approval blocks finalization and quarantines the evidence, later reports exclude the affected statements | `test_separation_of_duties_rejection_and_finalization_blocked_by_tampering` |
| Documents: PDF structure (xref offsets, page tree, vector figures, markings, no metadata stream), DOCX package and tables, JSON document hash, manifest with MAC, valid SVG with dotted candidate edges, deterministic bytes, export records and custody, executive template, invalid format | `test_document_generation_pdf_docx_json` |
| Redaction: FULL leaves no name, name part, phone (also as digits), account, IP, IMEI, row hash or content-derived id in JSON, PDF or DOCX; PARTIAL leaves names only; citation tokens resolve for authorized users; no pseudonym map; role floors (legal, admin); secrets dropped | `test_redaction_effectiveness_and_role_policies` |
| Model summaries: validated sentences kept; hallucinated id, invented number, invented identifier, accusatory wording and an unhedged hypothesis rejected with reasons; unavailable model and unapproved external provider fall back (nothing sent, audited) | `test_model_summary_is_validated_or_falls_back[*]` |
| Templates: admin-only, required sections, option validation, versions with hashes recorded in the report, FULL minimum redaction, section subset rendered, retirement, immutability | `test_template_management_and_version_history` |
| Orchestration: A23 operational with its dependency, no pending agents, workflow parameters validated, executive template by parameter, case isolation | `test_agent_registration_parameters_and_case_isolation` |
| API: every route, role-based reads, cross-case 404, stale-version 409, self-approval 403, headers, citation tokens, templates | `test_api_routes` |

## Completion validation (M12.14)

A complete report on the synthetic case (5 sources, 289 records) produced by STANDARD_INVESTIGATION:

| Stage | Result |
|---|---|
| Workflow | All 9 analysis steps COMPLETED in 0.43 s; `forensic_reporting` waiting at FINAL_REPORT |
| Aggregation | 137 findings reported, 137 kept (no duplicates in this run), 10 verification annotations folded, 24 conflicts (10 contradicted findings, 14 cross-agent identity conflicts) |
| Report v1 | 231 statements: 106 FACT, 26 HYPOTHESIS, 24 CONFLICT, plus context, method, limitation and 10 summary statements; 0 excluded |
| Citations | 294 citations, 294 verified; 106 of 106 facts with verified citations; identifier check CONSISTENT for 122 claims, 33 claims mention no identifier, 1 cites evidence only |
| Independent check | 156 of 156 claims re-verified outside the agent: each cited record re-read (1,879 record citations), row hash and evidence matched, identifiers present |
| Figures | Knowledge graph (29 entities, 101 relationships: 99 observed, 2 candidate drawn dotted), timeline (21 days), activity (6 subjects; no anomalies detected) |
| Review | Investigator review (v2), submission, approval by the legal officer through the checkpoint (the workflow then COMPLETED), finalization by the supervisor with re-verification (0.013 s); history of 5 entries, valid |
| Exports | NONE: JSON 641 KB, PDF 20 pages, DOCX 37 KB. FULL: no sensitive value, row hash or content-derived id in any format. PARTIAL: names only, by design. Each export took 0.02-0.13 s |
| Custody | REPORT_GENERATED, REPORT_FINALIZED and 9 REPORT_EXPORTED entries; chain valid |
| Standalone regeneration | 0.059 s |

## Limitations found by testing

* With no investigator input, every statement of the synthetic report traces to an agent output; the report
  adds no fact of its own. Correctness of agent findings is not re-established (`factual_accuracy:
  NOT_VERIFIED`).
* The synthetic case has no anomaly (the M08 detectors find none on this data), so the end-to-end report
  shows "no anomalies detected"; the anomaly bars are tested with constructed figure data.
* The external-provider path is tested with a fake provider; no real model was called.
