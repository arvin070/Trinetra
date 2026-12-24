# Forensic Reporting Agent (program Module 12)

Agent `A23-FORENSIC-REPORTING`, version `trinetra.report.v1`, capability `FORENSIC_REPORTING` (depends on
`FINDINGS_VERIFICATION`). It was registered as `PENDING_IMPLEMENTATION` since Module 04 and is now operational;
no agent is pending any more.

Code: `dfap/trinetra/reporting/` (`model`, `aggregation`, `citations`, `builder`, `narrative`, `charts`,
`templates`, `redaction`, `render`, `service`, `api`). Migration: `013_reporting.sql`. Shared document helpers:
`dfap/trinetra/docformat.py`. Routes: [../api/REPORTING_API.md](../api/REPORTING_API.md).

> **What a report establishes.** A statement marked FACT is stated by the records it cites; a verified
> citation shows that the record exists in the case and is unchanged since acquisition. Neither shows that a
> record is true, complete or legally admissible, and no statement establishes anyone's guilt or intent.
> HYPOTHESIS statements come from documented algorithms and need human confirmation. Every report says so,
> and its validation block always carries `factual_accuracy: NOT_VERIFIED`.

## 1. Audit (M12.01)

| Existing component | Finding | Decision |
|---|---|---|
| M01-M11 | Full regression before M12: **1186 passed** | Baseline |
| `dfap/investigation/forensic_case_packet.py` `ForensicCasePacketEngine` | Builds packets for **legacy workspace** cases (WP4 workspace backend), with a canonical-JSON digest and a Markdown renderer | Not callable on TRINETRA evidence (different store). Its approach - canonical JSON plus a SHA-256 digest per document - is reused through `evidence.schema.canonical_json` / `sha256_text` |
| `dfap/investigation/case_export.py` `CaseDossierExporter` | Exports a legacy workspace dossier | Not reused (legacy store) |
| M10 `ldra/documents.py` | Small built-in PDF and DOCX writers (no dependency), deterministic bytes | **Reused**: the PDF string escaping and the DOCX package parts moved to `dfap/trinetra/docformat.py` (no behaviour change; LDRA tests unchanged). The report writer adds vector figures, tables and pagination by height |
| M10 `ldra/templates.py` | Versioned, immutable, admin-managed templates | **Pattern reused** for report templates (own table, own validation) |
| M11 `EvidenceVerificationService` | Reference checks (`_check_ref`), integrity status, custody chain, findings verification reports, manifests | **Reused** for every citation check, the integrity section, finalization re-verification, the export manifest and custody entries. Two internal readers were split out of existing methods (`integrity_status_internal`, `findings_report_internal`) with no behaviour change |
| M04 `ModelGateway` | Provider-independent model access: untrusted-data boundary, injection scan, schema validation, external-provider approval, deterministic fallback | **Reused** for the optional summary; nothing else uses a model |
| M04 approvals | `FINAL_REPORT` is a designated-approval kind; STANDARD_INVESTIGATION already ends with a `FINAL_REPORT` checkpoint after `forensic_reporting` | **Integrated**: that checkpoint is the report's approval (section 6) |
| M06-M09 services, M10 register | Versioned, hash-checked outputs (`output_internal`, graph `_load`, timeline events table, LDRA requests and gap analysis) | Read only; the report never recomputes an analysis |
| `dfap/trinetra/log.py` `mask_identifiers` | Log masking (keeps last two digits) | Same rule used by the PARTIAL redaction policy |

## 2. Findings aggregation (M12.02)

`aggregation.agent_outputs` reads the stored, hash-checked output of each agent: the latest per capability, or
those of one workflow. `aggregation.aggregate` then:

* **Folds verification annotations.** The Evidence Verification Agent's `FV-` and `FVC-` findings describe
  other findings, so they are attached to those findings as `verification_notes`, not reported twice.
* **Merges duplicates.** Two findings are duplicates when they have the same statement, the same status and
  the same references, or the same kind and status, cite the same records and mention the same identifiers
  (A~B and B~A). Identical wording about *different* records is not a duplicate (the timeline reports many
  "two sources record the same CDR content 5 h 30 min apart" conflicts, each about different events). The
  first report is kept; every merge is listed with both statements.
* **Finds conflicts.** Every CONTRADICTED finding, plus every pair of findings from *different* agents that
  cite a common record with opposing statuses (one CONTRADICTED, one asserting) about the same aspect: time,
  identity, relationship, behaviour, anomaly or structure. A failed integrity check conflicts with any finding
  on that evidence. A disputed timestamp does not contradict who called whom, and an agent's own findings are
  already consistent (a clock-offset finding explains its own timestamp conflicts), so those are not paired.
* **Separates facts from hypotheses.** Classification follows the finding status: OBSERVED and VERIFIED
  become FACT, INFERRED and UNCERTAIN become HYPOTHESIS ("Uncertain:" is prefixed), CONTRADICTED becomes
  CONFLICT, ABSTAINED becomes LIMITATION. A finding is only placed in a findings section once its citations
  validate (section 4); otherwise it is excluded.

## 3. Report model (M12.03)

A report has a row (`trinetra_reports`: number, type, status, current version) and immutable versions
(`trinetra_report_versions`: canonical JSON content and its SHA-256). A version contains the 15 sections, in
this order:

| Section | Content |
|---|---|
| Case information | Case id, number, title, lead investigator, report, template, generator, workflow (CONTEXT) |
| Investigation objectives | Objectives given at generation, else the workflow objective (CONTEXT) |
| Executive summary | SUMMARY sentences, each listing the statements it restates (`derived_from`) and their citations |
| Evidence inventory | One FACT per evidence item (source, domain, size, records, SHA-256, status), citing it; a table |
| Investigation methodology | One METHOD per agent output (agent, version, task, result hash, method) and per analysis run (algorithm, output-hash check) |
| Entity resolution findings | A03 findings (mostly HYPOTHESIS; duplicate-profile candidates as CONFLICT) |
| Relationship analysis | A12 fusion facts, A04 structural findings, graph summary, knowledge-graph figure |
| Behavioural observations | A09 findings (HYPOTHESIS), run summary and interpretation |
| Anomaly findings | A10 findings, detectors run, units scored, interpretation, activity / anomaly figure |
| Reconstructed timeline | A11 relations, clock offsets, conflicts, run summary, timeline figure |
| Evidence integrity results | A08 integrity findings, chain-of-custody verification, findings-verification report, what integrity means |
| LDRA status | Every request (number, dataset, objective, status, version) and the gap analysis; requests are never sent |
| Evidence gaps and limitations | Timeline and LDRA gaps, cross-agent conflicts, agent limitations, report limitations, duplicates merged, **excluded statements with their reasons** |
| Investigator observations | OBSERVATION statements entered by investigators (with optional validated references), marked "not verified by TRINETRA" |
| Supporting evidence references | The citation table |

Each statement has an id (`S-0001`), text, classification, citation ids, `supported`, flags, the identifier
check result and, for findings, the finding id, kind, status, agent, version, confidence and review flag. The
version also stores the agent outputs used (result ids and hashes), run versions, the custody head, figures,
aggregation results, the validation block, the summary mode and the investigator input.

## 4. Citation engine (M12.04)

`citations.CitationEngine` turns every evidence reference into a citation entry: evidence id, source name and
SHA-256, record id, row index in the source file, source pointer, row SHA-256, domain, time, integrity result
and status. Each reference is checked with the Module 11 rule (`_check_ref`): the evidence must be in the case
and not quarantined or disposed, the record must exist and belong to that evidence, the row hash must match,
and the evidence must pass a fresh integrity verification (cached per evidence item).

A claim (FACT, HYPOTHESIS, CONFLICT) is **supported** only when it has at least one citation, every citation
is valid and - when it cites records - every identifier it mentions (phone numbers, accounts, IPv4 and e-mail
addresses, IMEIs, and person names that occur in the case's records) occurs in at least one cited record.
Decimals, timestamps and counts are not identifiers. An unsupported claim is **excluded**: it never appears in
a findings section or the summary, and it is listed under gaps and limitations with its flags
(`NO_CITATION`, `CITATION_RECORD_NOT_FOUND`, `CITATION_ROW_HASH_MISMATCH`,
`CITATION_EVIDENCE_INTEGRITY_QUARANTINED`, `IDENTIFIER_NOT_IN_CITED_RECORDS`, ...). An investigator can also
exclude or dispute a finding (section 6). The verification endpoint re-checks any citation, or the citation
token of a redacted export, against the store.

## 5. Summaries (M12.05)

* **Deterministic (default and fallback).** Template sentences over the section statements: evidence and
  integrity counts, facts / hypotheses / conflicts per analysis (with one example fact), gaps. Each sentence
  lists the statements it restates.
* **Model-assisted (optional, `use_model`).** Only verified FACT and HYPOTHESIS statements are sent, by id,
  as untrusted data inside the M04 gateway's random boundary, with an instruction to cite statement ids, add
  nothing, hedge hypotheses and never state guilt. Each returned sentence is dropped unless it cites only
  supplied statements; every number and identifier in it occurs in the statements it cites; it has no
  conclusive or accusatory wording (guilt, proof, intent, "committed", "certainly", ...); and a sentence
  resting on a hypothesis is hedged. Rejections are recorded with their reasons. If the model is
  unavailable, returns invalid output, leaves no valid sentence, or is an external provider the operator has
  not approved for evidence (nothing is sent; the gateway audits the block), the deterministic summary is used.

## 6. Human review (M12.09)

```
DRAFT --investigator review--> DRAFT (new version) --submit--> UNDER_REVIEW
UNDER_REVIEW --request revision--> REVISION_REQUESTED --investigator review--> DRAFT ...
UNDER_REVIEW --approve--> APPROVED --finalize--> FINALIZED (immutable)
APPROVED --request revision--> REVISION_REQUESTED   (the approval no longer applies)
```

* **Investigator review** (human with VERIFY_EVIDENCE): adds observations (references validated), sets
  finding dispositions (ACCEPTED, DISPUTED - shown as CONFLICT with the reason - or EXCLUDED - moved to the
  excluded list) and creates a new version, rebuilt from the same stored outputs. **Submit** needs an
  investigator review of the current version.
* **Approve / request revision** (designated human approver with AUTHORIZE_REQUEST). Separation of duties:
  nobody who generated, revised, reviewed or submitted the report, or started its workflow, may approve or
  finalize it. The approval records the version's content SHA-256.
* **Workflow checkpoint.** A report produced by STANDARD_INVESTIGATION leaves its workflow waiting at the
  `FINAL_REPORT` checkpoint. Approving the report decides that checkpoint, and deciding the checkpoint
  through the approvals API applies the same rules to the report (it must be UNDER_REVIEW). A rejected
  checkpoint returns the report for revision and blocks the workflow step.
* **Finalize** (designated approver, separation of duties). The approval must match the current version.
  Every cited evidence item is re-verified (which quarantines failures) and every citation's row hash is
  re-checked; any problem blocks finalization. Then the report row, its versions and history are immutable
  (database triggers).
* Every step is in a hash-chained history (`trinetra_report_history`), the audit journal, a
  `REPORT_STATUS_CHANGED` event, and - for generation, finalization and export - the case's custody chain.

## 7. Figures (M12.06)

Stored as data, drawn at export (after redaction) by `charts.py` into SVG (JSON export) and PDF vector
operators. Layouts are deterministic.

| Figure | Content | How uncertainty is shown |
|---|---|---|
| Knowledge graph | Up to 60 highest-degree entities on a circle, grouped by type; relationships between them | Observed solid, inferred dashed, candidate dotted (orange), contradicted red; disputed entities outlined red; legend and caption |
| Timeline | Events per UTC day stacked by source domain | Grey cap on days with approximate times; red marker on days with conflicting timestamps |
| Activity and anomalies | Events per acting entity; anomaly severity ratios with level | Caption: an anomaly is a deviation for review, not wrongdoing; "No anomalies were detected" when none |

DOCX shows each figure as its data table and caption.

## 8. Templates (M12.07)

`templates.ReportTemplateStore`: versioned, immutable (triggers), administrators only. A template sets the
report type (EXECUTIVE or TECHNICAL), sections and order, statements per section, figures on/off, the
citation appendix and the **minimum redaction** for exports. It cannot drop case information, integrity,
gaps and limitations or references, and it only shortens printed lists (the JSON export has everything).
Retiring is a new version. Built-ins: `TECHNICAL-DETAILED` (everything) and `EXECUTIVE-SUMMARY` (12 sections,
8 statements each, citations used only, at least PARTIAL redaction). Each report stores the template id,
version and content hash. Workflows choose one with the `report_template` parameter.

## 9. Exports and redaction (M12.08, M12.10)

* **Formats.** JSON (the complete document: report, review record, approval, redaction summary, content,
  SVG figures, evidence manifest, `document_sha256`), PDF (built-in writer, Helvetica, vector figures, no
  images, no compression, no metadata stream; Info holds only a generic title and producer) and DOCX
  (one `document.xml`, tables). Every page is marked DRAFT, APPROVED or FINAL REPORT.
* **Manifest.** The Module 11 case manifest (evidence SHA-256, records digests, integrity results, derived
  runs, custody head, HMAC) is included. In redacted exports it is redacted too, so its MAC applies to the
  unredacted manifest identified by `manifest_sha256`.
* **Recording.** Each export is a row in `trinetra_report_exports` and a `REPORT_EXPORTED` custody entry.
* **Redaction is applied to the data before rendering**, so no format contains the removed value in any form
  (no overlay, hidden text, metadata or reversible encoding):

| Policy | Names | Identifiers | Row hashes | Content-derived ids (ENT, EDG, TLE, ...) | User ids |
|---|---|---|---|---|---|
| NONE (internal) | kept | kept | kept | kept | kept |
| PARTIAL (legal review) | kept | last two characters only | keyed citation tokens | report-local aliases | kept |
| FULL (disclosure) | pseudonyms `[PERSON-01]`, also name parts | pseudonyms `[PHONE-01]` | keyed citation tokens | report-local aliases | roles |

  Row hashes and content-derived ids are removed because each is a hash of identifier values and could be
  brute-forced back. Citation tokens are HMACs under a key derived from the audit key; an authorized user
  resolves them with the citation endpoint. Whole-file SHA-256 values stay. Secrets are dropped in every
  policy. No pseudonym map is exported.
* **Role-based policies.** INVESTIGATOR and SUPERVISOR: NONE, PARTIAL, FULL. LEGAL_OFFICER and ADMIN: PARTIAL,
  FULL. Any other role: FULL. A request may choose a stronger policy, never weaker than the role's floor or
  the template's minimum. Report reads through the API are redacted by the same rule.

## 10. Orchestration and events (M12.11)

`build_orchestration` creates the `ReportingService` (sharing the M06-M11 services and the model gateway),
registers the agent, wires `REPORT_STATUS_CHANGED` events and registers the checkpoint action with the
approval service. The agent's output lists the report id, version, content hash and validation counts, and
reports each excluded statement as an `UNCERTAIN`, review-required finding. The engine accepts two new
workflow parameters, `report_template` and `report_use_model`.

## 11. Limitations

* A report restates stored agent outputs; it is as good as those agents and the evidence. Citation checks
  establish existence, integrity and identifier consistency, not correctness.
* The identifier check covers phone numbers, accounts, IPv4 and e-mail addresses, IMEIs and names seen in the
  case's records. It cannot check free-text claims without identifiers (for example a duration or a count).
* Conflict detection pairs findings that cite a common record. Contradictions between findings that cite
  different records are only found when an agent reports them.
* PARTIAL redaction deliberately keeps names and the last two characters of identifiers. Redaction relies on
  the identifiers and names in the case's records plus patterns; an identifier format outside those patterns
  that never appears in a record could survive in free text.
* DOCX figures are tables, not drawings. PDF text uses the standard Latin-1 Helvetica; other characters print
  as "?".
* HMAC citation tokens are verifiable only inside TRINETRA (no public-key signature or trusted timestamp, as
  in Module 11).
* A rebuilt version (investigator review, regeneration) reads the latest stored outputs of the same workflow,
  or the latest per capability for standalone reports, so a standalone report revised after new analysis runs
  reflects those runs.
