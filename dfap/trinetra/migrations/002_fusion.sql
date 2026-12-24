-- TRINETRA Digital Footprint Fusion Agent: versioned runs and append-only reviews.
CREATE TABLE IF NOT EXISTS trinetra_fusion_runs (
    run_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    fusion_version TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    review_digest TEXT NOT NULL,
    output TEXT NOT NULL,
    output_sha256 TEXT NOT NULL,
    delta TEXT NOT NULL,
    UNIQUE(case_id, version)
);

CREATE TRIGGER IF NOT EXISTS trg_trinetra_fusion_runs_immutable
BEFORE UPDATE ON trinetra_fusion_runs
BEGIN
    SELECT RAISE(ABORT, 'fusion runs are immutable; create a new version');
END;

CREATE TABLE IF NOT EXISTS trinetra_fusion_reviews (
    review_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('ACCEPT', 'REJECT')),
    reason TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    at TEXT NOT NULL,
    reviewed_run_version INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_fusion_reviews ON trinetra_fusion_reviews(case_id, correlation_id, at);

CREATE TRIGGER IF NOT EXISTS trg_trinetra_fusion_reviews_append_only
BEFORE UPDATE ON trinetra_fusion_reviews
BEGIN
    SELECT RAISE(ABORT, 'reviews are append-only');
END;
