"""TRINETRA administration CLI (program Module 15).

  generate-key                         print a new base64 AES-256 key (for TRINETRA_EVIDENCE_KEYS / _BACKUP_KEYS)
  create-user --username --role --display-name   create a local account; the password is read from the
                                       terminal (never from the command line) and must be changed at first sign-in
  list-users                           list local accounts (no secrets)
  posture                              print the security configuration self-check

Uses the environment configuration (TRINETRA_DATABASE_PATH, TRINETRA_AUDIT_KEY, key files).
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _store():
    from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
    from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
    from dfap.trinetra.config import get_settings
    from dfap.trinetra.security.crypto import Cipher
    from dfap.trinetra.security.identity import IdentityStore
    s = get_settings()
    key = s.require_audit_key()
    repo = SQLiteRepository(s.database_path)
    return IdentityStore(repo, JournalAuditAdapter(repo, key=key), s, cipher=Cipher.from_settings(s), key=key)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("generate-key")
    c = sub.add_parser("create-user")
    c.add_argument("--username", required=True)
    c.add_argument("--role", required=True)
    c.add_argument("--display-name", required=True)
    c.add_argument("--password-file", help="read the initial password from this file (non-interactive use)")
    sub.add_parser("list-users")
    sub.add_parser("posture")
    a = ap.parse_args(argv)
    if a.cmd == "generate-key":
        from dfap.trinetra.security.crypto import generate_key
        print(generate_key())
        return
    store = _store()
    if a.cmd == "create-user":
        if a.password_file:
            pw = Path(a.password_file).read_text(encoding="utf-8").strip()
        else:
            pw = getpass.getpass("Initial password (min length per policy): ")
            if pw != getpass.getpass("Repeat: "):
                sys.exit("Passwords differ")
        user = store.create_user("cli-admin", username=a.username, display_name=a.display_name, role=a.role,
                                 password=pw, must_change_password=True)
        print(json.dumps(user, indent=1))
    elif a.cmd == "list-users":
        print(json.dumps(store.list_users(), indent=1))
    elif a.cmd == "posture":
        from types import SimpleNamespace
        from dfap.trinetra.security.service import posture_report
        svc = SimpleNamespace(settings=store.settings, repository=store.repository, audit=store.audit,
                              cipher=store.cipher, identity=store, orc=None, _db=lambda: store.repository.connection)
        print(json.dumps(posture_report(svc), indent=1))


if __name__ == "__main__":
    main()
