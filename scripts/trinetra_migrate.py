"""Database migrations with backup-based rollback (program Module 17, M17.05).

  status                         applied and pending migrations (with checksums)
  apply  --backup-dir DIR        create a protected, verified backup, then apply pending migrations
  rollback --backup FILE         restore the pre-migration backup (verified restore; current file kept aside)

TRINETRA migrations are forward-only SQL files (``dfap/trinetra/migrations/NNN_*.sql``), checksummed in
``trinetra_schema_migrations``: an edited applied migration is refused at startup. Rolling back therefore means
restoring the backup taken immediately before the migration - which this tool always takes and verifies first.
The API applies pending migrations on start; run ``apply`` beforehand to get the backup.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main(argv=None):
    from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
    from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
    from dfap.trinetra.config import get_settings
    from dfap.trinetra.db import apply_migrations, available_migrations
    from dfap.trinetra.security import backup as B
    from dfap.trinetra.security.crypto import Cipher
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p = sub.add_parser("apply")
    p.add_argument("--backup-dir", required=True)
    r = sub.add_parser("rollback")
    r.add_argument("--backup", required=True)
    a = ap.parse_args(argv)
    s = get_settings()
    if a.cmd == "rollback":
        out = B.restore_backup(a.backup, B.backup_cipher(s), s.database_path, audit_key=s.require_audit_key(),
                               evidence_cipher=Cipher.from_settings(s), overwrite=True)
        print(json.dumps(out, indent=1, default=str))
        return
    repo = SQLiteRepository(s.database_path)
    with repo.lock:
        repo.connection.execute("CREATE TABLE IF NOT EXISTS trinetra_schema_migrations (version TEXT PRIMARY KEY, "
                                "checksum TEXT NOT NULL, applied_at TEXT NOT NULL)")
        applied = {r[0]: (r[1], r[2]) for r in repo.connection.execute("SELECT version, checksum, applied_at FROM "
                                                                       "trinetra_schema_migrations")}
    pending = [v for v, _ in available_migrations() if v not in applied]
    if a.cmd == "status":
        print(json.dumps({"database": str(s.database_path), "applied": sorted(applied), "pending": pending}, indent=1))
        return
    if not pending:
        print(json.dumps({"applied_now": [], "note": "nothing to apply"}))
        return
    bc = B.backup_cipher(s)
    if bc is None:
        sys.exit("Refusing to migrate without a backup keyring (TRINETRA_BACKUP_KEYS or _KEY_FILE)")
    audit = JournalAuditAdapter(repo, key=s.require_audit_key())
    name = f"pre-migration-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.zip"
    bak = B.create_backup(repo, Path(a.backup_dir) / name, bc, actor="migration-cli", audit=audit)
    B.verify_backup(bak["path"], bc, audit_key=s.audit_key, evidence_cipher=Cipher.from_settings(s))
    done = apply_migrations(repo)
    audit.log_event("SCHEMA_MIGRATED", "TRINETRASchema", "SCHEMA", "migration-cli",
                    {"applied": done, "backup_id": bak["backup_id"]})
    print(json.dumps({"backup": bak["path"], "applied_now": done}, indent=1))


if __name__ == "__main__":
    main()
