# TRINETRA user guide (release candidate 1.0.0-rc1)

TRINETRA is decision support for **authorized** investigations. It helps a team admit evidence, analyse it with
specialist agents, request missing evidence through legal channels, and write a cited report. It does not decide
guilt, intent or risk. Every analytical output says what it rests on and what else could explain it.

For page-by-page detail, see the [Command Centre user guide](frontend/USER_GUIDE.md).

## Roles

| Role | Typical person | Can | Cannot |
|---|---|---|---|
| Investigator | Case officer | Upload evidence, run workflows, review findings, draft legal requests, import responses, review and submit reports, ask the assistant | Create cases, admit their own evidence, approve requests or reports |
| Legal officer | Legal adviser | Admit evidence, review and approve legal requests and reports | Ingest evidence, draft |
| Supervisor | Unit lead | Create cases and assign teams, approve, record the manual issue of requests, finalize reports | Approve their own work |
| Auditor | Oversight | Read the audit trail, security posture and privacy inventory | See evidence content |
| Administrator | IT | Manage accounts, MFA resets and agents | Read evidence, approve, sign |

Approver roles (administrator, supervisor, legal officer, auditor) must use an authenticator app (TOTP).

## A complete investigation

The validated end-to-end run in [FINAL_TEST_REPORT.md](FINAL_TEST_REPORT.md) follows these 21 steps on a
fictional fraud case.

1. **Case.** A supervisor creates the case, names the lead investigator and assigns the team.
2. **Upload.** The investigator uploads files (CSV, JSONL, XLSX and others) with their evidence basis and
   authority reference.
3. **Admission.** A legal officer or supervisor admits each file. The decision is bound to the file's SHA-256.
   TRINETRA hashes and seals the original.
4. **Normalization.** Rows become records in a common schema, with provenance back to the original row. Unusable
   rows are quarantined, not dropped.
5–11. **Agents.** Start the *Standard investigation* workflow (AI agents page). It runs, in order: integrity
   validation, fusion, entity resolution, link analysis, behaviour, anomalies, timeline and findings
   verification. It then stops at the report checkpoint. Review ambiguous entity merges on the Entity explorer
   page.
12–13. **Evidence gaps.** On the Legal requests page, *Analyse evidence gaps*, then draft a request from a
   recommendation with a legally reviewed template. Add the recipient and validate.
14. **Review.** Submit the request. A legal officer reviews and approves it; you cannot approve your own.
15. **Export.** Export the approved document (PDF or DOCX). **TRINETRA never sends requests.** An authorized
   person issues them outside TRINETRA, and a supervisor records the manual issue.
16–17. **Response.** Import the provider's response against the issued request. Records outside the approved
   targets or period are flagged, not dropped. The incremental workflow re-runs only the affected agents.
18. **Assistant.** Ask questions on the Assistant page. Answers cite records. The verified status of a citation
   means the record exists unchanged; it does not mean the statement is true.
19–20. **Report.** On the Reports page, regenerate the draft if new evidence arrived. Record your review (it
   becomes a new version) and submit. A legal officer approves, which also releases the workflow checkpoint. A
   supervisor finalizes. Export the PDF.
21. **Verification.** Audit & security shows the custody chain, manifest and audit log. Verify them before
   disclosure.

## What the results mean

| You see | It means | It does not mean |
|---|---|---|
| Correlation "confirmed" | Records share a strong identifier under stated rules | That one person did something |
| Entity merge proposal | Matching evidence above threshold, but ambiguous | That the identities are the same: a human decides |
| Anomaly | A statistical deviation from a stated baseline | Wrongdoing, or a risk label |
| Timeline "approximate" | The event has an uncertainty interval | That the time is wrong |
| Citation verified | The cited record exists and is unchanged | That the claim is true |
| Report finalized | Reviewed and approved by designated people | Legal admissibility (a court decides) |

## Synthetic demonstration

`docker compose -f docker-compose.demo.yml up -d --build` starts a separate demo with fictional data and
accounts. Every page shows a demonstration banner. See
[deployment/INSTALLATION_GUIDE.md](deployment/INSTALLATION_GUIDE.md).
