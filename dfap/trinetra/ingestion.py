"""Case-scoped admission of evidence through the unchanged DFAP M01 parser.

Host adapters are trusted dependencies. Neither model output nor HTTP input may
construct identities, case memberships, or admission grants. There is no default
host identity, no filesystem-path input, and no external action in this module.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import tempfile
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from dfap.ingestion import IngestionParser
from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
from dfap.ldrm_subsystem.policy.access_policy import AccessPolicy
from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository, encode
from dfap.trinetra import CONTRACT_VERSION


# Exceptions live in the central hierarchy; re-exported here for compatibility.
from dfap.trinetra.errors import (  # noqa: E402,F401
    AuthenticationRequired, CapacityExceeded, EvidenceIntegrityError, InvalidSource, SourceConflict,
)


@dataclass(frozen=True)
class AdmissionGrant:
    """Host-issued human decision bound to exact bytes, case, and interpretation."""

    grant_id: str
    case_id: str
    source_name: str
    source_sha256: str
    source_domain: str
    evidence_basis: str  # SYNTHETIC, ANONYMISED, or AUTHORISED
    authority_reference: str
    approved_by: str
    expires_at: datetime


@dataclass(frozen=True)
class IngestionLimits:
    max_bytes: int = 2 * 1024 * 1024
    max_rows: int = 10_000
    max_columns: int = 128

    def __post_init__(self):
        for value, ceiling in ((self.max_bytes, 2 * 1024 * 1024),
                               (self.max_rows, 10_000), (self.max_columns, 128)):
            if type(value) is not int or not 1 <= value <= ceiling:
                raise ValueError("Limits must be positive integers within the laptop profile")


EVENT_TYPES = {"CDR": "CALL", "IPDR": "IP_SESSION", "BANK": "TRANSACTION", "SOCIAL": "SOCIAL"}
SOURCE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\.(csv|json)\Z")
CASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")


class CaseIngestionService:
    def __init__(self, *, auth, cases, repository: SQLiteRepository,
                 audit: JournalAuditAdapter,
                 grant_lookup: Callable[[str], AdmissionGrant | None],
                 scratch_dir: Path, limits: IngestionLimits = IngestionLimits()):
        if audit.repository is not repository:
            raise ValueError("Evidence and audit must share one transaction repository")
        self.auth, self.policy = auth, AccessPolicy(auth, cases)
        self.repository, self.audit = repository, audit
        self.grant_lookup, self.limits = grant_lookup, limits
        self.scratch_dir = Path(scratch_dir)
        self.scratch_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._slot = threading.BoundedSemaphore(1)
        with repository.transaction():
            repository.connection.execute("""CREATE TABLE IF NOT EXISTS trinetra_sources (
                case_id TEXT NOT NULL, source_name TEXT NOT NULL,
                source_sha256 TEXT NOT NULL, source_domain TEXT NOT NULL,
                batch_id TEXT NOT NULL UNIQUE, raw BLOB NOT NULL, result TEXT NOT NULL,
                PRIMARY KEY(case_id, source_name))""")

    def _verified_result(self, row, case_id):
        # The authenticated journal commits to the stored result and exact raw bytes.
        payload = row["result"]
        digest = hashlib.sha256(payload.encode()).hexdigest()
        events = self.audit.get_events_for_entity(case_id)
        if (hashlib.sha256(row["raw"]).hexdigest() != row["source_sha256"]
                or not any(event.action == "M01_INGEST_ACCEPTED"
                           and event.metadata.get("batch_id") == row["batch_id"]
                           and event.metadata.get("source_sha256") == row["source_sha256"]
                           and event.metadata.get("result_sha256") == digest
                           for event in events)):
            raise EvidenceIntegrityError("Stored evidence integrity failure")
        result = json.loads(payload)
        if (result["case_id"] != case_id or result["batch_id"] != row["batch_id"]
                or result["source_name"] != row["source_name"]
                or result["source_domain"] != row["source_domain"]
                or result["source_sha256"] != row["source_sha256"]):
            raise EvidenceIntegrityError("Stored evidence scope mismatch")
        return result

    def authorize(self, credential: str, case_id: str, permission: str):
        user = self.auth.authenticate(credential)
        if user is None:
            raise AuthenticationRequired("Authentication required")
        if not isinstance(case_id, str) or not CASE_ID.fullmatch(case_id):
            raise PermissionError("Case access denied")
        try:
            return self.policy.require(user.user_id, permission, case_id=case_id)
        except PermissionError:
            self.audit.log_security_violation("CASE_ACCESS_DENIED", user.user_id,
                                              {"case_id": case_id, "target_id": case_id})
            raise

    def _grant(self, grant_id, case_id, source_name, domain, digest):
        grant = self.grant_lookup(grant_id)
        if not isinstance(grant, AdmissionGrant):
            raise PermissionError("Evidence admission denied")
        if (grant.grant_id != grant_id or grant.case_id != case_id
                or grant.source_name != source_name or grant.source_domain != domain
                or grant.source_sha256 != digest
                or grant.evidence_basis not in {"SYNTHETIC", "ANONYMISED", "AUTHORISED"}
                or not grant.authority_reference.strip()
                or grant.expires_at.tzinfo is None
                or grant.expires_at <= datetime.now(timezone.utc)):
            raise PermissionError("Evidence admission denied")
        approver = self.policy.require(grant.approved_by, "AUTHORIZE_REQUEST", case_id=case_id)
        if not approver.is_human or not approver.designated_approver:
            raise PermissionError("Human evidence approval required")
        return grant

    def _preflight(self, source_name: str, raw: bytes):
        if not isinstance(source_name, str) or not SOURCE_NAME.fullmatch(source_name):
            raise InvalidSource("A plain CSV or JSON filename is required")
        if not isinstance(raw, bytes) or not 0 < len(raw) <= self.limits.max_bytes:
            raise InvalidSource("Source byte limit exceeded or source is empty")
        try:
            text = raw.decode("utf-8")
            if "\x00" in text:
                raise InvalidSource("NUL bytes are unsupported")
            if source_name.endswith(".csv"):
                reader = csv.reader(io.StringIO(text), strict=True)
                headers = next(reader)
                if (not headers or len(headers) > self.limits.max_columns
                        or len(set(headers)) != len(headers)
                        or any(not h.strip() for h in headers)):
                    raise InvalidSource("Invalid CSV headers")
                count = 0
                for row in reader:
                    count += 1
                    if count > self.limits.max_rows or len(row) != len(headers):
                        raise InvalidSource("CSV row limit or column mismatch")
            else:
                def unique_object(pairs):
                    result = {}
                    for key, value in pairs:
                        if key in result:
                            raise InvalidSource("Duplicate JSON field")
                        result[key] = value
                    return result

                data = json.loads(text, object_pairs_hook=unique_object)
                rows = data if isinstance(data, list) else [data]
                if not 0 < len(rows) <= self.limits.max_rows:
                    raise InvalidSource("JSON row limit exceeded or source is empty")
                columns = set()
                for row in rows:
                    if not isinstance(row, dict) or not row:
                        raise InvalidSource("JSON records must be flat objects")
                    columns.update(row)
                    if len(columns) > self.limits.max_columns:
                        raise InvalidSource("JSON column limit exceeded")
                    for key, value in row.items():
                        if (not key.strip() or isinstance(value, (dict, list))
                                or isinstance(value, float) and not math.isfinite(value)):
                            raise InvalidSource("Unsupported JSON field")
        except (UnicodeError, csv.Error, StopIteration, ValueError, RecursionError) as exc:
            if isinstance(exc, InvalidSource):
                raise
            raise InvalidSource("Malformed UTF-8 CSV or JSON source") from exc

    def ingest(self, *, credential: str, case_id: str, source_name: str,
               source_domain: str, raw: bytes, grant_id: str) -> dict:
        user = self.authorize(credential, case_id, "INGEST_DATASET")
        if not self._slot.acquire(blocking=False):
            raise CapacityExceeded("An ingestion is already running")
        try:
            self._preflight(source_name, raw)
            if source_domain not in EVENT_TYPES:
                raise InvalidSource("Unsupported source domain")
            digest = hashlib.sha256(raw).hexdigest()
            grant = self._grant(grant_id, case_id, source_name, source_domain, digest)
            with tempfile.TemporaryDirectory(prefix="m01-", dir=self.scratch_dir) as stage:
                path = Path(stage) / source_name
                path.write_bytes(raw)
                try:
                    events, provenance, report = IngestionParser().parse_file(
                        str(path), source_domain, EVENT_TYPES[source_domain])
                except (ValueError, TypeError, OverflowError) as exc:
                    raise InvalidSource("Source cannot be normalized") from exc
            result = {
                "contract_version": CONTRACT_VERSION, "case_id": case_id,
                "batch_id": str(uuid.uuid4()), "source_name": source_name,
                "source_sha256": digest, "source_domain": source_domain,
                "grant_id": grant.grant_id, "evidence_basis": grant.evidence_basis,
                "authority_reference": grant.authority_reference,
                "approved_by": grant.approved_by, "ingested_by": user.user_id,
                "ingested_at": datetime.now(timezone.utc).isoformat(),
                "events": events, "provenance": provenance, "validation": report.to_dict(),
                "interpretation": "OBSERVED_SOURCE_RECORDS_NOT_VERIFIED_REAL_WORLD_FACTS",
            }
            with self.repository.transaction():
                # Recheck revocation after parsing, before any persistence or return.
                self.authorize(credential, case_id, "INGEST_DATASET")
                self._grant(grant_id, case_id, source_name, source_domain, digest)
                existing = self.repository.connection.execute(
                    "SELECT * FROM trinetra_sources WHERE case_id=? AND source_name=?",
                    (case_id, source_name)).fetchone()
                if existing:
                    if existing["source_sha256"] != digest or existing["source_domain"] != source_domain:
                        raise SourceConflict("Source name already identifies different evidence")
                    result = self._verified_result(existing, case_id)
                    action = "M01_INGEST_REPLAY"
                else:
                    self.repository.connection.execute(
                        "INSERT INTO trinetra_sources VALUES(?,?,?,?,?,?,?)",
                        (case_id, source_name, digest, source_domain,
                         result["batch_id"], raw, encode(result)))
                    action = "M01_INGEST_ACCEPTED"
                self.audit.log_event(action, "TRINETRAEvidenceBatch", case_id, user.user_id,
                                     {"case_id": case_id, "batch_id": result["batch_id"],
                                      "source_sha256": digest, "grant_id": grant_id,
                                      "result_sha256": hashlib.sha256(encode(result).encode()).hexdigest()})
            return result
        except (InvalidSource, PermissionError, SourceConflict):
            self.audit.log_security_violation("M01_ADMISSION_REJECTED", user.user_id,
                                              {"case_id": case_id, "target_id": case_id})
            raise
        finally:
            self._slot.release()

    def get_batch(self, *, credential: str, case_id: str, batch_id: str) -> dict:
        user = self.authorize(credential, case_id, "VERIFY_EVIDENCE")
        with self.repository.transaction():
            row = self.repository.connection.execute(
                "SELECT * FROM trinetra_sources WHERE case_id=? AND batch_id=?",
                (case_id, batch_id)).fetchone()
            if row is None:
                raise KeyError("Evidence batch not found")
            result = self._verified_result(row, case_id)
            self.audit.log_event("M01_EVIDENCE_READ", "TRINETRAEvidenceBatch", case_id,
                                 user.user_id, {"case_id": case_id, "batch_id": batch_id})
            return result
