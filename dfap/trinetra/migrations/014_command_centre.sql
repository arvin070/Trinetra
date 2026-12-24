-- TRINETRA M13 Investigation Command Centre: TRINETRA-managed cases and interactive evidence admission.
-- Case assignments, notes and history are append-only; only a case's status pointer changes.

CREATE TABLE IF NOT EXISTS trinetra_cases (
    case_id TEXT PRIMARY KEY,
    case_number TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'ARCHIVED')),
    lead_user TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_cases_identity BEFORE UPDATE ON trinetra_cases
WHEN NEW.case_id IS NOT OLD.case_id OR NEW.case_number IS NOT OLD.case_number OR NEW.created_by IS NOT OLD.created_by
  OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'case identity is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_cases_no_delete BEFORE DELETE ON trinetra_cases
BEGIN SELECT RAISE(ABORT, 'cases are archived, never deleted'); END;

CREATE TABLE IF NOT EXISTS trinetra_case_assignments (
    case_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('ASSIGN', 'UNASSIGN')),
    case_role TEXT NOT NULL,
    actor TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (case_id, seq)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_case_assignments_immutable BEFORE UPDATE ON trinetra_case_assignments
BEGIN SELECT RAISE(ABORT, 'case assignments are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_case_assignments_no_delete BEFORE DELETE ON trinetra_case_assignments
BEGIN SELECT RAISE(ABORT, 'case assignments are append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_case_notes (
    note_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('OBJECTIVE', 'NOTE')),
    text TEXT NOT NULL,
    author TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_case_notes_immutable BEFORE UPDATE ON trinetra_case_notes
BEGIN SELECT RAISE(ABORT, 'case notes are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_case_notes_no_delete BEFORE DELETE ON trinetra_case_notes
BEGIN SELECT RAISE(ABORT, 'case notes are append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_case_history (
    case_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    payload TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL,
    PRIMARY KEY (case_id, seq)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_case_history_immutable BEFORE UPDATE ON trinetra_case_history
BEGIN SELECT RAISE(ABORT, 'case history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_case_history_no_delete BEFORE DELETE ON trinetra_case_history
BEGIN SELECT RAISE(ABORT, 'case history is append-only'); END;

-- Held upload bytes (content) are emptied once ingested or rejected; the decision columns are written once.
CREATE TABLE IF NOT EXISTS trinetra_admission_requests (
    request_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    declared_domain TEXT,
    ingest_options TEXT NOT NULL DEFAULT '{}',
    evidence_basis TEXT NOT NULL CHECK (evidence_basis IN ('SYNTHETIC', 'ANONYMISED', 'AUTHORISED')),
    authority_reference TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'INGESTED')),
    decided_by TEXT,
    decided_at TEXT,
    decision_note TEXT,
    grant_id TEXT UNIQUE,
    grant_expires_at TEXT,
    content BLOB,
    job_id TEXT,
    evidence_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_trinetra_admission_case ON trinetra_admission_requests(case_id, status);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_admission_identity BEFORE UPDATE ON trinetra_admission_requests
WHEN NEW.request_id IS NOT OLD.request_id OR NEW.case_id IS NOT OLD.case_id OR NEW.source_sha256 IS NOT OLD.source_sha256
  OR NEW.source_name IS NOT OLD.source_name OR NEW.requested_by IS NOT OLD.requested_by
  OR NEW.evidence_basis IS NOT OLD.evidence_basis OR NEW.authority_reference IS NOT OLD.authority_reference
  OR (OLD.decided_by IS NOT NULL AND NEW.decided_by IS NOT OLD.decided_by)
  OR (OLD.grant_id IS NOT NULL AND NEW.grant_id IS NOT OLD.grant_id)
  OR (OLD.status IN ('REJECTED', 'INGESTED') AND NEW.status IS NOT OLD.status)
BEGIN SELECT RAISE(ABORT, 'admission requests cannot be rewritten'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_admission_no_delete BEFORE DELETE ON trinetra_admission_requests
BEGIN SELECT RAISE(ABORT, 'admission requests are never deleted'); END;
