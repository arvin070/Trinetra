-- TRINETRA universal evidence ingestion (M01/M16). Original bytes are immutable.
CREATE TABLE IF NOT EXISTS trinetra_evidence (
    evidence_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    detected_format TEXT NOT NULL,
    declared_domain TEXT,
    detected_domain TEXT,
    mapping_confidence REAL,
    status TEXT NOT NULL,
    grant_id TEXT NOT NULL,
    evidence_basis TEXT NOT NULL,
    received_by TEXT NOT NULL,
    received_at TEXT NOT NULL,
    options TEXT NOT NULL,
    raw BLOB NOT NULL,
    UNIQUE(case_id, source_sha256)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_evidence_case ON trinetra_evidence(case_id);

CREATE TRIGGER IF NOT EXISTS trg_trinetra_evidence_immutable
BEFORE UPDATE OF raw, source_sha256, case_id, size_bytes ON trinetra_evidence
BEGIN
    SELECT RAISE(ABORT, 'original evidence is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_trinetra_evidence_no_delete
BEFORE DELETE ON trinetra_evidence
BEGIN
    SELECT RAISE(ABORT, 'original evidence cannot be deleted');
END;

CREATE TABLE IF NOT EXISTS trinetra_ingestion_jobs (
    job_id TEXT PRIMARY KEY,
    evidence_id TEXT NOT NULL REFERENCES trinetra_evidence(evidence_id),
    case_id TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    records_seen INTEGER NOT NULL DEFAULT 0,
    records_accepted INTEGER NOT NULL DEFAULT 0,
    records_rejected INTEGER NOT NULL DEFAULT 0,
    records_duplicate INTEGER NOT NULL DEFAULT 0,
    report TEXT,
    error_summary TEXT
);
CREATE INDEX IF NOT EXISTS ix_trinetra_jobs_case ON trinetra_ingestion_jobs(case_id);

CREATE TABLE IF NOT EXISTS trinetra_records (
    record_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL REFERENCES trinetra_evidence(evidence_id),
    record_index INTEGER NOT NULL,
    domain TEXT NOT NULL,
    occurred_at TEXT,
    row_sha256 TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    duplicate_of TEXT,
    record TEXT NOT NULL,
    UNIQUE(evidence_id, record_index)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_records_case ON trinetra_records(case_id, occurred_at);
CREATE INDEX IF NOT EXISTS ix_trinetra_records_content ON trinetra_records(case_id, content_hash);

CREATE TABLE IF NOT EXISTS trinetra_quarantine (
    quarantine_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL REFERENCES trinetra_evidence(evidence_id),
    scope TEXT NOT NULL,
    pointer TEXT,
    reason_code TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_quarantine_case ON trinetra_quarantine(case_id, evidence_id);

CREATE TABLE IF NOT EXISTS trinetra_processing_history (
    evidence_id TEXT NOT NULL REFERENCES trinetra_evidence(evidence_id),
    sequence INTEGER NOT NULL,
    case_id TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL,
    PRIMARY KEY(evidence_id, sequence)
);
