"""Compose the TRINETRA services from central settings and host-supplied trust adapters.

The host must supply its own identity (AuthAdapter), case authority
(CaseAdapter) and admission-grant lookup. TRINETRA never falls back to the
LDRM mock adapters here; the audit key must come from ``TRINETRA_AUDIT_KEY``
(or the host's secret manager) and is never generated silently.
"""
from __future__ import annotations

from dataclasses import dataclass

from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
from dfap.trinetra.config import TrinetraSettings, get_settings
from dfap.trinetra.errors import ConfigurationError
from dfap.trinetra.evidence.engine import UniversalIngestionEngine
from dfap.trinetra.fusion.service import FusionService
from dfap.trinetra.log import configure_logging
from dfap.trinetra.resolution.service import EntityResolutionService


@dataclass
class TrinetraServices:
    settings: TrinetraSettings
    repository: SQLiteRepository
    audit: JournalAuditAdapter
    engine: UniversalIngestionEngine
    fusion: FusionService
    resolution: EntityResolutionService
    orchestration: object = None
    command: object = None   # Investigation Command Centre read models, cases and admission (Module 13)
    assistant: object = None   # AI Investigation Assistant (Module 14)
    security: object = None    # Security and privacy service (Module 15)

    def app(self):
        from dfap.trinetra.api import create_app
        return create_app(engine=self.engine, fusion=self.fusion, resolution=self.resolution,
                          orchestration=self.orchestration,   # includes the knowledge graph routes (Module 06)
                          command=self.command, assistant=self.assistant, security=self.security)

    def close(self):
        if self.orchestration is not None:
            self.orchestration.close()
        self.engine.shutdown()
        self.repository.connection.close()


def build_services(*, auth, cases, grant_lookup, cross_case_lookup=None,
                   settings: TrinetraSettings | None = None, audit_key: bytes | None = None,
                   request_service=None, models=None, command_centre: bool = False,
                   assistant: bool | None = None, local_identity: bool = False) -> TrinetraServices:
    """``local_identity=True`` (Module 15) uses TRINETRA accounts, sessions and MFA instead of ``auth``."""
    settings = settings or get_settings()
    identity = None
    if local_identity:
        from dfap.trinetra.security.crypto import Cipher
        from dfap.trinetra.security.identity import IdentityStore, LocalAuthAdapter
        key0 = audit_key or settings.require_audit_key()
        repo0 = SQLiteRepository(settings.database_path)
        audit0 = JournalAuditAdapter(repo0, key=key0)
        identity = IdentityStore(repo0, audit0, settings, cipher=Cipher.from_settings(settings), key=key0)
        auth = LocalAuthAdapter(identity, signing_key=key0)
    if auth is None or cases is None or grant_lookup is None:
        raise ConfigurationError("Host identity, case and admission-grant adapters are required")
    if type(auth).__name__.startswith("Mock") and not settings.demo_mode:
        raise ConfigurationError("Mock identity adapters are only permitted with TRINETRA_DEMO_MODE=true")
    key = audit_key or settings.require_audit_key()
    configure_logging(settings)
    if identity is not None:   # one connection and one audit journal for identity and evidence
        repository, audit = identity.repository, identity.audit
    else:
        repository = SQLiteRepository(settings.database_path)
        audit = JournalAuditAdapter(repository, key=key)
    registry = None
    if command_centre:   # TRINETRA-managed cases layered over the host's case adapter (Module 13)
        from dfap.trinetra.command.cases import CaseRegistry
        cases = registry = CaseRegistry(repository, base=cases, auth=auth, audit=audit)
    engine = UniversalIngestionEngine(auth=auth, cases=cases, repository=repository, audit=audit,
                                      grant_lookup=grant_lookup, settings=settings)
    fusion = FusionService(engine)
    resolution = EntityResolutionService(engine, registry=fusion.registry, cross_case_lookup=cross_case_lookup,
                                         fusion=fusion)
    from dfap.trinetra.orchestration import build_orchestration
    from dfap.trinetra.orchestration.models import ModelGateway
    models = models if models is not None else ModelGateway.from_settings(settings, audit)
    orchestration = build_orchestration(ingestion=engine, fusion=fusion, resolution=resolution,
                                        request_service=request_service, settings=settings, models=models)
    command = None
    if command_centre:
        from dfap.trinetra.command.admission import AdmissionService
        from dfap.trinetra.command.service import CommandCentreService
        command = CommandCentreService(engine, cases=registry, orchestration=orchestration,
                                       admission=AdmissionService(engine))
    helper = None
    if assistant if assistant is not None else command_centre:   # on with the Command Centre unless disabled
        from dfap.trinetra.assistant import AssistantService
        helper = AssistantService(engine, orchestration, resolution=resolution, settings=settings, models=models)
    from dfap.trinetra.security.service import SecurityService
    security = SecurityService(engine, identity=identity, cipher=engine.cipher, orchestration=orchestration,
                               assistant=helper)
    return TrinetraServices(settings, repository, audit, engine, fusion, resolution, orchestration, command, helper,
                            security)
