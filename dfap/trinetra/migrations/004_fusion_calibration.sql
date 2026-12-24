-- TRINETRA fusion calibration: case-scoped, append-only calibration decisions.
-- The latest row for a case is in force. A WITHDRAWN row returns the case to
-- uncalibrated belief without deleting the history.
CREATE TABLE IF NOT EXISTS trinetra_fusion_calibrations (
    calibration_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('FITTED', 'WITHDRAWN')),
    reason TEXT NOT NULL,
    fitted_on_run_version INTEGER,
    model TEXT,
    labels_sha256 TEXT
);
CREATE INDEX IF NOT EXISTS ix_trinetra_fusion_calibrations ON trinetra_fusion_calibrations(case_id, created_at);

CREATE TRIGGER IF NOT EXISTS trg_trinetra_fusion_calibrations_immutable
BEFORE UPDATE ON trinetra_fusion_calibrations
BEGIN
    SELECT RAISE(ABORT, 'calibration history is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_trinetra_fusion_calibrations_no_delete
BEFORE DELETE ON trinetra_fusion_calibrations
BEGIN
    SELECT RAISE(ABORT, 'calibration history is append-only');
END;
