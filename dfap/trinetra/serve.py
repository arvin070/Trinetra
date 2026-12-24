"""Production entry point of the TRINETRA API (program Module 17).

    python -m dfap.trinetra.serve            # serve (validates configuration first)
    python -m dfap.trinetra.serve --check    # validate configuration and exit 0/1 (used by containers and CI)

Composition for a deployment without a host identity provider or case system:

* identity: TRINETRA local accounts (``LocalAuthAdapter``: scrypt passwords, TOTP MFA, sessions);
* cases: TRINETRA-managed cases only (``CaseRegistry`` over ``NoHostCases``) - nothing is invented;
* evidence admission: designated-approver grants (``AdmissionService``);
* all agents, assistant, security and operational endpoints.

Configuration comes only from the environment (``TRINETRA_*``, or ``TRINETRA_*_FILE`` for secrets mounted as
files). Startup refuses: a missing/short audit key; demo mode (use the demo launcher instead); a missing evidence
keyring when ``TRINETRA_REQUIRE_ENCRYPTION_AT_REST=true``; unreadable or group/world-readable key files; TLS files
that do not exist. A first administrator can be created from ``TRINETRA_BOOTSTRAP_ADMIN_USERNAME`` and
``TRINETRA_BOOTSTRAP_ADMIN_PASSWORD_FILE`` when no account exists; that account must change its password and enrol
MFA at first sign-in.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dfap.ldrm_subsystem.integration.case_adapter import CaseAdapter


class NoHostCases(CaseAdapter):
    """A host case adapter for deployments without an external case system: it knows no cases, so only
    TRINETRA-managed cases (created by supervisors in the Command Centre) exist."""

    def get_case(self, case_id):
        return None

    def validate_case_active(self, case_id):
        return False

    def attach_request_to_case(self, case_id, request_id):
        return None

    def user_has_case_access(self, user_id, case_id, required_permission="VIEW"):
        return False

    def list_case_ids(self):
        return []


def check_configuration(settings) -> list[str]:
    """Problems that must stop a production start (empty list = OK)."""
    problems = []
    try:
        settings.require_audit_key()
    except Exception as exc:   # noqa: BLE001
        problems.append(str(exc))
    if settings.demo_mode:
        problems.append("TRINETRA_DEMO_MODE=true is not allowed for production serving (use the demo launcher)")
    try:
        from dfap.trinetra.security.crypto import Cipher
        cipher = Cipher.from_settings(settings)
        if cipher is None and settings.require_encryption_at_rest:
            problems.append("TRINETRA_REQUIRE_ENCRYPTION_AT_REST=true but no evidence keyring is configured")
        from dfap.trinetra.security.backup import backup_cipher
        backup_cipher(settings)
    except Exception as exc:   # noqa: BLE001
        problems.append(f"key configuration: {exc}")
    for name in ("TRINETRA_TLS_CERT", "TRINETRA_TLS_KEY"):
        p = os.environ.get(name)
        if p and not Path(p).is_file():
            problems.append(f"{name} does not name a readable file")
    if bool(os.environ.get("TRINETRA_TLS_CERT")) != bool(os.environ.get("TRINETRA_TLS_KEY")):
        problems.append("TRINETRA_TLS_CERT and TRINETRA_TLS_KEY must be set together")
    try:
        Path(settings.database_path).parent.mkdir(parents=True, exist_ok=True)
        probe = Path(settings.database_path).parent / ".write-probe"
        probe.write_text("ok")
        probe.unlink()
    except OSError:
        problems.append(f"data directory {Path(settings.database_path).parent} is not writable")
    return problems


def build(settings=None):
    from dfap.trinetra.bootstrap import build_services
    from dfap.trinetra.config import get_settings
    settings = settings or get_settings()
    services = build_services(auth=None, cases=NoHostCases(), grant_lookup=lambda g: None, settings=settings,
                              command_centre=True, local_identity=True)
    _bootstrap_admin(services)
    return services


def _bootstrap_admin(services):
    store = services.security.identity
    if store.list_users():
        return
    username = os.environ.get("TRINETRA_BOOTSTRAP_ADMIN_USERNAME")
    pw_file = os.environ.get("TRINETRA_BOOTSTRAP_ADMIN_PASSWORD_FILE")
    if not (username and pw_file):
        print("[TRINETRA] No accounts exist. Create the first administrator with scripts/trinetra_admin.py "
              "create-user, or set TRINETRA_BOOTSTRAP_ADMIN_USERNAME and _PASSWORD_FILE.", file=sys.stderr)
        return
    password = Path(pw_file).read_text(encoding="utf-8").strip()
    store.create_user("bootstrap", username=username, display_name="Administrator", role="ADMIN", password=password,
                      must_change_password=True)
    print(f"[TRINETRA] Bootstrap administrator '{username}' created; change the password and enrol MFA at first "
          "sign-in.", file=sys.stderr)


def app(services):
    from dfap.trinetra.ops import mount_ops
    from dfap.trinetra.config import _env
    application = services.app()
    mount_ops(application, services, metrics_token=_env("METRICS_TOKEN"))
    return application


def main(argv=None):
    ap = argparse.ArgumentParser(description="TRINETRA API server")
    ap.add_argument("--host", default=os.environ.get("TRINETRA_HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("TRINETRA_PORT", "8100")))
    ap.add_argument("--check", action="store_true", help="validate configuration and exit")
    a = ap.parse_args(argv)
    from dfap.trinetra.config import get_settings
    settings = get_settings()
    problems = check_configuration(settings)
    if problems:
        for p in problems:
            print(f"[TRINETRA] configuration error: {p}", file=sys.stderr)
        sys.exit(1)
    if a.check:
        print("[TRINETRA] configuration OK")
        return
    services = build(settings)
    import uvicorn
    # forwarded headers are interpreted only by the TRINETRA middleware (TRINETRA_TRUST_FORWARDED_PROTO), not uvicorn
    uvicorn.run(app(services), host=a.host, port=a.port, log_level=os.environ.get("TRINETRA_UVICORN_LOG", "warning"),
                proxy_headers=False, server_header=False, ssl_certfile=os.environ.get("TRINETRA_TLS_CERT"),
                ssl_keyfile=os.environ.get("TRINETRA_TLS_KEY"))


if __name__ == "__main__":
    main()
