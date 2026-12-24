-- TRINETRA M06 Link Analysis Agent and Knowledge Graph.
-- Graph versions are immutable; nodes and edges are stored per version with case-scoped indexes;
-- edge history and query audit are append-only. Neo4j was evaluated and not introduced
-- (docs/architecture/KNOWLEDGE_GRAPH.md §5).

CREATE TABLE IF NOT EXISTS trinetra_graph_versions (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    graph_version TEXT NOT NULL,
    er_run_version INTEGER,
    fusion_run_version INTEGER,
    input_digest TEXT NOT NULL,
    nodes INTEGER NOT NULL,
    edges INTEGER NOT NULL,
    stats TEXT NOT NULL,
    delta TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (case_id, version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_graph_versions_immutable
BEFORE UPDATE ON trinetra_graph_versions
BEGIN SELECT RAISE(ABORT, 'graph versions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_graph_versions_no_delete
BEFORE DELETE ON trinetra_graph_versions
BEGIN SELECT RAISE(ABORT, 'graph versions are immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_graph_nodes (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    node_id TEXT NOT NULL,
    node_type TEXT NOT NULL,
    label TEXT NOT NULL,
    label_key TEXT NOT NULL,
    node TEXT NOT NULL,
    PRIMARY KEY (case_id, version, node_id)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_graph_nodes_type ON trinetra_graph_nodes(case_id, version, node_type);
CREATE INDEX IF NOT EXISTS ix_trinetra_graph_nodes_label ON trinetra_graph_nodes(case_id, version, label_key);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_graph_nodes_immutable
BEFORE UPDATE ON trinetra_graph_nodes
BEGIN SELECT RAISE(ABORT, 'graph nodes are immutable per version'); END;

CREATE TABLE IF NOT EXISTS trinetra_graph_edges (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    edge_id TEXT NOT NULL,
    edge_type TEXT NOT NULL,
    source TEXT NOT NULL,
    target TEXT NOT NULL,
    status TEXT NOT NULL,
    first_seen TEXT,
    last_seen TEXT,
    evidence_count INTEGER NOT NULL,
    edge TEXT NOT NULL,
    PRIMARY KEY (case_id, version, edge_id)
);
CREATE INDEX IF NOT EXISTS ix_trinetra_graph_edges_source ON trinetra_graph_edges(case_id, version, source);
CREATE INDEX IF NOT EXISTS ix_trinetra_graph_edges_target ON trinetra_graph_edges(case_id, version, target);
CREATE INDEX IF NOT EXISTS ix_trinetra_graph_edges_type ON trinetra_graph_edges(case_id, version, edge_type, status);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_graph_edges_immutable
BEFORE UPDATE ON trinetra_graph_edges
BEGIN SELECT RAISE(ABORT, 'graph edges are immutable per version'); END;

CREATE TABLE IF NOT EXISTS trinetra_graph_edge_history (
    case_id TEXT NOT NULL,
    edge_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    change TEXT NOT NULL CHECK (change IN ('ADDED', 'REMOVED', 'CHANGED')),
    status TEXT,
    PRIMARY KEY (case_id, edge_id, version)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_graph_edge_history_append_only
BEFORE UPDATE ON trinetra_graph_edge_history
BEGIN SELECT RAISE(ABORT, 'edge history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_graph_edge_history_no_delete
BEFORE DELETE ON trinetra_graph_edge_history
BEGIN SELECT RAISE(ABORT, 'edge history is append-only'); END;

CREATE TABLE IF NOT EXISTS trinetra_graph_query_audit (
    query_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    version INTEGER,
    actor TEXT NOT NULL,
    kind TEXT NOT NULL,
    parameters TEXT NOT NULL,
    result_count INTEGER NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trinetra_graph_query_audit ON trinetra_graph_query_audit(case_id, at);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_graph_query_audit_append_only
BEFORE UPDATE ON trinetra_graph_query_audit
BEGIN SELECT RAISE(ABORT, 'query audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_graph_query_audit_no_delete
BEFORE DELETE ON trinetra_graph_query_audit
BEGIN SELECT RAISE(ABORT, 'query audit is append-only'); END;
