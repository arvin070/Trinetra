"""TRINETRA foundation: configuration, logging, errors, migrations, agent contracts, branding."""
import io
import json
import logging
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
from dfap.trinetra import PRODUCT_NAME
from dfap.trinetra.agents import (
    AgentContext, AgentDescriptor, AgentRegistry, AgentResult, BaseAgent, Claim, EpistemicStatus, EvidenceRef,
)
from dfap.trinetra.config import TrinetraSettings, get_settings, reset_settings
from dfap.trinetra.db import apply_migrations
from dfap.trinetra.errors import (
    AuthorizationDenied, ConfigurationError, InvalidSource, NotFound, TrinetraError, ValidationFailed,
    install_exception_handlers,
)
from dfap.trinetra.ingestion import AuthenticationRequired, CapacityExceeded, EvidenceIntegrityError, SourceConflict
from dfap.trinetra.log import configure_logging, get_logger, log_context


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in list(__import__("os").environ):
        if key.startswith("TRINETRA_") or key in {"DFAP_DEMO_MODE", "DFAP_ALLOWED_ORIGINS"}:
            monkeypatch.delenv(key, raising=False)
    reset_settings()
    yield
    reset_settings()


# ----------------------------------------------------------- configuration
def test_defaults_are_safe_and_secret_free():
    s = get_settings()
    assert s.demo_mode is False and s.allowed_origins == () and s.audit_key is None
    assert s.public_dict()["audit_key_configured"] is False
    with pytest.raises(ConfigurationError):
        s.require_audit_key()


def test_trinetra_variables_override_legacy_dfap_fallbacks(monkeypatch):
    monkeypatch.setenv("DFAP_DEMO_MODE", "true")
    monkeypatch.setenv("DFAP_ALLOWED_ORIGINS", "http://127.0.0.1:3000")
    assert TrinetraSettings.from_env().demo_mode is True
    assert TrinetraSettings.from_env().allowed_origins == ("http://127.0.0.1:3000",)
    monkeypatch.setenv("TRINETRA_DEMO_MODE", "false")
    assert TrinetraSettings.from_env().demo_mode is False


@pytest.mark.parametrize("name,value", [
    ("TRINETRA_MAX_UPLOAD_BYTES", "0"), ("TRINETRA_INGEST_WORKERS", "abc"), ("TRINETRA_DEMO_MODE", "maybe"),
    ("TRINETRA_ALLOWED_ORIGINS", "*"), ("TRINETRA_LOG_LEVEL", "LOUD"),
    ("TRINETRA_DEFAULT_SOURCE_TIMEZONE", "Mars/Olympus"), ("TRINETRA_QUARANTINE_MALFORMED_RATIO", "2"),
])
def test_invalid_configuration_is_rejected(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigurationError):
        TrinetraSettings.from_env()


def test_secret_never_appears_in_repr_or_public_dict(monkeypatch):
    monkeypatch.setenv("TRINETRA_AUDIT_KEY", "k" * 40)
    s = TrinetraSettings.from_env()
    assert "kkkk" not in repr(s) and "kkkk" not in json.dumps(s.public_dict())
    assert s.require_audit_key() == b"k" * 40


# ----------------------------------------------------------------- logging
def test_json_logging_redacts_credentials_and_carries_context():
    stream = io.StringIO()
    configure_logging(TrinetraSettings(log_format="json", log_level="DEBUG"), stream=stream)
    logger = get_logger("test")
    with log_context(case_id="CASE-1", request_id="REQ-1"):
        logger.info("Authorization: Bearer abc.def-123 used", extra={"token": "secret-value", "count": 3})
    line = json.loads(stream.getvalue().strip().splitlines()[-1])
    assert line["case_id"] == "CASE-1" and line["request_id"] == "REQ-1" and line["count"] == 3
    assert line["token"] == "[REDACTED]" and "abc.def-123" not in line["message"]
    logging.getLogger("trinetra").handlers.clear()


# ------------------------------------------------------------------ errors
def test_legacy_exception_bases_are_preserved():
    assert issubclass(AuthenticationRequired, PermissionError) and issubclass(AuthenticationRequired, TrinetraError)
    assert issubclass(InvalidSource, ValueError) and issubclass(SourceConflict, ValueError)
    assert issubclass(CapacityExceeded, RuntimeError) and issubclass(EvidenceIntegrityError, RuntimeError)
    assert issubclass(NotFound, KeyError)


def test_exception_handlers_map_status_and_hide_internals():
    app = FastAPI()
    install_exception_handlers(app)

    @app.get("/v")
    def v():
        raise ValidationFailed("limit must be positive")

    @app.get("/d")
    def d():
        raise AuthorizationDenied("internal reason with case CASE-X")

    @app.get("/boom")
    def boom():
        raise RuntimeError("/secret/path leaked")

    @app.get("/perm")
    def perm():
        raise PermissionError("raw")

    client = TestClient(app, raise_server_exceptions=False)
    r = client.get("/v")
    assert r.status_code == 422 and r.json()["error"] == "VALIDATION_FAILED" and r.json()["error_id"]
    r = client.get("/d")
    assert r.status_code == 403 and "CASE-X" not in r.text
    r = client.get("/boom")
    assert r.status_code == 500 and "/secret/path" not in r.text and r.json()["error"] == "INTERNAL_ERROR"
    assert client.get("/perm").status_code == 403


# --------------------------------------------------------------- migrations
def test_migrations_are_idempotent_and_tamper_evident(tmp_path, monkeypatch):
    repo = SQLiteRepository(tmp_path / "db.sqlite")
    first = apply_migrations(repo)
    assert first and apply_migrations(repo) == []
    with pytest.raises(sqlite3.DatabaseError):  # LDRM schema untouched, TRINETRA tables present
        repo.connection.execute("SELECT * FROM no_such_table")
    tables = {r[0] for r in repo.connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"trinetra_evidence", "trinetra_records", "trinetra_quarantine", "requests", "audit"} <= tables
    repo.connection.execute("UPDATE trinetra_schema_migrations SET checksum='x' WHERE version=?", (first[0],))
    with pytest.raises(ConfigurationError):
        apply_migrations(repo)
    repo.connection.close()


# ------------------------------------------------------------ agent contract
class _EchoAgent(BaseAgent):
    descriptor = AgentDescriptor("A00", "Echo Test Agent", "1", "TEST", "VERIFY_EVIDENCE", "test", "x", "y")

    def __init__(self, claims):
        self.claims = claims

    def run(self, context, payload):
        return AgentResult("A00", "1", context.case_id, context.request_id, {"ok": True}, list(self.claims))


def _registry(allowed=True):
    def authorize(principal, permission, case_id):
        if not allowed:
            raise PermissionError("no")
    return AgentRegistry(authorize)


def test_registry_is_closed_and_enforces_authorization():
    registry = _registry(allowed=False)
    registry.register(_EchoAgent([]))
    with pytest.raises(AuthorizationDenied):
        registry.invoke("A00", AgentContext("inv-001", "CASE-1"))
    with pytest.raises(NotFound):
        registry.invoke("UNKNOWN", AgentContext("inv-001", "CASE-1"))
    with pytest.raises(ValidationFailed):
        registry.register(_EchoAgent([]))
    assert registry.descriptors()[0]["name"] == "Echo Test Agent"


def test_ungrounded_claims_abstain_and_foreign_case_evidence_is_refused():
    ungrounded = Claim("C1", "x is y", EpistemicStatus.INFERRED, ())
    registry = _registry()
    registry.register(_EchoAgent([ungrounded]))
    result = registry.invoke("A00", AgentContext("inv-001", "CASE-1"))
    assert result.claims[0].status is EpistemicStatus.ABSTAINED and result.review_required
    foreign = Claim("C2", "x", EpistemicStatus.OBSERVED, (EvidenceRef("CASE-2", "EVD-1"),))
    registry = _registry()
    registry.register(_EchoAgent([foreign]))
    with pytest.raises(ValidationFailed):
        registry.invoke("A00", AgentContext("inv-001", "CASE-1"))


def test_product_branding_constant():
    assert PRODUCT_NAME == "TRINETRA"


# --------------------------------------------------------------- bootstrap
def test_bootstrap_requires_real_adapters_and_audit_key(tmp_path, monkeypatch):
    from dfap.ldrm_subsystem.integration.auth_adapter import MockAuthAdapter
    from dfap.ldrm_subsystem.integration.case_adapter import MockCaseAdapter
    from dfap.trinetra.bootstrap import build_services

    settings = TrinetraSettings(data_dir=tmp_path, database_path=tmp_path / "t.sqlite")
    with pytest.raises(ConfigurationError):  # mock identities outside demo mode
        build_services(auth=MockAuthAdapter(), cases=MockCaseAdapter(), grant_lookup={}.get, settings=settings)
    demo = TrinetraSettings(data_dir=tmp_path, database_path=tmp_path / "t.sqlite", demo_mode=True)
    with pytest.raises(ConfigurationError):  # no audit key configured
        build_services(auth=MockAuthAdapter(), cases=MockCaseAdapter(), grant_lookup={}.get, settings=demo)
    services = build_services(auth=MockAuthAdapter(tokens={"t": "inv-001"}), cases=MockCaseAdapter(),
                              grant_lookup={}.get, settings=demo, audit_key=b"k" * 32)
    try:
        client = TestClient(services.app())
        response = client.get("/api/trinetra/v1/cases/CASE-2026-001/evidence", headers={"Authorization": "Bearer t"})
        assert response.status_code == 200 and response.json() == []
        assert response.headers["X-Trinetra-Product"] == "TRINETRA"
        assert {d["agent_id"] for d in services.fusion.registry.descriptors()} == {
            "A03-ENTITY-RESOLUTION", "A12-DIGITAL-FOOTPRINT-FUSION"}
    finally:
        services.close()
        logging.getLogger("trinetra").handlers.clear()
