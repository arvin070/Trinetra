"""Module 17 deployment tests: configuration validation and secret files, the production entry point (bootstrap
administrator, TRINETRA-managed cases only), health/readiness/metrics endpoints, the migration tool, and hygiene of
the deployment files (non-root images, internal network, no secrets in version control). Synthetic data only.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.config import TrinetraSettings
from dfap.trinetra.errors import ConfigurationError

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "Deploy-Synthetic-2026!"


def _env(tmp_path, **extra):
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir(mode=0o700)
    files = {"audit_key": secrets.token_urlsafe(48),
             "evidence_keys": "k1:" + base64.b64encode(secrets.token_bytes(32)).decode(),
             "backup_keys": "b1:" + base64.b64encode(secrets.token_bytes(32)).decode(),
             "metrics_token": secrets.token_urlsafe(24), "admin_pw": PASSWORD}
    for name, value in files.items():
        (secrets_dir / name).write_text(value + "\n")
        os.chmod(secrets_dir / name, 0o600)
    env = {"TRINETRA_DATA_DIR": str(tmp_path / "data"), "TRINETRA_DATABASE_PATH": str(tmp_path / "data" / "t.sqlite3"),
           "TRINETRA_AUDIT_KEY_FILE": str(secrets_dir / "audit_key"),
           "TRINETRA_EVIDENCE_KEY_FILE": str(secrets_dir / "evidence_keys"),
           "TRINETRA_BACKUP_KEY_FILE": str(secrets_dir / "backup_keys"),
           "TRINETRA_METRICS_TOKEN_FILE": str(secrets_dir / "metrics_token"),
           "TRINETRA_BOOTSTRAP_ADMIN_USERNAME": "admin",
           "TRINETRA_BOOTSTRAP_ADMIN_PASSWORD_FILE": str(secrets_dir / "admin_pw"),
           "TRINETRA_REQUIRE_ENCRYPTION_AT_REST": "true", "TRINETRA_ISOLATE_PARSING": "false",
           "TRINETRA_MFA_REQUIRED_ROLES": "ADMIN", **extra}
    return env, files


@pytest.fixture
def env(tmp_path, monkeypatch):
    values, files = _env(tmp_path)
    for k in [k for k in os.environ if k.startswith("TRINETRA_")]:
        monkeypatch.delenv(k, raising=False)
    for k, v in values.items():
        monkeypatch.setenv(k, v)
    from dfap.trinetra.config import reset_settings
    reset_settings()
    yield values, files
    reset_settings()


def test_secret_files_and_configuration_validation(env, tmp_path, monkeypatch):
    from dfap.trinetra.config import get_settings
    from dfap.trinetra.serve import check_configuration
    values, files = env
    s = get_settings()
    assert s.audit_key == files["audit_key"].encode()          # read from TRINETRA_AUDIT_KEY_FILE
    assert check_configuration(s) == []
    pub = json.dumps(s.public_dict(), default=str)
    assert files["audit_key"] not in pub and files["metrics_token"] not in pub
    bad = TrinetraSettings(data_dir=tmp_path, database_path=tmp_path / "x.sqlite3", demo_mode=True)
    problems = check_configuration(bad)
    assert any("AUDIT_KEY" in p for p in problems) and any("DEMO_MODE" in p for p in problems)
    req = TrinetraSettings(data_dir=tmp_path, database_path=tmp_path / "y.sqlite3", audit_key=b"k" * 40,
                           require_encryption_at_rest=True)
    assert any("ENCRYPTION_AT_REST" in p for p in check_configuration(req))
    monkeypatch.setenv("TRINETRA_TLS_CERT", str(tmp_path / "missing.pem"))
    assert any("TLS" in p for p in check_configuration(s))
    monkeypatch.delenv("TRINETRA_TLS_CERT")
    monkeypatch.setenv("TRINETRA_LOG_LEVEL_FILE", str(tmp_path / "nope"))
    from dfap.trinetra.config import reset_settings
    reset_settings()
    with pytest.raises(ConfigurationError):
        get_settings()


def test_check_cli_exit_codes(env, tmp_path):
    values, _ = env
    ok = subprocess.run([sys.executable, "-m", "dfap.trinetra.serve", "--check"], cwd=ROOT, env={**os.environ},
                        capture_output=True, text=True, timeout=120)
    assert ok.returncode == 0 and "configuration OK" in ok.stdout
    bad_env = {k: v for k, v in os.environ.items() if k != "TRINETRA_AUDIT_KEY_FILE"}
    bad = subprocess.run([sys.executable, "-m", "dfap.trinetra.serve", "--check"], cwd=ROOT, env=bad_env,
                         capture_output=True, text=True, timeout=120)
    assert bad.returncode == 1 and "configuration error" in bad.stderr


def test_production_entry_point_health_metrics_and_bootstrap(env):
    from dfap.trinetra.serve import NoHostCases, app, build
    values, files = env
    services = build()
    try:
        client = TestClient(app(services))
        assert client.get("/health/live").json() == {"status": "alive"}
        assert client.get("/health/ready").json() == {"status": "ready"}
        users = services.security.identity.list_users()
        assert [(u["username"], u["role"], u["must_change_password"]) for u in users] == [("admin", "ADMIN", True)]
        r = client.post("/api/trinetra/v1/auth/login", json={"username": "admin", "password": PASSWORD})
        assert r.status_code == 200 and r.json()["session"]["restriction"] == "PASSWORD_CHANGE_REQUIRED"
        # no host cases exist: only TRINETRA-managed cases
        assert NoHostCases().list_case_ids() == [] and not NoHostCases().user_has_case_access("x", "CASE-1")
        assert client.get("/metrics").status_code == 401
        assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
        m = client.get("/metrics", headers={"Authorization": f"Bearer {files['metrics_token']}"})
        assert m.status_code == 200 and "trinetra_up 1" in m.text
        assert 'trinetra_http_requests_total{method="GET",route="/health/ready",status="2xx"}' in m.text
        assert "trinetra_audit_journal_rows" in m.text and "admin" not in m.text
        services.repository.connection.close()
        r = client.get("/health/ready")
        assert r.status_code == 503 and "database" in r.json()["failing"]
    finally:
        try:
            services.engine.shutdown()
            services.orchestration.close()
        except Exception:   # noqa: BLE001 - connection closed on purpose
            pass


def test_migration_tool_status_apply_with_backup_and_rollback(env, tmp_path):
    values, _ = env
    run = lambda *a: subprocess.run([sys.executable, "scripts/trinetra_migrate.py", *a], cwd=ROOT,   # noqa: E731
                                    env={**os.environ}, capture_output=True, text=True, timeout=300)
    st = json.loads(run("status").stdout)
    assert st["applied"] == [] and len(st["pending"]) >= 17
    out = run("apply", "--backup-dir", str(tmp_path / "bk"))
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    assert res["applied_now"] and Path(res["backup"]).exists()
    assert json.loads(run("status").stdout)["pending"] == []
    rb = run("rollback", "--backup", res["backup"])
    assert rb.returncode == 0, rb.stderr
    assert json.loads(run("status").stdout)["applied"] == []   # restored to the pre-migration state


def test_deployment_files_are_hardened_and_secret_free():
    compose = (ROOT / "docker-compose.yml").read_text()
    api_df = (ROOT / "deploy/docker/api.Dockerfile").read_text()
    gw_df = (ROOT / "deploy/docker/gateway.Dockerfile").read_text()
    assert "USER 10001" in api_df and "USER node" in gw_df and "--require-hashes" in api_df
    assert "privileged" not in compose and compose.count("cap_drop: [ALL]") >= 2 and "internal: true" in compose
    assert "read_only: true" in compose and "no-new-privileges:true" in compose
    assert re.search(r'ports: \["\$\{TRINETRA_BIND:-127\.0\.0\.1\}', compose)   # loopback by default
    ports = re.findall(r"^\s+ports:", compose, re.M)
    assert len(ports) == 1   # only the gateway publishes a port
    ignore = (ROOT / ".gitignore").read_text()
    assert "deploy/secrets/" in ignore and "deploy/var/" in ignore and "\n.env\n" in "\n" + ignore
    dockerignore = (ROOT / ".dockerignore").read_text()
    for pattern in ("deploy/secrets", "data", "venv", "**/*.key", ".git"):
        assert pattern in dockerignore
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split("\n")
    assert not [t for t in tracked if t.startswith(("deploy/secrets/", "deploy/var/")) or t == ".env"]


def test_env_template_names_only_known_settings():
    src = (ROOT / "dfap/trinetra/config.py").read_text() + (ROOT / "dfap/trinetra/serve.py").read_text()
    known = set(re.findall(r'_(?:env|bool|int|float)\(\s*"([A-Z_]+)"', src)) | set(
        re.findall(r'environ\.get\("TRINETRA_([A-Z_]+)"', src)) | {"UID", "GID", "BIND", "HTTP_PORT", "GATEWAY_TRUST_PROXY",
                                                                             "API_MEMORY", "OLLAMA_MEMORY", "VERSION"}
    names = re.findall(r"^#?\s*TRINETRA_([A-Z_]+)=", (ROOT / ".env.example").read_text(), re.M)
    unknown = sorted(n for n in names if n not in known and n.removesuffix("_FILE") not in known)
    assert names and unknown == []


def test_restore_moves_stale_wal_files_aside(tmp_path):
    import sqlite3
    from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
    from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
    from dfap.trinetra.db import apply_migrations
    from dfap.trinetra.security import backup as B
    from dfap.trinetra.security.crypto import Cipher, generate_key, parse_keyring
    key = b"synthetic-audit-key-for-m17-tests!!"
    repo = SQLiteRepository(tmp_path / "live.sqlite3")
    apply_migrations(repo)
    audit = JournalAuditAdapter(repo, key=key)
    audit.log_event("E", "T", "X", "u", {})
    bc = Cipher(parse_keyring(f"b1:{generate_key()}"))
    bak = B.create_backup(repo, tmp_path / "b.zip", bc, audit=audit)
    audit.log_event("AFTER_BACKUP", "T", "Y", "u", {})   # leaves WAL content newer than the backup
    target = tmp_path / "live.sqlite3"
    assert target.with_name("live.sqlite3-wal").exists()
    out = B.restore_backup(bak["path"], bc, target, audit_key=key, overwrite=True)
    assert out["audit_chain"] is True and not target.with_name("live.sqlite3-wal").exists()
    conn = sqlite3.connect(target)
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 1   # the snapshot state, not the later writes
    repo.connection.close()
