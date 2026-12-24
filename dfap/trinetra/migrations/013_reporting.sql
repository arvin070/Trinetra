-- TRINETRA M12 Forensic Reporting Agent.
-- Report versions, templates, the hash-chained review history, investigator observations and export records
-- are append-only; only a report's status pointer (status, current_version, updated_at) changes.

CREATE TABLE IF NOT EXISTS trinetra_report_templates (
    template_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    content TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (template_id, version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_report_templates_immutable BEFORE UPDATE ON trinetra_report_templates
BEGIN SELECT RAISE(ABORT, 'report template versions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_report_templates_no_delete BEFORE DELETE ON trinetra_report_templates
BEGIN SELECT RAISE(ABORT, 'report template versions are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_reports (
    report_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    report_number TEXT NOT NULL UNIQUE,
    report_type TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    workflow_id TEXT,
    task_id TEXT,
    status TEXT NOT NULL,
    current_version INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_reports_case ON trinetra_reports(case_id, status);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_reports_identity BEFORE UPDATE ON trinetra_reports
WHEN NEW.report_id IS NOT OLD.report_id OR NEW.case_id IS NOT OLD.case_id
  OR NEW.report_number IS NOT OLD.report_number OR NEW.created_by IS NOT OLD.created_by
  OR NEW.created_at IS NOT OLD.created_at OR NEW.report_type IS NOT OLD.report_type
  OR NEW.workflow_id IS NOT OLD.workflow_id OR NEW.task_id IS NOT OLD.task_id
BEGIN SELECT RAISE(ABORT, 'report identity is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_reports_final BEFORE UPDATE ON trinetra_reports
WHEN OLD.status = 'FINALIZED'
BEGIN SELECT RAISE(ABORT, 'a finalized report cannot change'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_reports_no_delete BEFORE DELETE ON trinetra_reports
BEGIN SELECT RAISE(ABORT, 'reports are never deleted'); END;

CREATE TABLE IF NOT EXISTS trinetra_report_versions (
    report_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    reason TEXT NOT NULL,
    content TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (report_id, version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_report_versions_immutable BEFORE UPDATE ON trinetra_report_versions
BEGIN SELECT RAISE(ABORT, 'report versions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_report_versions_no_delete BEFORE DELETE ON trinetra_report_versions
BEGIN SELECT RAISE(ABORT, 'report versions are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_report_history (
    report_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    case_id TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT NOT NULL,
    report_version INTEGER NOT NULL,
    payload TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL,
    PRIMARY KEY (report_id, seq)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_report_history_immutable BEFORE UPDATE ON trinetra_report_history
BEGIN SELECT RAISE(ABORT, 'report history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_report_history_no_delete BEFORE DELETE ON trinetra_report_history
BEGIN SELECT RAISE(ABORT, 'report history is append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_report_exports (
    export_id TEXT PRIMARY KEY,
    report_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    report_version INTEGER NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    format TEXT NOT NULL,
    redaction TEXT NOT NULL,
    state TEXT NOT NULL,
    document_sha256 TEXT NOT NULL,
    file_sha256 TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_report_exports_immutable BEFORE UPDATE ON trinetra_report_exports
BEGIN SELECT RAISE(ABORT, 'report export records are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_report_exports_no_delete BEFORE DELETE ON trinetra_report_exports
BEGIN SELECT RAISE(ABORT, 'report export records are append-only'); END;
