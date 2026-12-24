"""TRINETRA Multi-AI Agent Orchestration Engine (Module 04).

``build_orchestration`` composes the registry, the operational agent adapters,
the pending-capability registrations, the shared context, the event bus, the
approval service, the optional model gateway and the engine on top of the
existing ingestion engine and analysis services.
"""
from __future__ import annotations

from dataclasses import dataclass

from dfap.trinetra.db import apply_migrations


@dataclass
class Orchestration:
    catalog: object
    library: object
    events: object
    context: object
    approvals: object
    engine: object
    models: object | None
    graph: object = None
    behaviour: object = None
    anomaly: object = None
    timeline: object = None
    ldra: object = None
    verification: object = None
    reporting: object = None

    def close(self):
        self.engine.shutdown()
        if self.models is not None:
            self.models.close()


def build_orchestration(*, ingestion, fusion, resolution, request_service=None, settings=None, models=None,
                        extra_agents=(), start: bool = True, graph=None, behaviour=None,
                        anomaly=None, timeline=None, ldra=None, verification=None, reporting=None) -> Orchestration:
    from dfap.trinetra.config import get_settings
    from dfap.trinetra.orchestration.adapters import (
        PENDING_AGENTS, DigitalFootprintFusionAgentAdapter, EntityResolutionAgentAdapter, EvidenceVerificationAgent,
        AnomalyDetectionAgent, BehaviourAnalysisAgent, EvidenceGapIdentificationAgent, LegalDataRequestAgent,
        ForensicReportingAgent, LinkAnalysisAgent, TimelineReconstructionAgent,
    )
    from dfap.trinetra.reporting.service import ReportingService
    from dfap.trinetra.ldra.service import LDRAService
    from dfap.trinetra.custody.service import EvidenceVerificationService
    from dfap.trinetra.timeline.service import TimelineService
    from dfap.trinetra.anomaly.service import AnomalyService
    from dfap.trinetra.behaviour.service import BehaviourService
    from dfap.trinetra.graph.service import GraphService
    from dfap.trinetra.orchestration.approvals import ApprovalService
    from dfap.trinetra.orchestration.context import InvestigationContextStore
    from dfap.trinetra.orchestration.engine import OrchestrationEngine
    from dfap.trinetra.orchestration.events import EventBus
    from dfap.trinetra.orchestration.registry import AgentCatalog
    from dfap.trinetra.orchestration.workflows import WorkflowLibrary

    settings = settings or get_settings()
    repository, guard, audit = ingestion.repository, ingestion.guard, ingestion.audit
    apply_migrations(repository)
    catalog = AgentCatalog(repository, audit, guard.policy)
    timeline = timeline or TimelineService(ingestion)
    verification = verification or EvidenceVerificationService(ingestion, timeline=timeline)
    catalog.register(EvidenceVerificationAgent(ingestion, verification))
    catalog.register(DigitalFootprintFusionAgentAdapter(fusion))
    catalog.register(EntityResolutionAgentAdapter(resolution))
    ldra = ldra or LDRAService(ingestion)
    catalog.register(LegalDataRequestAgent(request_service, ldra=ldra))
    catalog.register(EvidenceGapIdentificationAgent(ldra))
    graph = graph or GraphService(ingestion)
    catalog.register(LinkAnalysisAgent(graph))
    behaviour = behaviour or BehaviourService(ingestion)
    catalog.register(BehaviourAnalysisAgent(behaviour))
    anomaly = anomaly or AnomalyService(ingestion, graph=graph)
    catalog.register(AnomalyDetectionAgent(anomaly))
    catalog.register(TimelineReconstructionAgent(timeline))
    reporting = reporting or ReportingService(ingestion, verification, graph=graph, behaviour=behaviour,
                                              anomaly=anomaly, timeline=timeline, ldra=ldra, models=models)
    catalog.register(ForensicReportingAgent(reporting))
    for agent in extra_agents:  # host-supplied agents (tests use clearly marked test-only agents)
        catalog.register(agent)
    for spec in PENDING_AGENTS:
        catalog.register_pending(spec)
    problems = catalog.validate_dependencies()
    if problems:
        from dfap.trinetra.errors import ConfigurationError
        raise ConfigurationError("; ".join(problems))
    library = WorkflowLibrary(max_steps=settings.max_tasks_per_workflow)
    events = EventBus(repository, audit)
    resolution.events = events   # ENTITY_* events for dependent agents (Module 05)
    graph.events = events        # GRAPH_UPDATED events (Module 06)
    behaviour.events = events    # BEHAVIOUR_ANALYSIS_COMPLETED events (Module 07)
    anomaly.events = events      # ANOMALY_DETECTED events (Module 08)
    timeline.events = events     # TIMELINE_UPDATED events (Module 09)
    ldra.events = events         # EVIDENCE_GAP_IDENTIFIED, LEGAL_REQUEST_STATUS_CHANGED (Module 10)
    verification.events = events  # EVIDENCE_INTEGRITY_FAILED, FINDINGS_VERIFIED, LEGAL_HOLD_CHANGED (Module 11)
    reporting.events = events     # REPORT_STATUS_CHANGED (Module 12)
    if getattr(resolution, "fusion", None) is None:
        resolution.fusion = fusion
    context = InvestigationContextStore(repository, guard, audit, settings.context_retention_days)
    approvals = ApprovalService(repository, guard, audit, settings.approval_ttl_hours)
    engine = OrchestrationEngine(guard=guard, repository=repository, audit=audit, catalog=catalog, library=library,
                                 events=events, context=context, approvals=approvals, ingestion=ingestion,
                                 settings=settings, models=models, resolution=resolution, start=start)
    ldra.orchestrator = engine   # an imported response starts an authorized incremental workflow
    reporting.orchestrator = engine   # FINAL_REPORT checkpoints are the report's approval (Module 12)
    approvals.on_action(reporting.checkpoint_action)
    return Orchestration(catalog, library, events, context, approvals, engine, models, graph, behaviour, anomaly,
                         timeline, ldra, verification, reporting)
