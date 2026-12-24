-- TRINETRA M08 Anomaly Detection Agent.
-- Runs and per-version anomalies are immutable; the model registry is insert-only; investigator
-- reviews are append-only (the current decision is the latest row), so every decision stays auditable.

CREATE TABLE IF NOT EXISTS trinetra_anomaly_runs (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    anomaly_version TEXT NOT NULL,
    er_run_version INTEGER NOT NULL,
    graph_version INTEGER,
    behaviour_version INTEGER,
    input_digest TEXT NOT NULL,
    output TEXT NOT NULL,
    output_sha256 TEXT NOT NULL,
    PRIMARY KEY (case_id, version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_anomaly_runs_immutable
BEFORE UPDATE ON trinetra_anomaly_runs
BEGIN SELECT RAISE(ABORT, 'anomaly runs are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_anomaly_runs_no_delete
BEFORE DELETE ON trinetra_anomaly_runs
BEGIN SELECT RAISE(ABORT, 'anomaly runs are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_anomalies (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    anomaly_id TEXT NOT NULL,
    detector TEXT NOT NULL,
    level TEXT NOT NULL,
    domain TEXT NOT NULL,
    entity_id TEXT,
    status TEXT NOT NULL,
    severity_ratio REAL NOT NULL,
    anomaly TEXT NOT NULL,
    PRIMARY KEY (case_id, version, anomaly_id)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_anomalies_detector ON trinetra_anomalies(case_id, version, detector);
CREATE INDEX IF NOT EXISTS ix_trinetra_anomalies_entity ON trinetra_anomalies(case_id, version, entity_id);
CREATE INDEX IF NOT EXISTS ix_trinetra_anomalies_id ON trinetra_anomalies(case_id, anomaly_id);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_anomalies_immutable
BEFORE UPDATE ON trinetra_anomalies
BEGIN SELECT RAISE(ABORT, 'anomalies are immutable per version'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_anomalies_no_delete
BEFORE DELETE ON trinetra_anomalies
BEGIN SELECT RAISE(ABORT, 'anomalies are immutable per version'); END;

CREATE TABLE IF NOT EXISTS trinetra_anomaly_models (
    model_id TEXT PRIMARY KEY,
    detector TEXT NOT NULL,
    detector_version TEXT NOT NULL,
    kind TEXT NOT NULL,
    config TEXT NOT NULL,
    training_scope TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_anomaly_models_immutable
BEFORE UPDATE ON trinetra_anomaly_models
BEGIN SELECT RAISE(ABORT, 'model records are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_anomaly_models_no_delete
BEFORE DELETE ON trinetra_anomaly_models
BEGIN SELECT RAISE(ABORT, 'model records are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_anomaly_reviews (
    review_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    anomaly_id TEXT NOT NULL,
    detector TEXT NOT NULL,
    anomaly_version INTEGER NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('ACCEPTED', 'REJECTED_FALSE_POSITIVE', 'NEEDS_MORE_REVIEW')),
    reason TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_anomaly_reviews ON trinetra_anomaly_reviews(case_id, anomaly_id, created_at);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_anomaly_reviews_append_only
BEFORE UPDATE ON trinetra_anomaly_reviews
BEGIN SELECT RAISE(ABORT, 'anomaly reviews are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_anomaly_reviews_no_delete
BEFORE DELETE ON trinetra_anomaly_reviews
BEGIN SELECT RAISE(ABORT, 'anomaly reviews are append-only'); END;
