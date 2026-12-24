-- TRINETRA M10 Legal Data Request Agent (LDRA).
-- Requests are prepared and reviewed here; TRINETRA never sends one. Versions, approvals, comments,
-- responses and the hash-chained history are append-only; only a request's current status pointer changes.

CREATE TABLE IF NOT EXISTS trinetra_ldra_analyses (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    ldra_version TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    output TEXT NOT NULL,
    output_sha256 TEXT NOT NULL,
    PRIMARY KEY (case_id, version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_analyses_immutable BEFORE UPDATE ON trinetra_ldra_analyses
BEGIN SELECT RAISE(ABORT, 'gap analyses are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_analyses_no_delete BEFORE DELETE ON trinetra_ldra_analyses
BEGIN SELECT RAISE(ABORT, 'gap analyses are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_ldra_templates (
    template_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    content TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (template_id, version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_templates_immutable BEFORE UPDATE ON trinetra_ldra_templates
BEGIN SELECT RAISE(ABORT, 'template versions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_templates_no_delete BEFORE DELETE ON trinetra_ldra_templates
BEGIN SELECT RAISE(ABORT, 'template versions are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_ldra_template_reviews (
    review_id TEXT PRIMARY KEY,
    template_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    decision TEXT NOT NULL,
    reference TEXT NOT NULL,
    note TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_template_reviews_immutable BEFORE UPDATE ON trinetra_ldra_template_reviews
BEGIN SELECT RAISE(ABORT, 'template reviews are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_template_reviews_no_delete BEFORE DELETE ON trinetra_ldra_template_reviews
BEGIN SELECT RAISE(ABORT, 'template reviews are append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_ldra_requests (
    request_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    request_number TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    status TEXT NOT NULL,
    current_version INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_ldra_requests_case ON trinetra_ldra_requests(case_id, status);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_requests_identity BEFORE UPDATE ON trinetra_ldra_requests
WHEN NEW.request_id IS NOT OLD.request_id OR NEW.case_id IS NOT OLD.case_id
  OR NEW.request_number IS NOT OLD.request_number OR NEW.created_by IS NOT OLD.created_by
  OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'request identity is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_requests_no_delete BEFORE DELETE ON trinetra_ldra_requests
BEGIN SELECT RAISE(ABORT, 'requests are never deleted'); END;

CREATE TABLE IF NOT EXISTS trinetra_ldra_request_versions (
    request_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    content TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (request_id, version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_request_versions_immutable BEFORE UPDATE ON trinetra_ldra_request_versions
BEGIN SELECT RAISE(ABORT, 'request versions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_request_versions_no_delete BEFORE DELETE ON trinetra_ldra_request_versions
BEGIN SELECT RAISE(ABORT, 'request versions are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_ldra_approvals (
    approval_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    request_version INTEGER NOT NULL,
    content_sha256 TEXT NOT NULL,
    at TEXT NOT NULL,
    approver TEXT NOT NULL,
    approver_role TEXT NOT NULL,
    auth_fields TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_approvals_immutable BEFORE UPDATE ON trinetra_ldra_approvals
BEGIN SELECT RAISE(ABORT, 'approvals are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_approvals_no_delete BEFORE DELETE ON trinetra_ldra_approvals
BEGIN SELECT RAISE(ABORT, 'approvals are append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_ldra_comments (
    comment_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    at TEXT NOT NULL,
    author TEXT NOT NULL,
    kind TEXT NOT NULL,
    request_version INTEGER NOT NULL,
    text TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_comments_immutable BEFORE UPDATE ON trinetra_ldra_comments
BEGIN SELECT RAISE(ABORT, 'comments are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_comments_no_delete BEFORE DELETE ON trinetra_ldra_comments
BEGIN SELECT RAISE(ABORT, 'comments are append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_ldra_responses (
    response_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    imported_by TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    job_id TEXT,
    ingestion_status TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_responses_immutable BEFORE UPDATE ON trinetra_ldra_responses
BEGIN SELECT RAISE(ABORT, 'responses are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_responses_no_delete BEFORE DELETE ON trinetra_ldra_responses
BEGIN SELECT RAISE(ABORT, 'responses are append-only'); END;

-- Tamper-evident lifecycle history: entry_hash = SHA-256(prev_hash || canonical entry).
CREATE TABLE IF NOT EXISTS trinetra_ldra_history (
    request_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    case_id TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT NOT NULL,
    request_version INTEGER NOT NULL,
    payload TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL,
    PRIMARY KEY (request_id, seq)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_history_immutable BEFORE UPDATE ON trinetra_ldra_history
BEGIN SELECT RAISE(ABORT, 'request history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_ldra_history_no_delete BEFORE DELETE ON trinetra_ldra_history
BEGIN SELECT RAISE(ABORT, 'request history is append-only'); END;
