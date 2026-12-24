"""Investigation workflow definitions and DAG validation.

Workflows are declarative DAGs of steps. Edges come from *data* dependencies,
so steps that do not consume each other's output run in parallel. Entity
resolution consumes the fusion output (investigator-confirmed identifier
variants and contested identifiers), so it runs after fusion (Module 05).
Planning is deterministic: the same definition, registry state and request
always produce the same task graph.

Step kinds:
* AGENT           run the operational agent selected for the capability
* PRECONDITION    engine check that processed evidence (optionally of a domain) exists
* IMPACT_ANALYSIS engine step of incremental workflows: decides which downstream
                  steps the new evidence affects (from the fusion delta and record digests)
"""
from __future__ import annotations

from collections import defaultdict

from dfap.trinetra.errors import NotFound, ValidationFailed
from dfap.trinetra.orchestration.contracts import ApprovalKind, StepDefinition, WorkflowDefinition

S = StepDefinition

STANDARD_INVESTIGATION = WorkflowDefinition(
    name="STANDARD_INVESTIGATION", version="1",
    description="Evidence ingestion through forensic reporting for one case.",
    steps=[
        S(step_id="evidence_ingestion", capability="EVIDENCE_INVENTORY", kind="PRECONDITION", priority=0),
        S(step_id="integrity_validation", capability="EVIDENCE_INTEGRITY_VERIFICATION",
          depends_on=["evidence_ingestion"], priority=0),
        S(step_id="footprint_fusion", capability="DIGITAL_FOOTPRINT_FUSION", depends_on=["integrity_validation"],
          priority=1),
        S(step_id="entity_resolution", capability="ENTITY_RESOLUTION", depends_on=["footprint_fusion"],
          priority=1),
        S(step_id="link_analysis", capability="LINK_ANALYSIS", depends_on=["footprint_fusion", "entity_resolution"]),
        S(step_id="behaviour_analysis", capability="BEHAVIOUR_ANALYSIS", depends_on=["link_analysis"]),
        S(step_id="anomaly_detection", capability="ANOMALY_DETECTION", depends_on=["behaviour_analysis"]),
        S(step_id="timeline_reconstruction", capability="TIMELINE_RECONSTRUCTION",
          depends_on=["footprint_fusion", "entity_resolution"]),
        S(step_id="findings_verification", capability="FINDINGS_VERIFICATION",
          depends_on=["anomaly_detection", "timeline_reconstruction"]),
        S(step_id="forensic_reporting", capability="FORENSIC_REPORTING", depends_on=["findings_verification"],
          approval=ApprovalKind.FINAL_REPORT),
    ])

FINANCIAL_EVIDENCE_ANALYSIS = WorkflowDefinition(
    name="FINANCIAL_EVIDENCE_ANALYSIS", version="1",
    description="Authorized financial evidence through relationship and anomaly analysis.",
    steps=[
        S(step_id="financial_evidence", capability="EVIDENCE_INVENTORY", kind="PRECONDITION",
          parameters={"domain": "FINANCIAL"}, priority=0),
        S(step_id="integrity_validation", capability="EVIDENCE_INTEGRITY_VERIFICATION",
          depends_on=["financial_evidence"], priority=0),
        S(step_id="data_fusion", capability="DIGITAL_FOOTPRINT_FUSION", depends_on=["integrity_validation"]),
        S(step_id="entity_resolution", capability="ENTITY_RESOLUTION", depends_on=["data_fusion"]),
        S(step_id="relationship_analysis", capability="LINK_ANALYSIS", depends_on=["data_fusion", "entity_resolution"]),
        S(step_id="anomaly_detection", capability="ANOMALY_DETECTION", depends_on=["relationship_analysis"]),
        S(step_id="evidence_verification", capability="FINDINGS_VERIFICATION", depends_on=["anomaly_detection"]),
    ])

EVIDENCE_GAP_RESOLUTION = WorkflowDefinition(
    name="EVIDENCE_GAP_RESOLUTION", version="1",
    description="Evidence gaps to LDRA drafts, held for authorized human review; issuance stays manual in LDRM.",
    steps=[
        S(step_id="investigation_findings", capability="EVIDENCE_INVENTORY", kind="PRECONDITION", priority=0),
        # Optional: when the gap agent is unavailable, investigators supply gaps in parameters.gaps.
        S(step_id="gap_identification", capability="EVIDENCE_GAP_IDENTIFICATION",
          depends_on=["investigation_findings"], required=False),
        S(step_id="ldra_draft", capability="LEGAL_REQUEST_DRAFTING", depends_on=["gap_identification"],
          approval=ApprovalKind.LEGAL_DATA_REQUEST, max_attempts=1),
    ])

INCREMENTAL_EVIDENCE_ANALYSIS = WorkflowDefinition(
    name="INCREMENTAL_EVIDENCE_ANALYSIS", version="1", incremental=True,
    description="Validate additional evidence, re-fuse incrementally and re-run only affected agents.",
    steps=[
        S(step_id="additional_evidence", capability="EVIDENCE_INVENTORY", kind="PRECONDITION", priority=0),
        S(step_id="evidence_validation", capability="EVIDENCE_INTEGRITY_VERIFICATION",
          depends_on=["additional_evidence"], priority=0),
        S(step_id="incremental_fusion", capability="DIGITAL_FOOTPRINT_FUSION", depends_on=["evidence_validation"]),
        S(step_id="impact_analysis", capability="IMPACT_ANALYSIS", kind="IMPACT_ANALYSIS",
          depends_on=["incremental_fusion"]),
        S(step_id="entity_resolution", capability="ENTITY_RESOLUTION", depends_on=["impact_analysis"]),
        S(step_id="link_analysis", capability="LINK_ANALYSIS", depends_on=["impact_analysis", "entity_resolution"],
          required=False),
        S(step_id="timeline_reconstruction", capability="TIMELINE_RECONSTRUCTION", depends_on=["impact_analysis"],
          required=False),
    ])

BUILT_IN = {w.name: w for w in (STANDARD_INVESTIGATION, FINANCIAL_EVIDENCE_ANALYSIS, EVIDENCE_GAP_RESOLUTION,
                                INCREMENTAL_EVIDENCE_ANALYSIS)}


class WorkflowLibrary:
    def __init__(self, definitions=None, max_steps: int = 50):
        self.max_steps = max_steps
        self._defs = {}
        for definition in (definitions or BUILT_IN.values()):
            self.add(definition)

    def add(self, definition: WorkflowDefinition) -> None:
        definition = WorkflowDefinition.model_validate(definition.model_dump())
        validate_dag(definition, self.max_steps)
        self._defs[definition.name] = definition

    def get(self, name: str) -> WorkflowDefinition:
        if name not in self._defs:
            raise NotFound("Unknown workflow")
        return self._defs[name]

    def names(self) -> list[str]:
        return sorted(self._defs)


def validate_dag(definition: WorkflowDefinition, max_steps: int = 50) -> list[str]:
    """Reject duplicate steps, unknown dependencies, self-loops and cycles. Returns a topological order."""
    steps = {s.step_id: s for s in definition.steps}
    if len(steps) != len(definition.steps):
        raise ValidationFailed("Workflow step ids must be unique")
    if len(steps) > max_steps:
        raise ValidationFailed(f"Workflow exceeds {max_steps} steps")
    indegree, children = {k: 0 for k in steps}, defaultdict(list)
    for step in definition.steps:
        for dep in step.depends_on:
            if dep == step.step_id:
                raise ValidationFailed(f"Step {step.step_id} depends on itself")
            if dep not in steps:
                raise ValidationFailed(f"Step {step.step_id} depends on unknown step {dep}")
            indegree[step.step_id] += 1
            children[dep].append(step.step_id)
    ready = sorted(k for k, d in indegree.items() if d == 0)
    order = []
    while ready:
        node = ready.pop(0)
        order.append(node)
        for child in sorted(children[node]):
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
        ready.sort()
    if len(order) != len(steps):
        cyclic = sorted(k for k, d in indegree.items() if d > 0)
        raise ValidationFailed(f"Workflow has a circular dependency among: {', '.join(cyclic)}")
    return order
