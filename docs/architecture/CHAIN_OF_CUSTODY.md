# Chain of custody (program Module 11)

Every case has one append-only custody log (`trinetra_custody_events`), hash-chained from a zero genesis
hash:

```
entry_hash(n) = SHA-256( entry_hash(n-1) || canonical_json(entry n) )
entry = {case_id, case_seq, recorded_at, occurred_at, evidence_id, category, action, actor, detail, source_key}
```

## Categories (M11.04)

| Category | Recorded when | Source |
|---|---|---|
| ACQUISITION | A file is acquired through `acquire_file` (hash before reading, hash of the bytes read, hash of the stored copy), or rejected because it changed during acquisition | native |
| UPLOAD | Evidence is received (RECEIVED) or resubmitted (DUPLICATE_SUBMISSION) | M02 processing history |
| TRANSFER | Evidence is received from a provider under an approved legal request (LDRA grant), or an original leaves TRINETRA in a case bundle | M02 history / native |
| ACCESS | An original is read (ORIGINAL_READ), or an agent reads evidence in a workflow (AGENT_EVIDENCE_ACCESS, with agent, task and workflow) | M02 history / audit journal |
| PROCESSING | Normalization, quarantine, failed or interrupted jobs | M02 processing history |
| TRANSFORMATION | A derived run is created: fusion, ER, graph, behaviour, anomaly, timeline or gap analysis. Records the agent, algorithm version, input digest and output hash | run tables |
| EXPORT | A timeline export, legal-request document export, manifest or case bundle | audit journal / native |
| VERIFICATION | An integrity check (and quarantine), findings verification, a reproducibility check, or manifest and bundle verification | native |
| LEGAL_HOLD | A hold is placed or released | native |
| RETENTION | A disposition is requested or refused | native |
| DISPOSITION | A disposition is approved | native |

Every entry has an actor, the case, the evidence id (or none for case-level events), the source time
(`occurred_at`), the time it was recorded (`recorded_at`) and masked details. Example (synthetic):

```json
{"case_id": "CASE-2026-001", "case_seq": 1, "evidence_id": "EVD-9440D2860B0858E5A641", "category": "UPLOAD",
 "action": "RECEIVED", "actor": "inv-001", "occurred_at": "2026-12-23T13:28:03.455149+00:00",
 "detail": {"source": "M02_PROCESSING_HISTORY", "history_sequence": 1, "source_name": "tl_operator_a.csv",
            "source_sha256": "eb6608a5b3ffa53b671284c04bd9b003bfb93861b80db165ecf1ebe66a1bce11",
            "grant_id": "GRANT-tl_operator_a.csv-CASE-2026-001",
            "detail": {"approved_by": "legal-001", "detected_format": "CSV", "size_bytes": 17816,
                       "source_name": "tl_operator_a.csv", "grant_id": "GRANT-tl_operator_a.csv-CASE-2026-001"}},
 "source_key": "ph:EVD-9440D2860B0858E5A641:1",
 "prev_hash": "0000000000000000000000000000000000000000000000000000000000000000",
 "entry_hash": "735e72c0a1c02f350005cc6f694c488d62c50bb52afc77ca34c79c41c463de3f"}
```

**Import.** Events that other modules already record are imported, not duplicated in their code. Each
import has a unique `source_key` (for example `ph:<evidence>:<seq>`, `audit:<seq>:<evidence>`,
`run:<table>:<case>:<version>`), so importing is idempotent. A per-source position in
`trinetra_custody_sync` makes it incremental. The import runs inside the same transaction before every
custody read, verification, checkpoint, manifest or bundle, and before every native custody entry.

## Tamper evidence (M11.05)

Four layers protect the record:

1. **Triggers.** SQLite triggers make custody events, checkpoints and the evidence tables append-only or
   immutable. This stops ordinary application or SQL mistakes.
2. **Hash chain.** `verify` recomputes every entry hash and its link. A modified, reordered or removed entry
   is reported as `CHAIN_BROKEN` or `SEQUENCE_GAP` at the first bad position.
3. **Keyed checkpoints.** `POST /custody/checkpoints` stores an HMAC-SHA256 tag over
   `case:case_seq:head_hash:created_at`. The key is derived from the audit key and never stored.
   * A checkpoint whose head no longer appears in the chain means the chain was truncated or rewritten
     (`CHECKPOINT_MISMATCH`).
   * A forged checkpoint fails its MAC (`CHECKPOINT_SIGNATURE_INVALID`).
4. **Audit journal.** The LDRM journal (an HMAC chain with a head pointer and triggers) is verified too
   (`audit_journal_valid`).

Example checkpoint (synthetic):

```json
{"checkpoint_id": "CKP-4AFD14509CEE4582A575", "case_id": "CASE-2026-001", "case_seq": 15,
 "head_hash": "dea1c92fd96a9ff5dc061e572ced5bebea9c31b15ae31938d098ba60fc161577",
 "created_at": "2026-12-23T13:28:03.493694+00:00", "key_id": "8d398e74d2604be6", "algorithm": "HMAC-SHA256",
 "signature": "bc01a81d1b42b2e52868ea550a4b8dbd9570cae38db8944e5c7018b17238f640"}
```

### Guarantees

* Without the key, nobody can change, reorder or remove entries up to the latest checkpoint without
  detection.
* Without the key, nobody can create a checkpoint that verifies.
* Any change to an entry anywhere in the chain is detected, unless the attacker also rewrites every later
  entry. That rewrite is possible only after the last checkpoint.

### Limits

* **The tail after the last checkpoint.** An attacker with database write access can drop triggers and
  rebuild the entries after the latest checkpoint, because the chain itself is unkeyed. Checkpoint
  regularly, and after significant events.
* **The key.** Anyone holding the audit key can also produce valid checkpoints. The tags are keyed MACs, not
  public-key signatures, and there is no trusted timestamp. For independent assurance, copy checkpoints
  (and manifests) to a separate write-once store or an external timestamping service.
* **Existence and truth.** The chain proves the order and content of what TRINETRA recorded. It does not
  prove that real-world events happened as recorded, or that evidence content is true.

## Retention, holds and disposition

These are described in [EVIDENCE_VERIFICATION_AGENT.md §7](EVIDENCE_VERIFICATION_AGENT.md). Every hold,
request, approval and refusal is a custody entry and an audit event. Disposition never deletes the evidence
row, its hash or its history.
