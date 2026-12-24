# Module 11 test report: Evidence Verification and Chain of Custody

Date: 2026-12-23. Python 3.13.18. All data synthetic (`dfap.trinetra.timeline.synthetic`). Tampering is
simulated by dropping the protective triggers first, as an attacker with direct access to the database file
could.

## Results

| Suite | Result |
|---|---|
| `tests/test_trinetra_custody.py` (new) | 11 passed on each of 3 consecutive runs (about 9 s each) |
| M04 orchestration suite (5 assertions updated; see below) | 29 passed |
| M06 knowledge graph and M07 behaviour suites (one assertion each: `findings_verification` now COMPLETED, `forensic_reporting` still BLOCKED) | passed |
| M09 timeline suite (unchanged after the `_digest` / `_build` refactor), M08, M10 | passed |
| **Full regression** `pytest tests` | **1186 passed**, 0 failed (634.5 s); baseline before M11 was 1175 |
| Frontend `node --test` | 3 passed |
| pyflakes on `dfap/trinetra/custody/`, the new test file and the modified files | clean |

The M04 assertions changed as follows:
* A08 is now `trinetra.verify.v2` and serves FINDINGS_VERIFICATION.
* FORENSIC_REPORTING is the only unavailable capability, so FINANCIAL_EVIDENCE_ANALYSIS completes.
* Test 23b used `UPDATE trinetra_records` to simulate tampering. It now first asserts that the new trigger
  refuses that UPDATE, then drops the trigger and asserts that the tampering is detected **and** the evidence
  quarantined.

## Fault injection

Each safeguard was disabled in turn, the suite was run, and the change was then reverted:

| Safeguard disabled | Test that failed |
|---|---|
| Quarantine on integrity failure | `test_modified_and_corrupted_evidence_is_detected_and_quarantined` |
| Checkpoint truncation check | `test_tamper_evident_custody_and_audit` |
| Legal-hold check at disposition approval | `test_retention_legal_hold_and_disposition` |
| Row-hash check in findings verification | `test_findings_verification_flags_invalid_unsupported_and_contradicted` |

## Coverage of the M11 requirements (M11.13)

| Requirement | Test |
|---|---|
| File hash verification: streamed hashing of a file over 3 MiB in 4 KiB chunks, the stored blob, acquisition with before and after hashes, a file that changes during acquisition | `test_streaming_hashes_and_file_acquisition` |
| Modified and corrupted evidence: triggers refuse changes; a corrupted original (ORIGINAL_HASH_MISMATCH) and an edited record (RECORD_HASH_MISMATCH with record id) are detected, quarantined and excluded from analysis; reads refuse; integrity status; event | `test_modified_and_corrupted_evidence_is_detected_and_quarantined` |
| Chain of custody: upload, access (original read and agent), processing, transformation, transfer, export, verification, legal hold, retention and disposition events with actor, case, evidence, time and action; idempotent import; masking | `test_custody_chain_records_the_evidence_lifecycle` |
| Audit tampering: a rewritten entry (CHAIN_BROKEN at the exact position), truncation behind a checkpoint (CHECKPOINT_MISMATCH), a forged checkpoint (CHECKPOINT_SIGNATURE_INVALID), audit journal modification (`audit_journal_valid: false`), triggers on custody and audit tables | `test_tamper_evident_custody_and_audit` |
| Evidence lineage: derived runs with algorithm versions, parameters, input and output hashes and upstream versions; citing findings; PROV-O; finding lineage; timeline re-execution (REPRODUCED, still after later evidence arrives); tampered stored output detected | `test_evidence_lineage_and_reproducibility` |
| Findings verification: a valid reference, a nonexistent record, a wrong row hash, a contradicted finding, an evidence-free finding (ABSTAINED by M04, NO_EVIDENCE_CITED), an UNSUPPORTED claim; factual accuracy never claimed | `test_findings_verification_flags_invalid_unsupported_and_contradicted` |
| Manifests and bundles: digest and MAC, forged manifest, originals require a designated approver, metadata-only and full bundles, tampered original, tampered index, path traversal, non-zip | `test_manifest_and_bundle_verification` |
| Legal-hold controls: admin-only policy, approver-only holds, a hold blocks request and approval (including a hold placed after the request), early disposition, separation of duties, refusal, disposed evidence unreadable and excluded, no deletion | `test_retention_legal_hold_and_disposition` |
| Authorization and case isolation | `test_authorization_and_case_isolation` |
| Orchestration and end-to-end traceability | `test_orchestration_integration_and_end_to_end_traceability` |
| API | `test_api_routes` |

## Completion validation (M11.15): traceability from original to export

Run on the synthetic timeline case (5 sources, 289 records), using `STANDARD_INVESTIGATION`:

| Stage | Result |
|---|---|
| Original evidence | 5 originals with SHA-256 recorded at upload. Streamed re-verification: 5/5 VERIFIED. `tl_operator_a.csv`: 225 records, row hashes and records digest verified |
| Processing | Custody chain of 52 entries after the workflow (UPLOAD 5, PROCESSING 5, ACCESS 30, TRANSFORMATION 6, VERIFICATION 6), valid. The audit journal is valid |
| Derived runs | Fusion, ER, graph, behaviour, anomaly and timeline v1, each with algorithm version, input digest and output hash, and all intact. Timeline v1 re-executed from its reconstructed inputs: REPRODUCED (identical output SHA-256) |
| Agent findings | 137 findings checked by A08: all REFERENCES_VERIFIED, 0 invalid, 0 integrity failures. 10 contradicted findings flagged (timeline conflicts). `factual_accuracy: NOT_VERIFIED` throughout. 124 findings cite `tl_operator_a.csv`; each traces back to its agent, task and workflow |
| Evidence export | Manifest (5 items, HMAC-tagged) verified. Bundle with originals (12 files) exported by the supervisor: every file hash, both MACs, the 5 originals against their manifest hashes, and the store all verified. Export, transfer, hold, disposition-request and approval entries were added; the chain then has 67 entries, valid, with its checkpoint verified |
| Retention | A case-wide legal hold blocked a disposition request. After release, an early return-to-owner disposition was requested by the investigator and approved by the supervisor; the evidence became DISPOSED and its original unreadable |

## Performance

| Operation | Result |
|---|---|
| Streaming SHA-256 of a 64 MiB file | 0.041 s (1,576 MiB/s) |
| On 2,908 records: verify all evidence | 0.044 s |
| Verify the custody chain | 0.001 s |
| Manifest | 0.006 s |
| Export a bundle | 0.005 s |
| Verify a bundle | 0.042 s |

## Defects found and fixed during M11

| Defect | Fix |
|---|---|
| M02 records, quarantine rows and processing history could be updated or deleted (no triggers) | Triggers added (migration 012). M04 test 23b updated to prove both the trigger and the detection |
| Integrity failures failed the workflow step, but the evidence stayed PROCESSED, so a later workflow could still analyse it | Failed evidence is quarantined (INTEGRITY_QUARANTINED) and leaves every analysis input |
| Graph versions keep their content in node and edge tables, not in the run row | Lineage recomputes the graph content hash exactly as the graph service does |

## Limitations

* **Hashing is not proof of truth.** It shows bytes are unchanged since acquisition. It establishes neither
  truth nor authenticity, and not legal admissibility.
* **Keyed MAC, not a digital signature.** Checkpoints and manifests use an HMAC, so a key holder could
  forge them. There is no public-key signature or trusted timestamp.
* **Rebuildable tail.** A database-level attacker can rebuild the chain after the last checkpoint without
  detection.
* **Import timing.** Custody imports run before every custody read, verification or export, not at the
  moment of the source event.
* **Reproducibility.** Re-execution is implemented for timeline runs only.
* **Disposition.** It does not erase the stored bytes.
* **Findings verification.** It checks references and integrity, not whether a cited record supports the
  statement.
