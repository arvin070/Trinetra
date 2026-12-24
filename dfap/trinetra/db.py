"""Versioned SQL migrations for TRINETRA tables.

TRINETRA tables share the LDRM ``SQLiteRepository`` connection (so evidence
writes and audit-journal entries commit in one transaction) but keep their
own ``trinetra_schema_migrations`` ledger instead of LDRM's ``user_version``.
Applied migrations are checksummed; an edited migration is refused.
"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from dfap.trinetra.errors import ConfigurationError

MIGRATIONS_DIR = Path(__file__).with_name("migrations")


def available_migrations() -> list[tuple[str, Path]]:
    return sorted((p.stem, p) for p in MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))


def apply_migrations(repository, upto: str | None = None) -> list[str]:
    """Apply pending migrations in order; returns the versions applied now."""
    applied_now = []
    with repository.transaction():
        conn = repository.connection
        conn.execute("""CREATE TABLE IF NOT EXISTS trinetra_schema_migrations (
            version TEXT PRIMARY KEY, checksum TEXT NOT NULL, applied_at TEXT NOT NULL)""")
        done = {r["version"]: r["checksum"] for r in
                conn.execute("SELECT version, checksum FROM trinetra_schema_migrations")}
        for version, path in available_migrations():
            sql = path.read_text(encoding="utf-8")
            checksum = hashlib.sha256(sql.encode()).hexdigest()
            if version in done:
                if done[version] != checksum:
                    raise ConfigurationError(f"Applied migration {version} was modified")
            else:
                # executescript would COMMIT the open transaction; run statements individually.
                for statement in _statements(sql):
                    conn.execute(statement)
                conn.execute("INSERT INTO trinetra_schema_migrations VALUES (?,?,?)",
                             (version, checksum, datetime.now(timezone.utc).isoformat()))
                applied_now.append(version)
            if upto and version == upto:
                break
    return applied_now


def _statements(sql: str):
    """Split a script into complete statements (trigger bodies contain ';')."""
    buffer = ""
    for line in sql.splitlines(keepends=True):
        if line.strip().startswith("--"):
            continue
        buffer += line
        if sqlite3.complete_statement(buffer):
            if buffer.strip():
                yield buffer
            buffer = ""
    if buffer.strip():
        raise ConfigurationError("Migration ends with an incomplete SQL statement")
