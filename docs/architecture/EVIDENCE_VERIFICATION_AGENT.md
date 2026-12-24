# Evidence Verification Agent (program Module 11)

Agent `A08-EVIDENCE-VERIFICATION`, version `trinetra.verify.v2` (v1 was the Module 04 integrity-only check).
It has two capabilities:

| Capability | What it does |
|---|---|
| `EVIDENCE_INTEGRITY_VERIFICATION` | Streams each original through SHA-256 and compares it with the hash and size recorded at acquisition. Recomputes every record's row hash and checks the ingestion records digest. Evidence that fails is **quarantined** and the step fails, so dependent steps do not run |
| `FINDINGS_VERIFICATION` | Checks that every finding produced earlier in the workflow cites evidence and records that exist in the case, match their recorded hashes and pass integrity verification. Flags unsupported findings, invalid references and contradicted findings |

Code: `dfap/trinetra/custody/{hashing,log,service,manifest,retention,api}.py`. Migration: `012_custody.sql`.
The chain of custody is described in [CHAIN_OF_CUSTODY.md](CHAIN_OF_CUSTODY.md), and the routes in
[../api/EVIDENCE_VERIFICATION_API.md](../api/EVIDENCE_VERIFICATION_API.md).

> **What verification means.** A matching hash shows that stored bytes and records are unchanged since they
> were hashed at acquisition. It does **not** show that the evidence is authentic, complete or true, and it
> does not by itself make evidence legally admissible. Findings verification checks references and
> integrity; it reports `factual_accuracy: NOT_VERIFIED` for every finding.

## 1. Audit (M11.01)

| Existing component | Finding | Decision |
|---|---|---|
| M02 `trinetra_evidence` | Original bytes, SHA-256 and size are recorded at upload. Triggers block UPDATE of `raw`, hash, case and size, and block DELETE | **Kept**: this is the protected original store |
| M02 `trinetra_records`, `trinetra_quarantine`, `trinetra_processing_history` | Row hashes and processing history are recorded, but these tables had **no** protective triggers and could be changed or deleted | **Hardened** in migration 012: records and quarantine rows are immutable, and processing history is append-only. Nothing in the code updated or deleted them |
| M02 `_evidence_row` | Hashes the whole original in memory on every read | Kept for reads. Verification now streams the blob with `sqlite3.blobopen` (1 MiB chunks) |
| M04 `EvidenceVerificationAgent` | Integrity checks inline; `FINDINGS_VERIFICATION` declared pending | The checks moved to `custody.hashing.verify_evidence`, and the agent calls them. Findings verification is implemented |
| LDRM `JournalAuditAdapter` | An HMAC-SHA256 hash chain over every audit event, with a head pointer and `verify_integrity`; triggers make the `audit` table append-only | **Reused** for every action. Its key (`TRINETRA_AUDIT_KEY`) is the root for a derived custody key |
| LDRM `ImmutableEvidenceStorage` | A file-based original/derived store for LDRM responses | Not reused: TRINETRA originals are already in the protected table. Derived artifacts live in their own tables (§3) |
| `dfap/wp4/provenance.py` `W3CProvenanceBuilder` | PROV-O URI helpers and vocabulary | **Reused** for the lineage PROV document |
| `dfap/provenance.py` (WP1.1) | Canonical row hash and frozen-manifest guard for legacy pipelines | Not used by TRINETRA records. The same idea (canonical row hash) is already applied by M02 |
| `dfap/ldrm/custody.py` | Empty file | No existing custody engine to reuse |
| LDRM secret providers | Development, environment, keyring and vault stubs | Not needed: the only key is the configured audit key. No new secret is introduced |

Verification before starting: full regression **1175 passed** (M01–M10).

## 2. Hashing (M11.02)

* **Streaming:** `sha256_stream` and `sha256_file` hash in 1 MiB chunks, so file size does not bound memory.
  `sha256_stored_original` streams the stored blob. Measured at 1,576 MiB/s on a 64 MiB file.
* **Before and after processing:** `acquire_file` hashes a file before reading it and hashes the bytes it
  read. If the two differ, it refuses the file (`ACQUISITION_REJECTED`). It then ingests the file and
  re-hashes the stored original (`stored_matches_source`). Verification can be re-run at any time, and A08
  runs it at the start of every investigation workflow.
* **Detected mismatches:**
  * `ORIGINAL_HASH_MISMATCH`;
  * `RECORD_HASH_MISMATCH` (lists the record ids);
  * `RECORDS_DIGEST_MISMATCH`;
  * `NO_INGESTION_REPORT`.

## 3. Original evidence protection (M11.03)

* **Separation:** originals live only in `trinetra_evidence.raw`. Derived artifacts live in their own
  tables: normalized records, and the fusion, ER, graph, behaviour, anomaly, timeline and gap-analysis runs.
  No derived artifact is written back to the original.
* **Integrity failure:** the evidence is marked `INTEGRITY_QUARANTINED`. Every analysis reads only
  `PROCESSED` evidence (`engine.case_records`), so the evidence drops out of all further processing. Its
  original stays readable for forensic examination, and reading it raises `EvidenceIntegrityError` while it
  fails to match.
* **Access:** every original read requires case membership and VERIFY_EVIDENCE. It is recorded in the
  processing history and audit journal, and from there in the custody log. A `DISPOSED` original can no
  longer be read.

## 4. Findings verification (M11.07)

Each finding is classified:

| Result | Meaning |
|---|---|
| `REFERENCES_VERIFIED` | Every cited evidence item and record exists in this case, matches its recorded hashes, and the evidence passes a fresh integrity verification |
| `INVALID_REFERENCES` | A cited evidence item is not in the case (`EVIDENCE_NOT_IN_CASE`), a record does not exist (`RECORD_NOT_FOUND`), or a row hash differs (`ROW_HASH_MISMATCH`) |
| `INTEGRITY_FAILED` | The cited evidence fails integrity, or is quarantined or disposed |
| `UNSUPPORTED` | An OBSERVED, VERIFIED, INFERRED or CONTRADICTED finding that cites no evidence. M04 output validation already downgrades such findings to ABSTAINED, so this occurs only for findings that bypassed it |
| `NO_EVIDENCE_CITED` | An UNCERTAIN or ABSTAINED finding without references (not a claim) |

Findings with status CONTRADICTED are listed separately as `contradictions`, together with their evidence.

Each report is immutable and versioned (`trinetra_findings_reports`), records a custody VERIFICATION entry,
and publishes FINDINGS_VERIFIED. The case-wide report uses the latest result of each capability; the
workflow report uses all earlier steps of the workflow.

## 5. Lineage (M11.06)

`lineage_evidence` returns, for one evidence item:

* **Evidence:** its hashes and metadata, the ingestion jobs and the record count.
* **Derived runs** created after it was normalized. For each run:
  * the agent and algorithm version;
  * parameters, input digest and output hash;
  * whether the stored output is still intact (recomputed);
  * upstream versions (ER, fusion, graph, behaviour, parent).
* **Findings** that cite it, with agent, version, workflow and task.
* **Custody:** export events and custody counts.
* **PROV-O:** a W3C PROV document (`used`, `wasGeneratedBy`, `wasAssociatedWith`, `wasDerivedFrom`).

`lineage_finding` goes the other way: from a finding to the agent, task and workflow that produced it, and to
each reference checked against the store.

**Reproducibility** (`reproduce`) depends on the run kind:

| Run kind | Check | Possible statuses |
|---|---|---|
| `TIMELINE_RUN` | **Re-executed.** The run's inputs are rebuilt exactly as they stood when it was created: records of evidence normalized before it, quarantine rows created before it, its pinned ER run, its recorded parameters and its parent version. This works because records, quarantine and runs are append-only. The rebuilt input digest is compared with the recorded one, the deterministic reconstruction is re-run, and the output SHA-256 is compared | `REPRODUCED`, `OUTPUT_DIFFERS`, `INPUTS_NOT_RECONSTRUCTED` |
| All other runs | Stored output hash, algorithm version, parameters and input digest are checked | `INTEGRITY_ONLY` |

The timeline service was refactored for this into `_digest` and `_build`, with no behaviour change: the M09
suite passes unchanged.

## 6. Manifests and bundles (M11.08)

* **Manifest.** Lists every evidence item (id, source name, SHA-256, size, format, domain, status, basis,
  grant, receiver, time, record count, records digest, latest integrity result), the derived runs and the
  custody head.
  * It is identified by the SHA-256 of its canonical JSON.
  * It is tagged with HMAC-SHA256 under a key derived from the audit key; only the `key_id` is shown.
  * Verification recomputes the digest, checks the MAC and compares every listed hash with the store.
* **Bundle.** A zip containing `manifest.json`, `custody.json` (events plus chain verification), one
  `lineage/<evidence>.json` per item, and optionally the originals. An `index.json` lists each file's
  SHA-256, and `index.mac.json` carries a MAC over the index.
  * **Permissions:** any human case member can export metadata. Exporting **originals** needs a designated
    approver, and each original exported is a TRANSFER in its custody chain.
  * **Verification:** rejects unsafe paths, oversized archives and unlisted files. It re-hashes every file,
    checks both MACs, compares originals with their manifest hashes, and compares the manifest with the
    store.

## 7. Retention and legal hold (M11.09)

| Action | Who | Rules |
|---|---|---|
| Set a retention policy (default period plus per-domain periods; versioned) | Administrator | Default 3,650 days until set |
| Place or release a legal hold (whole case or listed evidence) | Designated human approver | Needs a reason and an authority reference. Release needs a reason |
| Request disposition (destroy after retention, return to owner, transfer to archive) | Human custodian with INGEST_DATASET | Refused while any hold applies. Before the period ends it must be marked `early` with a reason. One pending request per item |
| Approve or refuse disposition | Designated human approver, not the requester | Holds are checked again at approval time |

Approved disposition sets the evidence to `DISPOSED`. It leaves every analysis input and its original can no
longer be read through TRINETRA. TRINETRA never deletes the evidence row: the triggers forbid it, and the
hash, metadata and custody history remain as the record of what was held. Physical destruction, return or
archival of the stored bytes is done outside TRINETRA under the recorded authorization (see Limitations).

## 8. Agent integration (M11.10)

* **STANDARD_INVESTIGATION:** `integrity_validation` runs first; a failure fails the step and blocks
  fusion. `findings_verification` now runs and completes, leaving `forensic_reporting` as the only pending
  step.
* **FINANCIAL_EVIDENCE_ANALYSIS:** its last step (findings verification) now exists, so the workflow
  completes.
* **Events:** EVIDENCE_VERIFIED; EVIDENCE_INTEGRITY_FAILED (`evidence_ids`, `failures`); FINDINGS_VERIFIED
  (`report_version`, `findings`, `unsupported`, `invalid_references`, `contradicted`); LEGAL_HOLD_CHANGED
  (`hold_id`, `action`, `scope`).
* **Shared context:** `verification` holds the latest findings-verification summary.
* **Capability routing:** the orchestrator now passes the step's `capability` in `AgentInput`, so one agent
  can serve several capabilities.

## 9. Security (M11.12)

| Requirement | Implementation |
|---|---|
| Least privilege | Reads and verification need case membership and VERIFY_EVIDENCE. Checkpoints and bundles need a human. Bundles with originals, legal holds and disposition decisions need a designated approver. Policies need an administrator. Legal officers cannot read evidence lineage (no VERIFY_EVIDENCE) |
| Key protection | The checkpoint and manifest key is derived from `TRINETRA_AUDIT_KEY` (HMAC with a fixed label). It is never stored, logged or returned; only a 16-hex-character `key_id` is exposed |
| Masking | Custody details carry no evidence content: `raw`, `raw_fields`, `content` and credential-like keys are dropped, and identifiers in free text are masked with the logger's `mask_identifiers` (tested: no phone number appears). Logs use the existing redaction |
| No unauthorized modification | Triggers on originals, records, quarantine, processing history, custody events and checkpoints, integrity checks, findings reports, policies, holds and dispositions. Modification by someone who bypasses the triggers is detected by hashes, chains and MACs (§10) |
| Case isolation | Every query is case-scoped. Evidence of one case is not found from another. Custody chains are per case |

## 10. Performance

On 2,908 records from 5 sources:

| Operation | Time |
|---|---|
| Verify all evidence | 0.044 s |
| Verify the custody chain | 0.001 s |
| Build the manifest | 0.006 s |
| Export a bundle | 0.005 s |
| Verify a bundle | 0.042 s |

Streaming hash throughput: 1,576 MiB/s.

## 11. Limitations

* **Hashing is not proof of truth.** A matching hash shows the bytes are unchanged since acquisition. It
  says nothing about authenticity or truth, and it does not by itself establish legal admissibility.
  Integrity also starts at acquisition: TRINETRA cannot detect changes made before the evidence reached it.
* **Keyed MAC, not a digital signature.** A key holder can verify checkpoints and manifests, but so could
  anyone who obtains the audit key, and a key holder could also forge them. There is no public-key
  signature and no external timestamping. Independent assurance requires exporting checkpoints and
  manifests to a separate, write-once location.
* **Database-level attacker.** Someone with write access to the database file can drop triggers. The hash
  chains and MACs reveal the changes (tested), but entries after the latest checkpoint are protected only
  by the unkeyed chain: that tail can be truncated or rebuilt without detection. Checkpoint regularly.
* **Custody import timing.** Imported custody events are appended when the custody log next runs (before
  every custody read, verification or export), not at the moment of the source event; `occurred_at` keeps
  the source time.
* **Reproducibility scope.** Re-execution is implemented for timeline runs only. Other runs are checked for
  integrity and recorded provenance.
* **Disposition.** It does not erase the stored bytes; the immutable original store is retained by design.
* **Findings verification scope.** It checks references and integrity, not content. It cannot tell whether
  a correctly cited record supports what the finding says.
