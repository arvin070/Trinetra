-- TRINETRA M05 Entity Resolution Agent: queryable entity store, review actions and execution history.
-- Non-destructive: trinetra_er_runs (immutable JSON of every run) and trinetra_er_operations
-- (MERGE/SPLIT/UNDO) from migration 003 are unchanged and remain the authoritative record.
-- The materialized tables below index each run for case-scoped lookups; retention may prune
-- the materialized rows of old versions, never the run JSON or any decision history.

CREATE TABLE IF NOT EXISTS trinetra_er_entities (
    case_id TEXT NOT NULL,
    run_version INTEGER NOT NULL,
    entity_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    display TEXT NOT NULL,            -- canonical name or canonical identifier value
    display_key TEXT NOT NULL,        -- folded form for search
    resolution_status TEXT NOT NULL,
    verification_status TEXT NOT NULL,
    entity_version INTEGER NOT NULL,
    mentions INTEGER NOT NULL,
    first_seen TEXT,
    last_seen TEXT,
    created_in_run INTEGER,
    modified_in_run INTEGER,
    profile TEXT NOT NULL,            -- full profile JSON
    PRIMARY KEY (case_id, run_version, entity_id)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_er_entities_type ON trinetra_er_entities(case_id, run_version, entity_type);
CREATE INDEX IF NOT EXISTS ix_trinetra_er_entities_key ON trinetra_er_entities(case_id, run_version, display_key);
CREATE INDEX IF NOT EXISTS ix_trinetra_er_entities_id ON trinetra_er_entities(case_id, entity_id, run_version);

CREATE TABLE IF NOT EXISTS trinetra_er_entity_evidence (
    case_id TEXT NOT NULL,
    run_version INTEGER NOT NULL,
    entity_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    row_sha256 TEXT NOT NULL,
    field TEXT,
    role TEXT,
    member TEXT NOT NULL,             -- mention id or identifier unit that carries the reference
    observed_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_trinetra_er_evidence_entity ON trinetra_er_entity_evidence(case_id, run_version, entity_id);
CREATE INDEX IF NOT EXISTS ix_trinetra_er_evidence_record ON trinetra_er_entity_evidence(case_id, record_id);

CREATE TABLE IF NOT EXISTS trinetra_er_candidates (
    case_id TEXT NOT NULL,
    run_version INTEGER NOT NULL,
    pair_key TEXT NOT NULL,
    unit_a TEXT NOT NULL,
    unit_b TEXT NOT NULL,
    entity_a TEXT NOT NULL,
    entity_b TEXT NOT NULL,
    outcome TEXT NOT NULL,
    rule TEXT NOT NULL,
    match_weight REAL NOT NULL,
    model_posterior REAL NOT NULL,
    calibrated_probability REAL,
    feature_digest TEXT NOT NULL,
    decision TEXT NOT NULL,           -- full decision JSON (features, keys, explanation, evidence refs)
    PRIMARY KEY (case_id, run_version, pair_key)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_er_candidates_outcome ON trinetra_er_candidates(case_id, run_version, outcome);

CREATE TABLE IF NOT EXISTS trinetra_er_lineage (
    case_id TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    run_version INTEGER NOT NULL,
    entity_version INTEGER NOT NULL,
    change TEXT NOT NULL,             -- CREATED, UPDATED, MERGED, SPLIT_OR_RENAMED, UNCHANGED, RETIRED
    predecessors TEXT NOT NULL,
    content_digest TEXT NOT NULL,
    PRIMARY KEY (case_id, entity_id, run_version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_er_lineage_append_only
BEFORE UPDATE ON trinetra_er_lineage
BEGIN SELECT RAISE(ABORT, 'entity lineage is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_er_lineage_no_delete
BEFORE DELETE ON trinetra_er_lineage
BEGIN SELECT RAISE(ABORT, 'entity lineage is append-only'); END;

-- Investigator review actions other than MERGE/SPLIT/UNDO (which stay in trinetra_er_operations).
CREATE TABLE IF NOT EXISTS trinetra_er_review_actions (
    action_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('ACCEPT', 'REJECT', 'REQUEST_EVIDENCE', 'CORRECT_ATTRIBUTE', 'DISPUTE')),
    entity_ids TEXT NOT NULL,
    payload TEXT NOT NULL,
    supporting_evidence TEXT NOT NULL,
    reason TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    at TEXT NOT NULL,
    previous_run_version INTEGER NOT NULL,
    review_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_trinetra_er_review_actions ON trinetra_er_review_actions(case_id, at);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_er_review_actions_append_only
BEFORE UPDATE ON trinetra_er_review_actions
BEGIN SELECT RAISE(ABORT, 'review actions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_er_review_actions_no_delete
BEFORE DELETE ON trinetra_er_review_actions
BEGIN SELECT RAISE(ABORT, 'review actions are append-only'); END;

-- Which run version first applied a review action or operation (previous -> updated version).
CREATE TABLE IF NOT EXISTS trinetra_er_action_applications (
    case_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    applied_in_run_version INTEGER NOT NULL,
    PRIMARY KEY (case_id, action_id)
);

CREATE TABLE IF NOT EXISTS trinetra_er_review_tasks (
    case_id TEXT NOT NULL,
    review_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    entity_ids TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('OPEN', 'RESOLVED', 'REOPENED', 'OBSOLETE')),
    opened_in_run INTEGER NOT NULL,
    updated_in_run INTEGER NOT NULL,
    feature_digest TEXT,
    resolved_by TEXT,
    detail TEXT NOT NULL,
    PRIMARY KEY (case_id, review_id)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_er_review_tasks_status ON trinetra_er_review_tasks(case_id, status);

CREATE TABLE IF NOT EXISTS trinetra_er_executions (
    execution_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    run_version INTEGER,
    mode TEXT NOT NULL,               -- FULL, INCREMENTAL
    status TEXT NOT NULL,             -- COMPLETED, UNCHANGED, FAILED, CANCELLED
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    workflow_id TEXT,
    records INTEGER NOT NULL,
    mentions INTEGER NOT NULL,
    rescored_pairs INTEGER NOT NULL,
    reused_pairs INTEGER NOT NULL,
    seconds REAL NOT NULL,
    peak_memory_bytes INTEGER,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_er_executions ON trinetra_er_executions(case_id, started_at);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_er_executions_append_only
BEFORE UPDATE ON trinetra_er_executions
BEGIN SELECT RAISE(ABORT, 'execution history is append-only'); END;
