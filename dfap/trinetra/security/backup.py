"""Protected backups and verified restoration (program Module 15, M15.13).

A backup is one ZIP file (mode 0600, never overwritten) holding:

* ``database.sealed`` - a consistent SQLite snapshot (online backup API, taken under the repository lock),
  sealed with AES-256-GCM under the **backup keyring** (``TRINETRA_BACKUP_KEYS`` / ``_KEY_FILE``; kept
  separate from the evidence keys so a backup operator never holds evidence keys);
* ``manifest.json`` - format, time, database SHA-256 and size, applied migrations, row counts, the audit
  chain head and each evidence item's id, case and source SHA-256;
* ``manifest.sig`` - HMAC-SHA256 of the manifest under a key derived from the backup key.

Restoration never trusts the file: signature -> decryption (authenticated) -> database digest ->
``PRAGMA integrity_check`` -> row counts -> the HMAC audit chain (with the audit key) -> every evidence
original re-hashed against its recorded SHA-256 (decrypting sealed originals with the evidence keyring).
Only then is the database moved into place (atomic rename); an existing target is refused unless
``overwrite`` is given, and is kept as ``<target>.pre-restore-<time>``.

Evidence originals stay sealed inside the snapshot (they are encrypted with the evidence keys, then the
whole snapshot is encrypted again with the backup key).
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from dfap.trinetra.errors import ConfigurationError, EvidenceIntegrityError
from dfap.trinetra.security.crypto import Cipher, evidence_aad, open_blob

FORMAT = "trinetra.backup.v1"


def _now():
    return datetime.now(timezone.utc)


def _counts(conn) -> dict:
    out = {}
    for table in ("trinetra_evidence", "trinetra_records", "audit", "trinetra_reports", "trinetra_users"):
        try:
            out[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]   # fixed table names
        except sqlite3.OperationalError:
            out[table] = None
    return out


def _rows(conn, sql, scalar=False):
    """Rows of ``sql``, or [] when the table does not exist yet (a fresh database before its first migration)."""
    try:
        rows = conn.execute(sql).fetchall()
    except sqlite3.OperationalError:
        return []
    return [r[0] for r in rows] if scalar else [dict(r) for r in rows]


def create_backup(repository, out_path, cipher: Cipher, *, actor: str = "system", audit=None) -> dict:
    if cipher is None:
        raise ConfigurationError("A backup keyring (TRINETRA_BACKUP_KEYS or _KEY_FILE) is required")
    out = Path(out_path)
    if out.exists():
        raise ConfigurationError("Backup target exists; backups are never overwritten")
    with tempfile.TemporaryDirectory(prefix="trn-bak-") as tmp:
        snap = Path(tmp) / "snapshot.sqlite"
        dst = sqlite3.connect(snap)
        with repository.lock:
            repository.connection.backup(dst)
        dst.row_factory = sqlite3.Row
        counts = _counts(dst)
        migrations = _rows(dst, "SELECT version FROM trinetra_schema_migrations ORDER BY version", scalar=True)
        head = (_rows(dst, "SELECT value FROM metadata WHERE key='audit_head'", scalar=True) or [None])[0]
        evidence = _rows(dst, "SELECT evidence_id, case_id, source_sha256 FROM trinetra_evidence ORDER BY evidence_id")
        dst.close()
        data = snap.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    backup_id = f"BAK-{_now().strftime('%Y%m%dT%H%M%SZ')}-{digest[:8].upper()}"
    manifest = {"format": FORMAT, "backup_id": backup_id, "created_at": _now().isoformat(), "created_by": actor,
                "database_sha256": digest, "database_bytes": len(data), "migrations": migrations,
                "counts": counts, "audit_head": head, "evidence": evidence,
                "key_id": cipher.primary}
    mbytes = json.dumps(manifest, sort_keys=True, indent=1).encode()
    sealed = cipher.seal(data, f"backup|{backup_id}|{digest}")
    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f, zipfile.ZipFile(f, "w", zipfile.ZIP_STORED) as z:
        z.writestr("manifest.json", mbytes)
        z.writestr("manifest.sig", cipher.mac("backup-manifest", mbytes))
        z.writestr("database.sealed", sealed)
    if audit is not None:
        audit.log_event("BACKUP_CREATED", "TRINETRABackup", backup_id, actor,
                        {"database_sha256": digest, "evidence_items": len(evidence), "key_id": cipher.primary})
    return {"backup_id": backup_id, "path": str(out), "database_sha256": digest, "counts": counts}


def _read(path, cipher: Cipher):
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        if names != {"manifest.json", "manifest.sig", "database.sealed"}:
            raise EvidenceIntegrityError("Backup does not have the expected members")
        mbytes, sig, sealed = z.read("manifest.json"), z.read("manifest.sig").decode(), z.read("database.sealed")
    manifest = json.loads(mbytes)
    if manifest.get("format") != FORMAT:
        raise EvidenceIntegrityError("Unknown backup format")
    import hmac
    if not hmac.compare_digest(cipher.mac("backup-manifest", mbytes, manifest.get("key_id")), sig):
        raise EvidenceIntegrityError("Backup manifest signature is invalid")
    data = cipher.open(sealed, f"backup|{manifest['backup_id']}|{manifest['database_sha256']}")
    if hashlib.sha256(data).hexdigest() != manifest["database_sha256"] or len(data) != manifest["database_bytes"]:
        raise EvidenceIntegrityError("Backup database digest does not match its manifest")
    return manifest, data


def _check_database(path: Path, manifest: dict, *, audit_key: bytes | None, evidence_cipher: Cipher | None) -> dict:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise EvidenceIntegrityError("Restored database failed SQLite integrity check")
        counts = _counts(conn)
        if counts != manifest["counts"]:
            raise EvidenceIntegrityError("Restored row counts differ from the manifest")
        bad = []
        for r in _rows(conn, "SELECT evidence_id, case_id, source_sha256, size_bytes, raw FROM trinetra_evidence"):
            try:
                raw = open_blob(evidence_cipher, r["raw"], evidence_aad(r["case_id"], r["evidence_id"],
                                                                        r["source_sha256"]))
            except EvidenceIntegrityError:
                bad.append(r["evidence_id"])
                continue
            if hashlib.sha256(raw).hexdigest() != r["source_sha256"] or len(raw) != r["size_bytes"]:
                bad.append(r["evidence_id"])
        expected = {(e["evidence_id"], e["source_sha256"]) for e in manifest["evidence"]}
        actual = {(r["evidence_id"], r["source_sha256"]) for r in _rows(
            conn, "SELECT evidence_id, source_sha256 FROM trinetra_evidence")}
        if expected != actual:
            raise EvidenceIntegrityError("Restored evidence list differs from the manifest")
    finally:
        conn.close()
    if bad:
        raise EvidenceIntegrityError(f"{len(bad)} evidence original(s) failed verification after restore")
    audit_ok = None
    if audit_key is not None:
        from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
        from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
        repo = SQLiteRepository(path)
        try:
            JournalAuditAdapter(repo, key=audit_key)   # raises on any broken link or wrong key
            audit_ok = True
        except ValueError:
            raise EvidenceIntegrityError("Restored audit chain failed verification") from None
        finally:
            repo.connection.close()
    return {"sqlite_integrity": "ok", "counts": counts, "evidence_verified": len(expected), "audit_chain": audit_ok}


def verify_backup(path, cipher: Cipher, *, audit_key: bytes | None = None, evidence_cipher: Cipher | None = None) -> dict:
    manifest, data = _read(path, cipher)
    with tempfile.TemporaryDirectory(prefix="trn-verify-") as tmp:
        db = Path(tmp) / "restore-check.sqlite"
        db.write_bytes(data)
        checks = _check_database(db, manifest, audit_key=audit_key, evidence_cipher=evidence_cipher)
    return {"backup_id": manifest["backup_id"], "created_at": manifest["created_at"], "valid": True, **checks}


def restore_backup(path, cipher: Cipher, target, *, audit_key: bytes | None, evidence_cipher: Cipher | None = None,
                   overwrite: bool = False) -> dict:
    target = Path(target)
    if target.exists() and not overwrite:
        raise ConfigurationError("Restore target exists; pass overwrite to replace it (the old file is kept)")
    manifest, data = _read(path, cipher)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmpname = tempfile.mkstemp(prefix=".restore-", dir=target.parent)
    tmp = Path(tmpname)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        checks = _check_database(tmp, manifest, audit_key=audit_key, evidence_cipher=evidence_cipher)
        kept = None
        stamp = _now().strftime('%Y%m%dT%H%M%SZ')
        if target.exists():
            kept = target.with_name(f"{target.name}.pre-restore-{stamp}")
            os.replace(target, kept)
        for suffix in ("-wal", "-shm", "-journal"):   # a leftover WAL would be replayed into the restored file
            side = target.with_name(target.name + suffix)
            if side.exists():
                os.replace(side, target.with_name(f"{target.name}.pre-restore-{stamp}{suffix}"))
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()
    return {"backup_id": manifest["backup_id"], "restored_to": str(target), "previous_kept_as": str(kept) if kept
            else None, **checks}


def backup_cipher(settings) -> Cipher | None:
    return Cipher.from_values(getattr(settings, "backup_keys", None), getattr(settings, "backup_key_file", None))


__all__ = ["create_backup", "verify_backup", "restore_backup", "backup_cipher", "FORMAT"]
