-- TRINETRA M15 Security and Privacy: local identities, sessions and login attempts.
-- Passwords are scrypt hashes; MFA secrets are sealed with the evidence keyring when one is configured;
-- session tokens are stored only as SHA-256 hashes; client addresses only as keyed hashes.

CREATE TABLE IF NOT EXISTS trinetra_users (
    user_id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('INVESTIGATOR', 'LEGAL_OFFICER', 'SUPERVISOR', 'AUDITOR', 'ADMIN')),
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'DISABLED')),
    password_hash TEXT NOT NULL,
    password_changed_at TEXT NOT NULL,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    mfa_secret TEXT,
    mfa_enabled INTEGER NOT NULL DEFAULT 0,
    mfa_last_step INTEGER,
    failed_logins INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS trg_trinetra_users_identity BEFORE UPDATE ON trinetra_users
WHEN NEW.user_id IS NOT OLD.user_id OR NEW.created_at IS NOT OLD.created_at OR NEW.created_by IS NOT OLD.created_by
BEGIN SELECT RAISE(ABORT, 'user identity is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_trinetra_users_no_delete BEFORE DELETE ON trinetra_users
BEGIN SELECT RAISE(ABORT, 'users are disabled, never deleted'); END;

CREATE TABLE IF NOT EXISTS trinetra_sessions (
    session_id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    user_id TEXT NOT NULL REFERENCES trinetra_users(user_id),
    scope TEXT NOT NULL CHECK (scope IN ('FULL', 'RESTRICTED')),
    restriction TEXT,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    idle_expires_at TEXT NOT NULL,
    absolute_expires_at TEXT NOT NULL,
    revoked_at TEXT,
    revoked_reason TEXT,
    client_hash TEXT
);
CREATE INDEX IF NOT EXISTS idx_trinetra_sessions_user ON trinetra_sessions (user_id, revoked_at);

CREATE TABLE IF NOT EXISTS trinetra_login_attempts (
    at TEXT NOT NULL,
    username_hash TEXT NOT NULL,
    client_hash TEXT NOT NULL,
    outcome TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trinetra_login_attempts ON trinetra_login_attempts (client_hash, at);
