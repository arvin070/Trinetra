"""TRINETRA Universal Evidence Ingestion Engine (M01 + M16).

Flow: authenticate -> case authorization -> upload validation -> human
admission grant bound to the exact bytes -> immutable storage of the original
-> asynchronous job: parse, detect schema, normalize, validate, deduplicate,
quarantine -> one atomic write of records, report and audit entry.

Original bytes are stored once per (case, SHA-256) and are protected by
database triggers against update and deletion. Every read of stored evidence
re-verifies the hash. All processing is local; nothing leaves the host.
"""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone

from dfap.trinetra.access import INGEST, READ, CaseGuard
from dfap.trinetra.config import TrinetraSettings, get_settings
from dfap.trinetra.db import apply_migrations
from dfap.trinetra.errors import (
    CapacityExceeded, EvidenceIntegrityError, InvalidSource, NotFound, SourceConflict, ValidationFailed,
)
from dfap.trinetra.evidence import formats, mappings
from dfap.trinetra.evidence import normalize as n
from dfap.trinetra.evidence.schema import (
    EVIDENCE_SCHEMA_VERSION, IngestionOptions, build_record, canonical_json, evidence_id_for, sha256_text,
)
from dfap.trinetra.log import get_logger, log_context

log = get_logger("ingestion")
ENGINE_VERSION = "trinetra.ingestion-engine.v1"
MAX_QUARANTINE_ROWS = 1000
TERMINAL = {"COMPLETED", "COMPLETED_WITH_REJECTIONS", "QUARANTINED", "FAILED"}


def _locked(method):
    """Serialize reads with background writers on the shared SQLite connection."""
    import functools

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.repository.lock:
            return method(self, *args, **kwargs)
    return wrapper


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class UniversalIngestionEngine:
    def __init__(self, *, auth, cases, repository, audit, grant_lookup,
                 settings: TrinetraSettings | None = None):
        if audit.repository is not repository:
            raise ValueError("Evidence and audit must share one transaction repository")
        self.settings = settings or get_settings()
        self.repository, self.audit, self.grant_lookup = repository, audit, grant_lookup
        self.guard = CaseGuard(auth, cases, audit)
        apply_migrations(repository)
        from dfap.trinetra.security.crypto import Cipher
        self.cipher = Cipher.from_settings(self.settings)   # M15: evidence originals sealed at rest
        from dfap.trinetra.security.crypto import register
        register(repository, self.cipher)
        if self.cipher is None and getattr(self.settings, "require_encryption_at_rest", False):
            from dfap.trinetra.errors import ConfigurationError
            raise ConfigurationError("TRINETRA_REQUIRE_ENCRYPTION_AT_REST is set but no evidence keyring is configured")
        workers = self.settings.ingest_workers
        self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="trinetra-ingest")
        self._capacity = threading.BoundedSemaphore(workers + self.settings.ingest_queue_size)
        self._progress: dict[str, dict] = {}
        self._futures: dict[str, Future] = {}
        self._recover_interrupted_jobs()

    # ------------------------------------------------------------ helpers
    def _db(self):
        return self.repository.connection

    def _seal(self, raw, case_id, evidence_id, digest):
        from dfap.trinetra.security.crypto import evidence_aad, seal
        return seal(self.cipher, raw, evidence_aad(case_id, evidence_id, digest))

    def original_bytes(self, row) -> bytes:
        """Plaintext original of an evidence row (decrypts sealed originals; authenticated by row binding)."""
        from dfap.trinetra.security.crypto import evidence_aad, open_blob
        return open_blob(self.cipher, row["raw"], evidence_aad(row["case_id"], row["evidence_id"],
                                                                row["source_sha256"]))

    def _history(self, evidence_id, case_id, actor, action, detail):
        seq = self._db().execute("SELECT COALESCE(MAX(sequence),0)+1 FROM trinetra_processing_history "
                                 "WHERE evidence_id=?", (evidence_id,)).fetchone()[0]
        self._db().execute("INSERT INTO trinetra_processing_history VALUES (?,?,?,?,?,?,?)",
                           (evidence_id, seq, case_id, _now(), actor, action, canonical_json(detail)))

    def _recover_interrupted_jobs(self):
        # A restart cannot resume a half-finished in-memory job; record that explicitly.
        with self.repository.transaction():
            for row in self._db().execute("SELECT job_id, evidence_id, case_id FROM trinetra_ingestion_jobs "
                                          "WHERE status IN ('QUEUED','RUNNING')").fetchall():
                self._db().execute("UPDATE trinetra_ingestion_jobs SET status='FAILED', finished_at=?, "
                                   "error_summary=? WHERE job_id=?",
                                   (_now(), canonical_json({"reason": "INTERRUPTED_BY_RESTART"}), row["job_id"]))
                self._history(row["evidence_id"], row["case_id"], "system", "JOB_INTERRUPTED",
                              {"job_id": row["job_id"]})

    def shutdown(self, wait=True):
        self._executor.shutdown(wait=wait)

    # ------------------------------------------------------------- submit
    def submit(self, *, credential: str, case_id: str, source_name: str, raw: bytes, grant_id: str,
               options: IngestionOptions | None = None, wait: bool = False) -> dict:
        user = self.guard.require(credential, case_id, INGEST)
        options = options or IngestionOptions()
        self._validate_options(options)
        if not isinstance(raw, (bytes, bytearray)) or not raw:
            raise InvalidSource("Evidence source is empty")
        if len(raw) > self.settings.max_upload_bytes:
            raise InvalidSource("Evidence exceeds the configured upload size limit")
        if not isinstance(source_name, str) or not formats.SOURCE_NAME.fullmatch(source_name) \
                or ".." in source_name:
            raise InvalidSource("A plain filename with a supported extension is required")
        raw = bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        try:
            grant = self.guard.check_grant(self.grant_lookup, grant_id, case_id, source_name, digest,
                                           options.declared_domain)
        except PermissionError:
            self.audit.log_security_violation("EVIDENCE_ADMISSION_REJECTED", user.user_id,
                                              {"case_id": case_id, "target_id": case_id,
                                               "source_sha256": digest})
            raise
        evidence_id = evidence_id_for(case_id, digest)
        try:
            detected_format = formats.detect_format(source_name, raw)
            format_error = None
        except InvalidSource as exc:
            detected_format, format_error = "UNSUPPORTED", str(exc)

        if not self._capacity.acquire(blocking=False):
            raise CapacityExceeded()
        try:
            with self.repository.transaction():
                existing = self._db().execute("SELECT evidence_id FROM trinetra_evidence WHERE case_id=? "
                                              "AND source_sha256=?", (case_id, digest)).fetchone()
                if existing:
                    job = self._db().execute("SELECT job_id, status FROM trinetra_ingestion_jobs WHERE "
                                             "evidence_id=? ORDER BY created_at DESC LIMIT 1",
                                             (evidence_id,)).fetchone()
                    self._history(evidence_id, case_id, user.user_id, "DUPLICATE_SUBMISSION",
                                  {"source_name": source_name, "grant_id": grant_id})
                    self.audit.log_event("EVIDENCE_DUPLICATE_SUBMISSION", "TRINETRAEvidence", case_id,
                                         user.user_id, {"evidence_id": evidence_id, "source_sha256": digest})
                    self._capacity.release()
                    return {"evidence_id": evidence_id, "job_id": job["job_id"], "status": job["status"],
                            "source_sha256": digest, "duplicate_submission": True}
                job_id = f"JOB-{uuid.uuid4().hex[:16].upper()}"
                status = "QUARANTINED" if format_error else "RECEIVED"
                self._db().execute(
                    "INSERT INTO trinetra_evidence VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (evidence_id, case_id, source_name, digest, len(raw), detected_format,
                     mappings.canonical_domain(options.declared_domain), None, None, status, grant.grant_id,
                     grant.evidence_basis, user.user_id, _now(), canonical_json(options.to_dict()),
                     self._seal(raw, case_id, evidence_id, digest)))
                self._db().execute("INSERT INTO trinetra_ingestion_jobs (job_id, evidence_id, case_id, status, "
                                   "created_at) VALUES (?,?,?,?,?)",
                                   (job_id, evidence_id, case_id, "QUARANTINED" if format_error else "QUEUED",
                                    _now()))
                self._history(evidence_id, case_id, user.user_id, "RECEIVED",
                              {"source_name": source_name, "size_bytes": len(raw), "grant_id": grant.grant_id,
                               "approved_by": grant.approved_by, "detected_format": detected_format})
                self.audit.log_event("EVIDENCE_RECEIVED", "TRINETRAEvidence", case_id, user.user_id,
                                     {"evidence_id": evidence_id, "job_id": job_id, "source_sha256": digest,
                                      "grant_id": grant.grant_id, "size_bytes": len(raw)})
                if format_error:
                    self._quarantine_source(case_id, evidence_id, job_id, "UNSUPPORTED_FORMAT", format_error, {})
        except BaseException:
            self._capacity.release()
            raise
        if format_error:
            self._capacity.release()
            return {"evidence_id": evidence_id, "job_id": job_id, "status": "QUARANTINED",
                    "source_sha256": digest, "reason": format_error}
        self._progress[job_id] = {"phase": "QUEUED", "records_seen": 0}
        future = self._executor.submit(self._run_job, job_id, user.user_id)
        self._futures[job_id] = future
        if wait:
            future.result()
        return {"evidence_id": evidence_id, "job_id": job_id,
                "status": self._job_row(job_id)["status"], "source_sha256": digest}

    def _validate_options(self, o: IngestionOptions):
        if o.declared_domain and mappings.canonical_domain(o.declared_domain) is None:
            raise ValidationFailed("Unsupported declared domain")
        if o.source_timezone:
            from zoneinfo import ZoneInfo
            try:
                ZoneInfo(o.source_timezone)
            except Exception:
                raise ValidationFailed("Unknown source timezone") from None
        if o.default_country_code and not (o.default_country_code.isdigit() and 1 <= len(o.default_country_code) <= 3):
            raise ValidationFailed("default_country_code must be 1-3 digits")
        if o.reference_year is not None and not 1990 <= int(o.reference_year) <= 2100:
            raise ValidationFailed("reference_year out of range")
        if o.default_currency and o.default_currency.upper() not in n.ISO_4217:
            raise ValidationFailed("default_currency must be an ISO 4217 code")
        if not isinstance(o.field_overrides, dict) or len(o.field_overrides) > 64:
            raise ValidationFailed("field_overrides must be a small mapping")

    # ----------------------------------------------------------- the job
    def _job_row(self, job_id):
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_ingestion_jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise NotFound("Ingestion job not found")
        return row

    def _quarantine_source(self, case_id, evidence_id, job_id, reason, detail, report):
        self._db().execute("INSERT INTO trinetra_quarantine VALUES (?,?,?,?,?,?,?,?)",
                           (f"QRN-{uuid.uuid4().hex[:16].upper()}", case_id, evidence_id, "SOURCE", None,
                            reason, detail[:2000], _now()))
        self._db().execute("UPDATE trinetra_evidence SET status='QUARANTINED' WHERE evidence_id=?", (evidence_id,))
        self._db().execute("UPDATE trinetra_ingestion_jobs SET status='QUARANTINED', finished_at=?, report=?, "
                           "error_summary=? WHERE job_id=?",
                           (_now(), canonical_json(report), canonical_json({"reason": reason, "detail": detail}),
                            job_id))
        self._history(evidence_id, case_id, "system", "QUARANTINED", {"reason": reason, "detail": detail[:500]})
        self.audit.log_event("EVIDENCE_QUARANTINED", "TRINETRAEvidence", case_id, "system",
                             {"evidence_id": evidence_id, "job_id": job_id, "reason": reason})

    def _run_job(self, job_id, actor):
        job = self._job_row(job_id)
        case_id, evidence_id = job["case_id"], job["evidence_id"]
        with log_context(case_id=case_id, evidence_id=evidence_id, job_id=job_id):
            try:
                self._process(job_id, case_id, evidence_id, actor)
            except Exception as exc:  # recorded, never swallowed silently
                log.exception("ingestion job failed")
                with self.repository.transaction():
                    self._db().execute("UPDATE trinetra_ingestion_jobs SET status='FAILED', finished_at=?, "
                                       "error_summary=? WHERE job_id=?",
                                       (_now(), canonical_json({"reason": "PROCESSING_ERROR",
                                                                "type": type(exc).__name__}), job_id))
                    self._db().execute("UPDATE trinetra_evidence SET status='FAILED' WHERE evidence_id=?",
                                       (evidence_id,))
                    self._history(evidence_id, case_id, "system", "FAILED", {"type": type(exc).__name__})
                    self.audit.log_event("EVIDENCE_PROCESSING_FAILED", "TRINETRAEvidence", case_id, "system",
                                         {"evidence_id": evidence_id, "job_id": job_id})
            finally:
                self._progress.pop(job_id, None)
                self._capacity.release()

    def _process(self, job_id, case_id, evidence_id, actor):
        started = _now()
        with self.repository.transaction():
            self._db().execute("UPDATE trinetra_ingestion_jobs SET status='RUNNING', started_at=? WHERE job_id=?",
                               (started, job_id))
            ev = self._db().execute("SELECT * FROM trinetra_evidence WHERE evidence_id=?", (evidence_id,)).fetchone()
        raw = self.original_bytes(ev)
        if hashlib.sha256(raw).hexdigest() != ev["source_sha256"]:
            raise EvidenceIntegrityError()
        opts = json.loads(ev["options"])
        options = IngestionOptions(**opts)
        progress = self._progress.setdefault(job_id, {})
        progress.update(phase="PARSING", records_seen=0)
        try:
            from dfap.trinetra.security.sandbox import parse as isolated_parse   # M15: resource-limited parsing
            parsed = isolated_parse(self.settings, ev["source_name"], raw,
                                    max_records=self.settings.max_records_per_source,
                                    max_columns=self.settings.max_columns,
                                    max_xlsx_uncompressed=self.settings.max_xlsx_uncompressed_bytes)
        except InvalidSource as exc:
            with self.repository.transaction():
                self._quarantine_source(case_id, evidence_id, job_id, "MALFORMED_SOURCE", str(exc),
                                        {"engine_version": ENGINE_VERSION})
            return
        progress.update(phase="MAPPING", records_seen=len(parsed.records))
        mapping = mappings.detect_mapping(parsed.headers, options.declared_domain, options.field_overrides)
        report = {"engine_version": ENGINE_VERSION, "schema_version": EVIDENCE_SCHEMA_VERSION,
                  "parser_version": formats.PARSER_VERSION, "detected_format": parsed.detected_format,
                  "headers": parsed.headers, "mapping": mapping.to_dict(), "notes": parsed.notes,
                  "options": options.to_dict(), "started_at": started}
        if mapping.domain is None:
            with self.repository.transaction():
                reason = "SCHEMA_AMBIGUOUS" if mapping.status == "AMBIGUOUS" else "SCHEMA_NOT_DETECTED"
                self._quarantine_source(case_id, evidence_id, job_id, reason,
                                        "Declare the source domain or supply field overrides", report)
            return
        if mapping.missing_required:
            with self.repository.transaction():
                self._quarantine_source(case_id, evidence_id, job_id, "REQUIRED_FIELDS_UNMAPPED",
                                        ", ".join(mapping.missing_required), report)
            return
        schema = mappings.SCHEMAS[mapping.domain]
        progress.update(phase="NORMALIZING")
        ingested_at = _now()
        accepted, rejections = [], []
        for raw_record in parsed.records:
            outcome = build_record(raw=raw_record, schema=schema, field_map=mapping.field_map, case_id=case_id,
                                   evidence_id=evidence_id, source_name=ev["source_name"],
                                   source_sha256=ev["source_sha256"], options=options, job_id=job_id,
                                   ingested_at=ingested_at, mapping_status=mapping.status)
            if outcome.record is None:
                rejections.append((raw_record, *outcome.rejection))
            else:
                accepted.append(outcome.record)
            progress["records_processed"] = len(accepted) + len(rejections)

        total = len(parsed.records)
        ratio = len(rejections) / total if total else 1.0
        reasons = Counter(r[1] for r in rejections)
        report.update(records_seen=total, records_rejected=len(rejections), rejection_reasons=dict(reasons),
                      malformed_ratio=round(ratio, 4))
        if not accepted or ratio > self.settings.quarantine_malformed_ratio:
            with self.repository.transaction():
                self._write_rejections(case_id, evidence_id, rejections)
                self._quarantine_source(case_id, evidence_id, job_id, "MALFORMED_RECORD_RATIO_EXCEEDED",
                                        f"{len(rejections)} of {total} records rejected", report)
            return

        progress.update(phase="DEDUPLICATING")
        with self.repository.transaction():
            # Duplicates: identical normalized content inside this source or already stored in the case.
            seen, duplicates = {}, 0
            for record in accepted:
                content = record.pop("_content_hash")
                prior = seen.get(content)
                kind = "WITHIN_SOURCE" if prior else None
                if prior is None:
                    row = self._db().execute("SELECT record_id FROM trinetra_records WHERE case_id=? AND "
                                             "content_hash=? AND duplicate_of IS NULL LIMIT 1",
                                             (case_id, content)).fetchone()
                    prior, kind = (row["record_id"], "CROSS_SOURCE") if row else (None, None)
                if prior:
                    duplicates += 1
                    record["quality"].update(duplicate_of=prior, duplicate_kind=kind)
                else:
                    seen[content] = record["record_id"]
                record["_content_hash"] = content
            ts_status = Counter(r["timestamp"]["status"] for r in accepted)
            warnings = Counter(w.split(":", 1)[0] for r in accepted for w in r["quality"]["warnings"])
            for record in accepted:
                content = record.pop("_content_hash")
                self._db().execute("INSERT INTO trinetra_records VALUES (?,?,?,?,?,?,?,?,?,?)",
                                   (record["record_id"], case_id, evidence_id, record["record_index"],
                                    record["domain"], record["occurred_at"], record["provenance"]["row_sha256"],
                                    content, record["quality"]["duplicate_of"], canonical_json(record)))
            self._write_rejections(case_id, evidence_id, rejections)
            records_digest = sha256_text("\n".join(r["provenance"]["row_sha256"] for r in accepted))
            status = "COMPLETED_WITH_REJECTIONS" if rejections else "COMPLETED"
            report.update(records_accepted=len(accepted), records_duplicate=duplicates,
                          timestamp_status=dict(ts_status), warning_summary=dict(warnings.most_common(20)),
                          records_digest=records_digest, domain=mapping.domain, finished_at=_now(),
                          interpretation="Accepted records are observed source content, not verified facts.")
            self._db().execute("UPDATE trinetra_ingestion_jobs SET status=?, finished_at=?, records_seen=?, "
                               "records_accepted=?, records_rejected=?, records_duplicate=?, report=? "
                               "WHERE job_id=?", (status, report["finished_at"], total, len(accepted),
                                                  len(rejections), duplicates, canonical_json(report), job_id))
            self._db().execute("UPDATE trinetra_evidence SET status='PROCESSED', detected_domain=?, "
                               "mapping_confidence=? WHERE evidence_id=?",
                               (mapping.domain, mapping.confidence, evidence_id))
            self._history(evidence_id, case_id, actor, "NORMALIZED",
                          {"job_id": job_id, "domain": mapping.domain, "accepted": len(accepted),
                           "rejected": len(rejections), "duplicates": duplicates})
            self.audit.log_event("EVIDENCE_INGESTED", "TRINETRAEvidence", case_id, actor,
                                 {"evidence_id": evidence_id, "job_id": job_id, "records_digest": records_digest,
                                  "report_sha256": sha256_text(canonical_json(report)),
                                  "accepted": len(accepted), "rejected": len(rejections)})

    def _write_rejections(self, case_id, evidence_id, rejections):
        for raw_record, reason, detail in rejections[:MAX_QUARANTINE_ROWS]:
            self._db().execute("INSERT INTO trinetra_quarantine VALUES (?,?,?,?,?,?,?,?)",
                               (f"QRN-{uuid.uuid4().hex[:16].upper()}", case_id, evidence_id, "RECORD",
                                canonical_json(raw_record.pointer), reason, detail[:500], _now()))
        if len(rejections) > MAX_QUARANTINE_ROWS:
            self._db().execute("INSERT INTO trinetra_quarantine VALUES (?,?,?,?,?,?,?,?)",
                               (f"QRN-{uuid.uuid4().hex[:16].upper()}", case_id, evidence_id, "RECORD", None,
                                "TRUNCATED", f"{len(rejections) - MAX_QUARANTINE_ROWS} further rejections "
                                "counted in the job report", _now()))

    # -------------------------------------------------------------- reads
    def wait(self, job_id: str, timeout: float | None = None):
        future = self._futures.get(job_id)
        if future is not None:
            future.result(timeout)

    @_locked
    def get_job(self, *, credential, case_id, job_id) -> dict:
        self.guard.require(credential, case_id, READ)
        row = self._db().execute("SELECT * FROM trinetra_ingestion_jobs WHERE job_id=? AND case_id=?",
                                 (job_id, case_id)).fetchone()
        if row is None:
            raise NotFound("Ingestion job not found")
        out = {k: row[k] for k in row.keys() if k not in ("report", "error_summary")}
        out["report"] = json.loads(row["report"]) if row["report"] else None
        out["error_summary"] = json.loads(row["error_summary"]) if row["error_summary"] else None
        if row["status"] not in TERMINAL and job_id in self._progress:
            out["progress"] = dict(self._progress[job_id])
        return out

    @_locked
    def _evidence_row(self, case_id, evidence_id):
        row = self._db().execute("SELECT * FROM trinetra_evidence WHERE evidence_id=? AND case_id=?",
                                 (evidence_id, case_id)).fetchone()
        if row is None:
            raise NotFound("Evidence not found")
        raw = self.original_bytes(row)
        if hashlib.sha256(raw).hexdigest() != row["source_sha256"] or len(raw) != row["size_bytes"]:
            raise EvidenceIntegrityError()
        return row

    @_locked
    def get_evidence(self, *, credential, case_id, evidence_id) -> dict:
        self.guard.require(credential, case_id, READ)
        row = self._evidence_row(case_id, evidence_id)
        meta = {k: row[k] for k in row.keys() if k not in ("raw", "options")}
        meta["options"] = json.loads(row["options"])
        meta["integrity"] = "VERIFIED_SHA256"
        meta["history"] = [dict(h) | {"detail": json.loads(h["detail"])} for h in self._db().execute(
            "SELECT sequence, at, actor, action, detail FROM trinetra_processing_history WHERE evidence_id=? "
            "ORDER BY sequence", (evidence_id,))]
        meta["jobs"] = [r["job_id"] for r in self._db().execute(
            "SELECT job_id FROM trinetra_ingestion_jobs WHERE evidence_id=? ORDER BY created_at", (evidence_id,))]
        return meta

    @_locked
    def list_evidence(self, *, credential, case_id) -> list[dict]:
        self.guard.require(credential, case_id, READ)
        return [dict(r) for r in self._db().execute(
            "SELECT evidence_id, source_name, source_sha256, size_bytes, detected_format, detected_domain, "
            "status, received_at, received_by FROM trinetra_evidence WHERE case_id=? ORDER BY received_at",
            (case_id,))]

    def get_original(self, *, credential, case_id, evidence_id) -> bytes:
        user = self.guard.require(credential, case_id, READ)
        with self.repository.transaction():
            row = self._evidence_row(case_id, evidence_id)
            if row["status"] == "DISPOSED":  # Module 11: authorized disposition ends access through TRINETRA
                raise SourceConflict("Evidence has been disposed; its original is no longer available")
            self._history(evidence_id, case_id, user.user_id, "ORIGINAL_READ", {})
            self.audit.log_event("EVIDENCE_ORIGINAL_READ", "TRINETRAEvidence", case_id, user.user_id,
                                 {"evidence_id": evidence_id, "source_sha256": row["source_sha256"]})
        return self.original_bytes(row)

    @_locked
    def get_records(self, *, credential, case_id, evidence_id=None, offset=0, limit=100,
                    include_duplicates=True) -> dict:
        user = self.guard.require(credential, case_id, READ)
        if not (isinstance(offset, int) and offset >= 0 and isinstance(limit, int) and 1 <= limit <= 1000):
            raise ValidationFailed("offset must be >= 0 and limit within 1..1000")
        query, args = "FROM trinetra_records WHERE case_id=?", [case_id]
        if evidence_id:
            query, args = query + " AND evidence_id=?", args + [evidence_id]
        if not include_duplicates:
            query += " AND duplicate_of IS NULL"
        total = self._db().execute(f"SELECT count(*) {query}", args).fetchone()[0]
        rows = self._db().execute(f"SELECT record {query} ORDER BY occurred_at, record_id LIMIT ? OFFSET ?",
                                  args + [limit, offset]).fetchall()
        # M15.11: evidence content access is recorded (which page of which evidence, never the content)
        self.audit.log_event("EVIDENCE_RECORDS_READ", "TRINETRAEvidence", case_id, user.user_id,
                             {"case_id": case_id, "evidence_id": evidence_id, "offset": offset, "limit": limit,
                              "returned": len(rows)})
        return {"total": total, "offset": offset, "limit": limit, "records": [json.loads(r[0]) for r in rows]}

    @_locked
    def get_quarantine(self, *, credential, case_id, evidence_id=None) -> list[dict]:
        self.guard.require(credential, case_id, READ)
        query, args = "SELECT * FROM trinetra_quarantine WHERE case_id=?", [case_id]
        if evidence_id:
            query, args = query + " AND evidence_id=?", args + [evidence_id]
        out = []
        for row in self._db().execute(query + " ORDER BY created_at, quarantine_id", args):
            item = dict(row)
            item["pointer"] = json.loads(row["pointer"]) if row["pointer"] else None
            out.append(item)
        return out

    @_locked
    def case_records(self, case_id: str, include_duplicates: bool = False) -> list[dict]:
        """Internal read for agents; callers must already hold case authorization."""
        query = "SELECT r.record FROM trinetra_records r JOIN trinetra_evidence e USING(evidence_id) " \
                "WHERE r.case_id=? AND e.case_id=? AND e.status='PROCESSED'"
        if not include_duplicates:
            query += " AND r.duplicate_of IS NULL"
        rows = self._db().execute(query + " ORDER BY r.occurred_at, r.record_id", (case_id, case_id)).fetchall()
        return [json.loads(r[0]) for r in rows]

    @_locked
    def case_record_digest(self, case_id: str) -> str:
        rows = self._db().execute("SELECT record_id, row_sha256 FROM trinetra_records WHERE case_id=? "
                                  "AND duplicate_of IS NULL ORDER BY record_id", (case_id,)).fetchall()
        return sha256_text("\n".join(f"{r[0]}:{r[1]}" for r in rows))
