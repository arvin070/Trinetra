-- TRINETRA M09 Timeline Reconstruction Agent.
-- Timeline versions and their events are immutable; earlier versions stay queryable (revision history).

CREATE TABLE IF NOT EXISTS trinetra_timeline_runs (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    parent_version INTEGER,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    timeline_version TEXT NOT NULL,
    er_run_version INTEGER,
    input_digest TEXT NOT NULL,
    output TEXT NOT NULL,
    output_sha256 TEXT NOT NULL,
    PRIMARY KEY (case_id, version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_timeline_runs_immutable
BEFORE UPDATE ON trinetra_timeline_runs
BEGIN SELECT RAISE(ABORT, 'timeline versions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_timeline_runs_no_delete
BEFORE DELETE ON trinetra_timeline_runs
BEGIN SELECT RAISE(ABORT, 'timeline versions are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_timeline_events (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    start_utc TEXT NOT NULL,
    earliest_utc TEXT NOT NULL,
    latest_utc TEXT NOT NULL,
    domain TEXT NOT NULL,
    event_type TEXT NOT NULL,
    certainty TEXT NOT NULL,
    actor TEXT,
    event TEXT NOT NULL,
    PRIMARY KEY (case_id, version, event_id)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_timeline_events_time ON trinetra_timeline_events(case_id, version, start_utc);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_timeline_events_immutable
BEFORE UPDATE ON trinetra_timeline_events
BEGIN SELECT RAISE(ABORT, 'timeline events are immutable per version'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_timeline_events_no_delete
BEFORE DELETE ON trinetra_timeline_events
BEGIN SELECT RAISE(ABORT, 'timeline events are immutable per version'); END;

CREATE TABLE IF NOT EXISTS trinetra_timeline_event_entities (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    entity_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    role TEXT NOT NULL,
    PRIMARY KEY (case_id, version, entity_id, event_id, role)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_timeline_event_entities_immutable
BEFORE UPDATE ON trinetra_timeline_event_entities
BEGIN SELECT RAISE(ABORT, 'timeline entity links are immutable per version'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_timeline_event_entities_no_delete
BEFORE DELETE ON trinetra_timeline_event_entities
BEGIN SELECT RAISE(ABORT, 'timeline entity links are immutable per version'); END;
