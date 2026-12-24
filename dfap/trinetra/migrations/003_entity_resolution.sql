-- TRINETRA Entity Resolution Agent: versioned runs and reversible investigator operations.
CREATE TABLE IF NOT EXISTS trinetra_er_runs (
    run_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    er_version TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    operations_digest TEXT NOT NULL,
    output TEXT NOT NULL,
    output_sha256 TEXT NOT NULL,
    UNIQUE(case_id, version)
);

CREATE TRIGGER IF NOT EXISTS trg_trinetra_er_runs_immutable
BEFORE UPDATE ON trinetra_er_runs
BEGIN
    SELECT RAISE(ABORT, 'entity resolution runs are immutable; create a new version');
END;

CREATE TABLE IF NOT EXISTS trinetra_er_operations (
    operation_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('MERGE', 'SPLIT', 'UNDO')),
    payload TEXT NOT NULL,
    target_operation_id TEXT,
    reason TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    at TEXT NOT NULL,
    based_on_run_version INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_er_operations ON trinetra_er_operations(case_id, at);

CREATE TRIGGER IF NOT EXISTS trg_trinetra_er_operations_append_only
BEFORE UPDATE ON trinetra_er_operations
BEGIN
    SELECT RAISE(ABORT, 'entity operations are append-only; use UNDO');
END;

CREATE TRIGGER IF NOT EXISTS trg_trinetra_er_operations_no_delete
BEFORE DELETE ON trinetra_er_operations
BEGIN
    SELECT RAISE(ABORT, 'entity operations are append-only; use UNDO');
END;
