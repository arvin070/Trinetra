"""Protected TRINETRA backups (program Module 15, M15.13).

  create  <out.zip>                    consistent snapshot sealed with the backup keyring, signed manifest
  verify  <backup.zip>                 full restore check in a temporary location (nothing is changed)
  restore <backup.zip> <target.sqlite> [--overwrite]   verified restore (old target kept as *.pre-restore-*)

Keys: TRINETRA_BACKUP_KEYS / TRINETRA_BACKUP_KEY_FILE (backup), TRINETRA_EVIDENCE_KEYS / _KEY_FILE (to verify
sealed evidence originals), TRINETRA_AUDIT_KEY (to verify the audit chain). Keys are never written to the backup.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main(argv=None):
    from dfap.trinetra.config import get_settings
    from dfap.trinetra.security import backup as B
    from dfap.trinetra.security.crypto import Cipher
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("create").add_argument("out")
    sub.add_parser("verify").add_argument("backup")
    r = sub.add_parser("restore")
    r.add_argument("backup")
    r.add_argument("target")
    r.add_argument("--overwrite", action="store_true")
    a = ap.parse_args(argv)
    s = get_settings()
    bc = B.backup_cipher(s)
    if bc is None:
        sys.exit("Configure TRINETRA_BACKUP_KEYS or TRINETRA_BACKUP_KEY_FILE")
    ec = Cipher.from_settings(s)
    if a.cmd == "create":
        from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
        from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
        repo = SQLiteRepository(s.database_path)
        out = B.create_backup(repo, a.out, bc, actor="backup-cli", audit=JournalAuditAdapter(repo, key=s.require_audit_key()))
    elif a.cmd == "verify":
        out = B.verify_backup(a.backup, bc, audit_key=s.audit_key, evidence_cipher=ec)
    else:
        out = B.restore_backup(a.backup, bc, a.target, audit_key=s.require_audit_key(), evidence_cipher=ec,
                               overwrite=a.overwrite)
    print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()
