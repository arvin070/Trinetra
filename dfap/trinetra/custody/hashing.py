"""Streaming SHA-256 and evidence integrity verification (program Module 11, M11.02).

* ``sha256_stream`` / ``sha256_file`` hash in 1 MiB chunks, so file size does not bound memory.
* ``sha256_stored_original`` streams the stored original from SQLite with ``blobopen`` (no full read).
* ``verify_evidence`` re-checks one evidence item: original bytes against the recorded SHA-256 and size,
  every record's row hash recomputed from its preserved raw fields and pointer, and the records digest
  written by the completing ingestion job. This is the check the Module 04 Evidence Verification Agent
  performed inline; it now lives here and the agent calls it.

A matching hash shows the bytes are unchanged since they were hashed at acquisition. It does not show the
evidence is authentic, complete, truthful or legally admissible.
"""
from __future__ import annotations

import hashlib
import json

from dfap.trinetra.evidence.schema import canonical_json, sha256_text

CHUNK = 1024 * 1024


def sha256_stream(stream, chunk: int = CHUNK) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    while True:
        block = stream.read(chunk)
        if not block:
            return digest.hexdigest(), size
        digest.update(block)
        size += len(block)


def sha256_file(path, chunk: int = CHUNK) -> tuple[str, int]:
    with open(path, "rb") as handle:
        return sha256_stream(handle, chunk)


def sha256_stored_original(connection, evidence_id: str, chunk: int = CHUNK, cipher=None) -> tuple[str, int]:
    row = connection.execute("SELECT rowid, case_id, source_sha256 FROM trinetra_evidence WHERE evidence_id=?",
                             (evidence_id,)).fetchone()
    if row is None:
        raise KeyError(evidence_id)
    with connection.blobopen("trinetra_evidence", "raw", row[0], readonly=True) as blob:
        head = blob.read(7)
        if head != b"TRNENC1":   # plaintext original: stream it
            blob.seek(0)
            return sha256_stream(blob, chunk)
        blob.seek(0)
        sealed = blob.read()
    # M15: sealed original - authenticated decryption (bound to case, evidence id and recorded digest), then hash
    from dfap.trinetra.errors import EvidenceIntegrityError
    from dfap.trinetra.security.crypto import evidence_aad, open_blob
    try:
        raw = open_blob(cipher, sealed, evidence_aad(row[1], evidence_id, row[2]))
    except EvidenceIntegrityError:
        return "SEALED_ORIGINAL_FAILED_AUTHENTICATION", -1
    return hashlib.sha256(raw).hexdigest(), len(raw)


def verify_evidence(repository, case_id: str, evidence_id: str) -> dict:
    db = repository.connection
    with repository.lock:
        row = db.execute("SELECT evidence_id, case_id, source_name, source_sha256, size_bytes, status FROM "
                         "trinetra_evidence WHERE evidence_id=? AND case_id=?", (evidence_id, case_id)).fetchone()
        if row is None:
            raise KeyError(evidence_id)
        from dfap.trinetra.security.crypto import cipher_for
        actual, size = sha256_stored_original(db, evidence_id, cipher=cipher_for(repository))
        records = db.execute("SELECT record_id, row_sha256, record FROM trinetra_records WHERE case_id=? AND "
                             "evidence_id=? ORDER BY record_index", (case_id, evidence_id)).fetchall()
        job = db.execute("SELECT job_id, report FROM trinetra_ingestion_jobs WHERE evidence_id=? AND status LIKE "
                         "'COMPLETED%' ORDER BY created_at DESC LIMIT 1", (evidence_id,)).fetchone()
    problems, bad_rows = [], []
    if actual != row["source_sha256"] or size != row["size_bytes"]:
        problems.append({"code": "ORIGINAL_HASH_MISMATCH",
                         "message": "original bytes do not match the SHA-256 and size recorded at acquisition"})
    for r in records:
        record = json.loads(r["record"])
        recomputed = sha256_text(canonical_json({"source_sha256": row["source_sha256"], "pointer": record["pointer"],
                                                 "fields": record["raw_fields"]}))
        if not (recomputed == r["row_sha256"] == record["provenance"]["row_sha256"]
                and record["case_id"] == case_id and record["evidence_id"] == evidence_id):
            bad_rows.append(r["record_id"])
    if bad_rows:
        problems.append({"code": "RECORD_HASH_MISMATCH", "message": f"{len(bad_rows)} record(s) fail row-hash "
                                                                    "verification", "record_ids": bad_rows[:50]})
    digest = sha256_text("\n".join(r["row_sha256"] for r in records))
    expected = None
    if row["status"] in {"PROCESSED", "DISPOSED", "INTEGRITY_QUARANTINED"} and job is not None:
        expected = json.loads(job["report"] or "{}").get("records_digest")
        if expected is not None and expected != digest:
            problems.append({"code": "RECORDS_DIGEST_MISMATCH",
                             "message": "the records digest differs from the ingestion job's report"})
    if row["status"] == "PROCESSED" and job is None:
        problems.append({"code": "NO_INGESTION_REPORT", "message": "no completed ingestion report to compare with"})
    return {"evidence_id": evidence_id, "source_name": row["source_name"], "status": row["status"],
            "result": "FAILED" if problems else "VERIFIED", "problems": problems,
            "sha256_recorded": row["source_sha256"], "sha256_recomputed": actual, "size_recorded": row["size_bytes"],
            "size_recomputed": size, "records_checked": len(records), "records_digest": digest,
            "records_digest_recorded": expected, "job_id": job["job_id"] if job else None,
            "meaning": "Integrity only: the stored bytes and records are unchanged since acquisition. This does not "
                       "establish authenticity, completeness, truth or admissibility."}
