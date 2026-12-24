-- TRINETRA M04 Multi-AI Agent Orchestration Engine.
-- Workflows and tasks hold mutable execution state; everything that records
-- what happened (results, history, events, context snapshots, approvals and
-- decisions) is append-only, and history/events are hash-chained.

CREATE TABLE IF NOT EXISTS trinetra_agent_controls (
    control_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('ENABLE', 'DISABLE', 'CONFIGURE')),
    config TEXT,
    reason TEXT NOT NULL,
    actor TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_agent_controls ON trinetra_agent_controls(agent_id, at);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_agent_controls_append_only
BEFORE UPDATE ON trinetra_agent_controls
BEGIN SELECT RAISE(ABORT, 'agent controls are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_agent_controls_no_delete
BEFORE DELETE ON trinetra_agent_controls
BEGIN SELECT RAISE(ABORT, 'agent controls are append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_workflows (
    workflow_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    name TEXT NOT NULL,
    definition TEXT NOT NULL,
    definition_sha256 TEXT NOT NULL,
    objective TEXT NOT NULL,
    parameters TEXT NOT NULL,
    priority INTEGER NOT NULL,
    requested_by TEXT NOT NULL,
    idempotency_key TEXT,
    status TEXT NOT NULL,
    outcome TEXT,
    status_reason TEXT,
    progress REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT,
    deadline_at TEXT NOT NULL,
    summary TEXT,
    UNIQUE(case_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_workflows_case ON trinetra_workflows(case_id, created_at);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_workflows_fixed_columns
BEFORE UPDATE OF workflow_id, case_id, name, definition, definition_sha256, objective, parameters, requested_by,
                 idempotency_key, created_at ON trinetra_workflows
BEGIN SELECT RAISE(ABORT, 'workflow request fields are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_workflows_no_delete
BEFORE DELETE ON trinetra_workflows
BEGIN SELECT RAISE(ABORT, 'workflows are retained'); END;

CREATE TABLE IF NOT EXISTS trinetra_tasks (
    task_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL REFERENCES trinetra_workflows(workflow_id),
    case_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    capability TEXT NOT NULL,
    agent_id TEXT,
    agent_version TEXT,
    state TEXT NOT NULL,
    state_reason TEXT,
    required INTEGER NOT NULL,
    priority INTEGER NOT NULL,
    depends_on TEXT NOT NULL,
    parameters TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL,
    timeout_seconds REAL NOT NULL,
    approval_kind TEXT,
    approval_id TEXT,
    result_id TEXT,
    progress REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    next_attempt_at TEXT,
    UNIQUE(workflow_id, step_id)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_tasks_state ON trinetra_tasks(state);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_tasks_fixed_columns
BEFORE UPDATE OF task_id, workflow_id, case_id, step_id, kind, capability, depends_on ON trinetra_tasks
BEGIN SELECT RAISE(ABORT, 'task identity is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_tasks_no_delete
BEFORE DELETE ON trinetra_tasks
BEGIN SELECT RAISE(ABORT, 'tasks are retained'); END;

CREATE TABLE IF NOT EXISTS trinetra_task_results (
    result_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES trinetra_tasks(task_id),
    workflow_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    output TEXT NOT NULL,
    output_sha256 TEXT NOT NULL,
    UNIQUE(task_id, attempt)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_task_results_immutable
BEFORE UPDATE ON trinetra_task_results
BEGIN SELECT RAISE(ABORT, 'task results are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_task_results_no_delete
BEFORE DELETE ON trinetra_task_results
BEGIN SELECT RAISE(ABORT, 'task results are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_workflow_history (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    kind TEXT NOT NULL,
    task_id TEXT,
    state TEXT,
    detail TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_workflow_history ON trinetra_workflow_history(workflow_id, seq);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_workflow_history_append_only
BEFORE UPDATE ON trinetra_workflow_history
BEGIN SELECT RAISE(ABORT, 'workflow history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_workflow_history_no_delete
BEFORE DELETE ON trinetra_workflow_history
BEGIN SELECT RAISE(ABORT, 'workflow history is append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    case_id TEXT NOT NULL,
    workflow_id TEXT,
    event_type TEXT NOT NULL,
    source_agent TEXT NOT NULL,
    created_at TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    dedup_key TEXT NOT NULL,
    evidence_refs TEXT NOT NULL,
    payload TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    event_hash TEXT NOT NULL,
    UNIQUE(case_id, dedup_key)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_events_case ON trinetra_events(case_id, seq);
CREATE INDEX IF NOT EXISTS ix_trinetra_events_workflow ON trinetra_events(workflow_id, seq);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_events_append_only
BEFORE UPDATE ON trinetra_events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_events_no_delete
BEFORE DELETE ON trinetra_events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_context_snapshots (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    author TEXT NOT NULL,
    reason TEXT NOT NULL,
    workflow_id TEXT,
    content TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    prev_sha256 TEXT NOT NULL,
    retain_until TEXT NOT NULL,
    PRIMARY KEY (case_id, version)
);
-- Snapshots are never edited. Deletion is reserved for the retention policy,
-- which always keeps the latest snapshot and audits every pruning.
CREATE TRIGGER IF NOT EXISTS trg_trinetra_context_snapshots_immutable
BEFORE UPDATE ON trinetra_context_snapshots
BEGIN SELECT RAISE(ABORT, 'context snapshots are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_approvals (
    approval_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    workflow_id TEXT,
    task_id TEXT,
    kind TEXT NOT NULL,
    blocking INTEGER NOT NULL,
    subject TEXT NOT NULL,
    subject_sha256 TEXT NOT NULL,
    reason TEXT NOT NULL,
    evidence_refs TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    UNIQUE(case_id, kind, subject_sha256, task_id)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_approvals_case ON trinetra_approvals(case_id, requested_at);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_approvals_immutable
BEFORE UPDATE ON trinetra_approvals
BEGIN SELECT RAISE(ABORT, 'approval requests are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_approvals_no_delete
BEFORE DELETE ON trinetra_approvals
BEGIN SELECT RAISE(ABORT, 'approval requests are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_approval_decisions (
    approval_id TEXT PRIMARY KEY REFERENCES trinetra_approvals(approval_id),
    decision TEXT NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED')),
    comment TEXT NOT NULL,
    decided_by TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    action_result TEXT
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_approval_decisions_immutable
BEFORE UPDATE ON trinetra_approval_decisions
BEGIN SELECT RAISE(ABORT, 'approval decisions are final'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_approval_decisions_no_delete
BEFORE DELETE ON trinetra_approval_decisions
BEGIN SELECT RAISE(ABORT, 'approval decisions are final'); END;
