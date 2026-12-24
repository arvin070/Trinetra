-- TRINETRA M07 Behaviour Analysis Agent: immutable versioned runs, feature cells and findings.

CREATE TABLE IF NOT EXISTS trinetra_behaviour_runs (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    behaviour_version TEXT NOT NULL,
    er_run_version INTEGER NOT NULL,
    graph_version INTEGER,
    input_digest TEXT NOT NULL,
    output TEXT NOT NULL,
    output_sha256 TEXT NOT NULL,
    PRIMARY KEY (case_id, version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_behaviour_runs_immutable
BEFORE UPDATE ON trinetra_behaviour_runs
BEGIN SELECT RAISE(ABORT, 'behaviour runs are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_behaviour_runs_no_delete
BEFORE DELETE ON trinetra_behaviour_runs
BEGIN SELECT RAISE(ABORT, 'behaviour runs are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_behaviour_features (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    entity_id TEXT NOT NULL,
    feature TEXT NOT NULL,
    interval_key TEXT NOT NULL,
    value REAL NOT NULL,
    observations INTEGER NOT NULL,
    record_ids TEXT NOT NULL,
    PRIMARY KEY (case_id, version, entity_id, feature, interval_key)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_behaviour_features_feature
    ON trinetra_behaviour_features(case_id, version, feature);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_behaviour_features_immutable
BEFORE UPDATE ON trinetra_behaviour_features
BEGIN SELECT RAISE(ABORT, 'behaviour features are immutable per version'); END;

CREATE TABLE IF NOT EXISTS trinetra_behaviour_findings (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    finding_id TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    finding TEXT NOT NULL,
    PRIMARY KEY (case_id, version, finding_id)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_behaviour_findings_entity ON trinetra_behaviour_findings(case_id, version, entity_id);
CREATE INDEX IF NOT EXISTS ix_trinetra_behaviour_findings_kind ON trinetra_behaviour_findings(case_id, version, kind);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_behaviour_findings_immutable
BEFORE UPDATE ON trinetra_behaviour_findings
BEGIN SELECT RAISE(ABORT, 'behaviour findings are immutable per version'); END;
