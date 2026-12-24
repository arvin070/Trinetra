"""Evidence admission for interactive uploads (program Module 13, M13.05).

TRINETRA ingests evidence only under an ``AdmissionGrant``: a designated human approver's decision bound to
the exact bytes, case, file name and interpretation (Module 02). The Command Centre's upload flow creates that
decision instead of assuming it:

1. An investigator (INGEST_DATASET) uploads a file with its evidence basis (SYNTHETIC, ANONYMISED or
   AUTHORISED) and an authority reference. The bytes are hashed and held in an admission request.
2. A designated approver (AUTHORIZE_REQUEST) who is not the uploader approves or rejects it. Approval issues
   a grant valid for a limited time and bound to that SHA-256; the approver never sees the content here.
3. The investigator starts ingestion; the M02 engine re-checks the grant against the stored bytes.

Requests and decisions are append-only; held bytes are released (emptied) once ingested or rejected.
"""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import datetime, timedelta, timezone

from dfap.trinetra.errors import AuthorizationDenied, NotFound, SourceConflict, ValidationFailed
from dfap.trinetra.evidence import formats
from dfap.trinetra.ingestion import AdmissionGrant

BASES = ("SYNTHETIC", "ANONYMISED", "AUTHORISED")
GRANT_HOURS = 24


def _now():
    return datetime.now(timezone.utc)


class AdmissionService:
    def __init__(self, engine):
        self.engine, self.guard, self.repository, self.audit = engine, engine.guard, engine.repository, engine.audit
        from dfap.trinetra.db import apply_migrations
        apply_migrations(self.repository)
        self._lock = threading.Lock()
        host_lookup = engine.grant_lookup

        def lookup(grant_id):
            grant = self._grant(grant_id)
            return grant if grant is not None else (host_lookup(grant_id) if host_lookup else None)

        engine.grant_lookup = lookup

    def _db(self):
        return self.repository.connection

    def _seal(self, raw, request_id, digest):   # M15: held uploads are sealed at rest like evidence originals
        from dfap.trinetra.security.crypto import seal
        return seal(getattr(self.engine, "cipher", None), raw, f"admission|{request_id}|{digest}")

    def _open(self, r) -> bytes:
        from dfap.trinetra.security.crypto import open_blob
        # authenticated decryption; swapped plaintext is refused by the engine's grant binding to the SHA-256
        return open_blob(getattr(self.engine, "cipher", None), r["content"],
                         f"admission|{r['request_id']}|{r['source_sha256']}")

    def _grant(self, grant_id):
        if not isinstance(grant_id, str) or not grant_id.startswith("ADM-GRANT-"):
            return None
        with self.repository.lock:
            r = self._db().execute("SELECT * FROM trinetra_admission_requests WHERE grant_id=?", (grant_id,)).fetchone()
        if r is None or r["status"] != "APPROVED":
            return None
        return AdmissionGrant(grant_id=r["grant_id"], case_id=r["case_id"], source_name=r["source_name"],
                              source_sha256=r["source_sha256"], source_domain=r["declared_domain"] or "AUTO",
                              evidence_basis=r["evidence_basis"], authority_reference=r["authority_reference"],
                              approved_by=r["decided_by"], expires_at=datetime.fromisoformat(r["grant_expires_at"]))

    @staticmethod
    def _public(r) -> dict:
        return {k: r[k] for k in ("request_id", "case_id", "source_name", "source_sha256", "size_bytes",
                                  "declared_domain", "ingest_options", "evidence_basis", "authority_reference", "requested_by",
                                  "requested_at", "status", "decided_by", "decided_at", "decision_note",
                                  "grant_expires_at", "job_id", "evidence_id")}

    def _get(self, request_id) -> dict:
        with self.repository.lock:
            r = self._db().execute("SELECT * FROM trinetra_admission_requests WHERE request_id=?",
                                   (request_id,)).fetchone()
        if r is None:
            raise NotFound("Admission request not found")
        return dict(r)

    # ------------------------------------------------------------------ investigator
    def request(self, *, credential, case_id, source_name, raw: bytes, evidence_basis, authority_reference,
                declared_domain=None, options=None) -> dict:
        user = self.guard.require_human(credential, case_id, "INGEST_DATASET")
        if not isinstance(source_name, str) or not formats.SOURCE_NAME.fullmatch(source_name) or ".." in source_name:
            raise ValidationFailed("source_name: a plain file name with a supported extension")
        if evidence_basis not in BASES:
            raise ValidationFailed(f"evidence_basis must be one of {list(BASES)}")
        if not isinstance(authority_reference, str) or not 3 <= len(authority_reference.strip()) <= 200:
            raise ValidationFailed("authority_reference: 3-200 characters (warrant, consent or dataset reference)")
        if not raw:
            raise ValidationFailed("The file is empty")
        if len(raw) > self.engine.settings.max_upload_bytes:
            raise ValidationFailed("The file exceeds the upload limit")
        options = {k: v for k, v in (options or {}).items() if v not in (None, "")}
        if set(options) - {"source_timezone", "day_first", "reference_year", "default_country_code", "default_currency"}:
            raise ValidationFailed("Unsupported ingestion option")
        from dfap.trinetra.evidence.schema import IngestionOptions
        self.engine._validate_options(IngestionOptions(declared_domain=declared_domain, **options))
        digest = hashlib.sha256(raw).hexdigest()
        request_id = f"ADM-{uuid.uuid4().hex[:16].upper()}"
        with self.repository.transaction():
            self._db().execute(
                "INSERT INTO trinetra_admission_requests (request_id, case_id, source_name, source_sha256, size_bytes, "
                "declared_domain, ingest_options, evidence_basis, authority_reference, requested_by, requested_at, status, content) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (request_id, case_id, source_name, digest, len(raw), declared_domain, json.dumps(options, sort_keys=True),
                 evidence_basis,
                 authority_reference.strip(), user.user_id, _now().isoformat(), "PENDING",
                 self._seal(raw, request_id, digest)))
        self.audit.log_event("EVIDENCE_ADMISSION_REQUESTED", "TRINETRAAdmission", case_id, user.user_id,
                             {"request_id": request_id, "source_name": source_name, "source_sha256": digest,
                              "size_bytes": len(raw), "evidence_basis": evidence_basis})
        return self._public(self._get(request_id))

    def list(self, *, credential, case_id, status=None) -> list[dict]:
        user = self.guard.authenticate(credential)
        for permission in ("INGEST_DATASET", "AUTHORIZE_REQUEST"):
            try:
                self.guard.policy.require(user.user_id, permission, case_id=case_id)
                break
            except PermissionError:
                continue
        else:
            self.guard.require(credential, case_id, "INGEST_DATASET")   # audits the denial and raises
        q, args = "SELECT * FROM trinetra_admission_requests WHERE case_id=?", [case_id]
        if status:
            q, args = q + " AND status=?", args + [status]
        with self.repository.lock:
            rows = self._db().execute(q + " ORDER BY requested_at DESC", args).fetchall()
        return [self._public(r) for r in rows]

    # ------------------------------------------------------------------ approver
    def decide(self, *, credential, case_id, request_id, decision, note) -> dict:
        user = self.guard.require(credential, case_id, "AUTHORIZE_REQUEST")
        if not (getattr(user, "is_human", False) and getattr(user, "designated_approver", False)):
            raise AuthorizationDenied("A designated human approver is required")
        r = self._get(request_id)
        if r["case_id"] != case_id:
            raise NotFound("Admission request not found")
        if r["requested_by"] == user.user_id:
            raise AuthorizationDenied("Separation of duties: the uploader cannot admit their own evidence")
        if decision not in {"APPROVE", "REJECT"}:
            raise ValidationFailed("decision must be APPROVE or REJECT")
        if not isinstance(note, str) or not 3 <= len(note.strip()) <= 1000:
            raise ValidationFailed("A decision note (3-1000 characters) is required")
        with self.repository.transaction():
            cur = self._db().execute("SELECT status FROM trinetra_admission_requests WHERE request_id=?",
                                     (request_id,)).fetchone()
            if cur["status"] != "PENDING":
                raise SourceConflict("This request has already been decided")
            grant_id = expires = None
            if decision == "APPROVE":
                grant_id = f"ADM-GRANT-{uuid.uuid4().hex[:16].upper()}"
                expires = (_now() + timedelta(hours=GRANT_HOURS)).isoformat()
            self._db().execute("UPDATE trinetra_admission_requests SET status=?, decided_by=?, decided_at=?, "
                               "decision_note=?, grant_id=?, grant_expires_at=?, content=? WHERE request_id=?",
                               ("APPROVED" if grant_id else "REJECTED", user.user_id, _now().isoformat(),
                                note.strip(), grant_id, expires, None if not grant_id else r["content"],
                                request_id))
        self.audit.log_event("EVIDENCE_ADMISSION_DECIDED", "TRINETRAAdmission", case_id, user.user_id,
                             {"request_id": request_id, "decision": decision, "source_sha256": r["source_sha256"]})
        return self._public(self._get(request_id))

    # ------------------------------------------------------------------ ingestion
    def ingest(self, *, credential, case_id, request_id, options=None) -> dict:
        self.guard.require_human(credential, case_id, "INGEST_DATASET")
        with self._lock:
            r = self._get(request_id)
            if r["case_id"] != case_id:
                raise NotFound("Admission request not found")
            if r["status"] != "APPROVED" or r["content"] is None:
                raise SourceConflict("Only an approved, not yet ingested request can be ingested")
            if datetime.fromisoformat(r["grant_expires_at"]) <= _now():
                raise SourceConflict("The admission grant has expired; request admission again")
            from dfap.trinetra.evidence.schema import IngestionOptions
            stored = json.loads(r["ingest_options"] or "{}")
            options = options or IngestionOptions(declared_domain=r["declared_domain"], **stored)
            job = self.engine.submit(credential=credential, case_id=case_id, source_name=r["source_name"],
                                     raw=self._open(r), grant_id=r["grant_id"], options=options)
            with self.repository.transaction():
                self._db().execute("UPDATE trinetra_admission_requests SET status='INGESTED', content=NULL, job_id=?, "
                                   "evidence_id=? WHERE request_id=?",
                                   (job.get("job_id"), job.get("evidence_id"), request_id))
        return {**self._public(self._get(request_id)), "job": job}
