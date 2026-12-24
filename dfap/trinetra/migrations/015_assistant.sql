-- TRINETRA M14 AI Investigation Assistant: case-scoped retrieval index, conversations and proposed actions.
-- Chunks are derived data (rebuilt from the case stores when their fingerprint changes) and always carry
-- the case id and the evidence references they were built from. Conversation messages are hash-chained;
-- retention purges message content but keeps the chain entry (content hash, timestamps) as a tombstone.

CREATE TABLE IF NOT EXISTS trinetra_assistant_index (
    case_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    built_at TEXT NOT NULL,
    chunks INTEGER NOT NULL,
    embedding_model TEXT
);

CREATE TABLE IF NOT EXISTS trinetra_assistant_chunks (
    case_id TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    index_version INTEGER NOT NULL,
    kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    capability TEXT,
    agent_id TEXT,
    status TEXT,
    classification TEXT NOT NULL CHECK (classification IN ('FACT', 'HYPOTHESIS', 'CONFLICT', 'GAP', 'STATUS')),
    occurred_at TEXT,
    text TEXT NOT NULL,
    text_sha256 TEXT NOT NULL,
    evidence_refs TEXT NOT NULL,
    tokens TEXT NOT NULL,
    meta TEXT NOT NULL,
    injection_flags TEXT NOT NULL,
    embedding TEXT,
    PRIMARY KEY (case_id, chunk_id)
);
CREATE INDEX IF NOT EXISTS idx_trinetra_assistant_chunks_kind ON trinetra_assistant_chunks (case_id, kind);

CREATE TABLE IF NOT EXISTS trinetra_assistant_conversations (
    conversation_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('OPEN', 'CLOSED', 'PURGED')),
    created_at TEXT NOT NULL,
    last_activity_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    focus TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_trinetra_assistant_conv_case ON trinetra_assistant_conversations (case_id, owner);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_assistant_conv_identity BEFORE UPDATE ON trinetra_assistant_conversations
WHEN NEW.case_id IS NOT OLD.case_id OR NEW.owner IS NOT OLD.owner OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'conversation identity is immutable'); END;

CREATE TABLE IF NOT EXISTS trinetra_assistant_messages (
    conversation_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    message_id TEXT NOT NULL UNIQUE,
    case_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('USER', 'ASSISTANT')),
    content TEXT,
    content_sha256 TEXT NOT NULL,
    previous_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    purged_at TEXT,
    PRIMARY KEY (conversation_id, seq)
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_assistant_msg_immutable BEFORE UPDATE ON trinetra_assistant_messages
WHEN NEW.conversation_id IS NOT OLD.conversation_id OR NEW.seq IS NOT OLD.seq OR NEW.case_id IS NOT OLD.case_id
  OR NEW.role IS NOT OLD.role OR NEW.content_sha256 IS NOT OLD.content_sha256 OR NEW.entry_hash IS NOT OLD.entry_hash
  OR NEW.previous_hash IS NOT OLD.previous_hash OR NEW.created_at IS NOT OLD.created_at
  OR (NEW.content IS NOT OLD.content AND NEW.content IS NOT NULL)
BEGIN SELECT RAISE(ABORT, 'assistant messages are append-only (content may only be purged)'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_assistant_msg_no_delete BEFORE DELETE ON trinetra_assistant_messages
BEGIN SELECT RAISE(ABORT, 'assistant messages are purged, never deleted'); END;

CREATE TABLE IF NOT EXISTS trinetra_assistant_actions (
    action_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    conversation_id TEXT,
    proposed_by TEXT NOT NULL,
    tool TEXT NOT NULL,
    arguments TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PROPOSED', 'CONFIRMED', 'REJECTED', 'FAILED', 'EXPIRED')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    result TEXT
);
CREATE INDEX IF NOT EXISTS idx_trinetra_assistant_actions_case ON trinetra_assistant_actions (case_id, status);
