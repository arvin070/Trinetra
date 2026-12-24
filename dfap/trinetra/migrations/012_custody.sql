-- TRINETRA M11 Evidence Verification and Chain of Custody.
-- Existing evidence tables become append-only; the custody log is hash-chained per case with keyed
-- (HMAC-SHA256) checkpoints; verification results, holds and dispositions are append-only.

-- Existing M02 tables: processing history, records and quarantine are never altered after insert.
CREATE TRIGGER IF NOT EXISTS trg_trinetra_processing_history_immutable BEFORE UPDATE ON trinetra_processing_history
BEGIN SELECT RAISE(ABORT, 'processing history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_processing_history_no_delete BEFORE DELETE ON trinetra_processing_history
BEGIN SELECT RAISE(ABORT, 'processing history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_records_immutable BEFORE UPDATE ON trinetra_records
BEGIN SELECT RAISE(ABORT, 'normalized records are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_records_no_delete BEFORE DELETE ON trinetra_records
BEGIN SELECT RAISE(ABORT, 'normalized records cannot be deleted'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_quarantine_immutable BEFORE UPDATE ON trinetra_quarantine
BEGIN SELECT RAISE(ABORT, 'quarantine entries are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_quarantine_no_delete BEFORE DELETE ON trinetra_quarantine
BEGIN SELECT RAISE(ABORT, 'quarantine entries are append-only'); END;

-- Chain of custody: entry_hash = SHA-256(prev_hash || canonical entry), one chain per case.
CREATE TABLE IF NOT EXISTS trinetra_custody_events (
    case_id TEXT NOT NULL,
    case_seq INTEGER NOT NULL,
    recorded_at TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    evidence_id TEXT,
    category TEXT NOT NULL,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    detail TEXT NOT NULL,
    source_key TEXT NOT NULL UNIQUE,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL,
    PRIMARY KEY (case_id, case_seq)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_custody_evidence ON trinetra_custody_events(case_id, evidence_id);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_custody_events_immutable BEFORE UPDATE ON trinetra_custody_events
BEGIN SELECT RAISE(ABORT, 'custody events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_custody_events_no_delete BEFORE DELETE ON trinetra_custody_events
BEGIN SELECT RAISE(ABORT, 'custody events are append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_custody_checkpoints (
    checkpoint_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    case_seq INTEGER NOT NULL,
    head_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    key_id TEXT,
    algorithm TEXT NOT NULL,
    signature TEXT
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_custody_checkpoints_immutable BEFORE UPDATE ON trinetra_custody_checkpoints
BEGIN SELECT RAISE(ABORT, 'custody checkpoints are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_custody_checkpoints_no_delete BEFORE DELETE ON trinetra_custody_checkpoints
BEGIN SELECT RAISE(ABORT, 'custody checkpoints are append-only'); END;

-- Progress of the import of upstream sources into the custody log (one row per source).
CREATE TABLE IF NOT EXISTS trinetra_custody_sync (
    source TEXT PRIMARY KEY,
    position INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS trinetra_integrity_checks (
    check_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    checked_by TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('VERIFIED', 'FAILED')),
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_integrity_checks ON trinetra_integrity_checks(case_id, evidence_id, checked_at);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_integrity_checks_immutable BEFORE UPDATE ON trinetra_integrity_checks
BEGIN SELECT RAISE(ABORT, 'integrity checks are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_integrity_checks_no_delete BEFORE DELETE ON trinetra_integrity_checks
BEGIN SELECT RAISE(ABORT, 'integrity checks are append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_findings_reports (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    workflow_id TEXT,
    output TEXT NOT NULL,
    output_sha256 TEXT NOT NULL,
    PRIMARY KEY (case_id, version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_findings_reports_immutable BEFORE UPDATE ON trinetra_findings_reports
BEGIN SELECT RAISE(ABORT, 'findings reports are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_findings_reports_no_delete BEFORE DELETE ON trinetra_findings_reports
BEGIN SELECT RAISE(ABORT, 'findings reports are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_retention_policies (
    policy_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    content TEXT NOT NULL,
    PRIMARY KEY (policy_id, version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_retention_policies_immutable BEFORE UPDATE ON trinetra_retention_policies
BEGIN SELECT RAISE(ABORT, 'retention policy versions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_retention_policies_no_delete BEFORE DELETE ON trinetra_retention_policies
BEGIN SELECT RAISE(ABORT, 'retention policy versions are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_legal_hold_events (
    event_id TEXT PRIMARY KEY,
    hold_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('PLACED', 'RELEASED')),
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    scope TEXT NOT NULL,
    reason TEXT NOT NULL,
    authority_reference TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_legal_holds ON trinetra_legal_hold_events(case_id, hold_id);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_legal_hold_events_immutable BEFORE UPDATE ON trinetra_legal_hold_events
BEGIN SELECT RAISE(ABORT, 'legal hold events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_legal_hold_events_no_delete BEFORE DELETE ON trinetra_legal_hold_events
BEGIN SELECT RAISE(ABORT, 'legal hold events are append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_disposition_events (
    event_id TEXT PRIMARY KEY,
    disposition_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('REQUESTED', 'APPROVED', 'REFUSED')),
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_dispositions ON trinetra_disposition_events(case_id, disposition_id);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_disposition_events_immutable BEFORE UPDATE ON trinetra_disposition_events
BEGIN SELECT RAISE(ABORT, 'disposition events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_disposition_events_no_delete BEFORE DELETE ON trinetra_disposition_events
BEGIN SELECT RAISE(ABORT, 'disposition events are append-only'); END;
