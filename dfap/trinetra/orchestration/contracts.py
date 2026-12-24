"""Typed data contracts of the TRINETRA Multi-AI Agent Orchestration Engine (M04).

Every value an agent emits passes through these pydantic models before the
orchestrator stores or forwards it. The models are strict (unknown fields are
rejected) so agent output, event payloads and model responses cannot smuggle
extra structure into the case record.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CONTRACT_SCHEMA_VERSION = "trinetra.orchestration.v1"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=False)


class TaskState(str, Enum):
    PENDING = "PENDING"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING_FOR_DEPENDENCY = "WAITING_FOR_DEPENDENCY"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    RETRYING = "RETRYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"
    SKIPPED = "SKIPPED"


TERMINAL = {TaskState.COMPLETED, TaskState.FAILED, TaskState.BLOCKED, TaskState.CANCELLED, TaskState.SKIPPED}
SATISFIED = {TaskState.COMPLETED, TaskState.SKIPPED}


class Availability(str, Enum):
    OPERATIONAL = "OPERATIONAL"                       # implemented, tested, may be selected
    PENDING_IMPLEMENTATION = "PENDING_IMPLEMENTATION"  # registered capability only; never executed


class HealthStatus(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNHEALTHY = "UNHEALTHY"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class FindingStatus(str, Enum):
    OBSERVED = "OBSERVED"          # stated by a source record
    VERIFIED = "VERIFIED"          # checked by a deterministic verification
    INFERRED = "INFERRED"          # derived by a documented algorithm
    UNCERTAIN = "UNCERTAIN"        # competing or insufficient evidence
    CONTRADICTED = "CONTRADICTED"  # sources disagree; preserved
    ABSTAINED = "ABSTAINED"        # no supported answer


FACT_STATUSES = {FindingStatus.OBSERVED, FindingStatus.VERIFIED}
HYPOTHESIS_STATUSES = {FindingStatus.INFERRED, FindingStatus.UNCERTAIN}


class ApprovalKind(str, Enum):
    AMBIGUOUS_ENTITY_MERGE = "AMBIGUOUS_ENTITY_MERGE"
    DISPUTED_EVIDENCE_INTERPRETATION = "DISPUTED_EVIDENCE_INTERPRETATION"
    LEGAL_DATA_REQUEST = "LEGAL_DATA_REQUEST"
    SENSITIVE_EVIDENCE_EXPORT = "SENSITIVE_EVIDENCE_EXPORT"
    FINAL_REPORT = "FINAL_REPORT"


# Kinds whose approver must be a designated approver (legal officer / supervisor)
# and must not be the person who started the workflow.
DESIGNATED_APPROVAL = {ApprovalKind.LEGAL_DATA_REQUEST, ApprovalKind.SENSITIVE_EVIDENCE_EXPORT,
                       ApprovalKind.FINAL_REPORT}


class ResourceRequirements(_Strict):
    permission: str = "VERIFY_EVIDENCE"
    max_seconds: float = Field(default=300.0, gt=0, le=86_400)
    reads_evidence: bool = True
    writes: Literal["NONE", "VERSIONED_ANALYSIS", "DRAFT_LEGAL_REQUEST"] = "NONE"
    uses_model: bool = False
    external_transmission: bool = False  # TRINETRA agents never transmit evidence externally

    @field_validator("external_transmission")
    @classmethod
    def _no_external(cls, value):
        if value:
            raise ValueError("Agents may not declare external transmission of evidence")
        return value


class AgentSpec(_Strict):
    agent_id: str = Field(pattern=r"^[A-Z0-9][A-Z0-9-]{2,63}$")
    name: str = Field(min_length=3, max_length=120)
    version: str = Field(min_length=1, max_length=64)
    capabilities: list[str] = Field(min_length=1)
    description: str = Field(min_length=10, max_length=2000)
    input_schema: dict = Field(default_factory=dict)
    output_schema: dict = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)  # capabilities this agent consumes
    pending_capabilities: list[str] = Field(default_factory=list)  # declared, not yet implemented
    resources: ResourceRequirements = Field(default_factory=ResourceRequirements)
    availability: Availability = Availability.OPERATIONAL
    unavailable_reason: str | None = None
    legacy_implementation: str | None = None  # existing DFAP code this agent adapts or will adapt
    target_module: str | None = None
    test_only: bool = False

    @model_validator(mode="after")
    def _check(self):
        if self.availability is Availability.PENDING_IMPLEMENTATION and not self.unavailable_reason:
            raise ValueError("A pending agent must say why it is unavailable")
        for cap in self.capabilities + self.depends_on + self.pending_capabilities:
            if not cap.replace("_", "").isalnum() or cap.upper() != cap:
                raise ValueError(f"Capability names are UPPER_SNAKE_CASE: {cap}")
        return self


class EvidenceRefModel(_Strict):
    case_id: str
    evidence_id: str
    record_id: str | None = None
    row_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    field: str | None = None
    artifact: str | None = None  # e.g. "fusion_run:3" for derived artifacts


class Finding(_Strict):
    finding_id: str = Field(min_length=1, max_length=128)
    kind: str = Field(min_length=1, max_length=64)
    statement: str = Field(min_length=1, max_length=2000)
    status: FindingStatus
    evidence_refs: list[EvidenceRefModel] = Field(default_factory=list, max_length=200)
    confidence: dict | None = None
    review_required: bool = False
    explanation: str | None = Field(default=None, max_length=4000)

    @field_validator("confidence")
    @classmethod
    def _confidence_has_method(cls, value):
        if value is not None and not isinstance(value.get("method"), str):
            raise ValueError("A confidence value must name the method that produced it")
        return value


class ApprovalRequestSpec(_Strict):
    kind: ApprovalKind
    subject: dict
    reason: str = Field(min_length=3, max_length=2000)
    evidence_refs: list[EvidenceRefModel] = Field(default_factory=list, max_length=200)
    blocking: bool = False  # True: the workflow waits; False: recorded for review, work continues


class AgentError(_Strict):
    code: str
    message: str = Field(max_length=2000)
    retryable: bool = False


class AgentOutput(_Strict):
    agent_id: str
    agent_version: str
    case_id: str
    status: Literal["COMPLETED", "FAILED"]
    summary: dict = Field(default_factory=dict)
    findings: list[Finding] = Field(default_factory=list, max_length=5000)
    artifacts: dict = Field(default_factory=dict)  # versioned references, e.g. {"fusion_run_version": 3}
    explanation: str = Field(default="", max_length=8000)
    confidence: dict | None = None
    limitations: list[str] = Field(default_factory=list)
    errors: list[AgentError] = Field(default_factory=list)
    approval_requests: list[ApprovalRequestSpec] = Field(default_factory=list, max_length=50)
    evidence_accessed: list[str] = Field(default_factory=list)  # evidence ids read
    metadata: dict = Field(default_factory=dict)
    schema_version: str = CONTRACT_SCHEMA_VERSION


class AgentInput(_Strict):
    """What the orchestrator hands an agent: references and upstream summaries, never raw evidence."""

    case_id: str
    workflow_id: str
    task_id: str
    objective: str
    parameters: dict = Field(default_factory=dict)
    upstream: dict[str, dict] = Field(default_factory=dict)  # capability -> {summary, artifacts, findings}
    context_version: int = 0
    capability: str | None = None  # the step's capability (an agent may serve several, Module 11)


class HealthReport(_Strict):
    agent_id: str
    status: HealthStatus
    detail: str = ""
    checked_at: str


class StepDefinition(_Strict):
    step_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    capability: str
    depends_on: list[str] = Field(default_factory=list)
    required: bool = True
    approval: ApprovalKind | None = None  # checkpoint after the step completes
    priority: int = Field(default=5, ge=0, le=9)  # 0 runs first
    max_attempts: int | None = Field(default=None, ge=1, le=10)
    timeout_seconds: float | None = Field(default=None, gt=0, le=86_400)
    parameters: dict = Field(default_factory=dict)
    # AGENT: run the selected agent. PRECONDITION / IMPACT_ANALYSIS: deterministic engine steps.
    kind: Literal["AGENT", "PRECONDITION", "IMPACT_ANALYSIS"] = "AGENT"


class WorkflowDefinition(_Strict):
    name: str = Field(pattern=r"^[A-Z][A-Z0-9_]{2,63}$")
    version: str
    description: str
    steps: list[StepDefinition] = Field(min_length=1, max_length=500)
    incremental: bool = False


class WorkflowRequest(_Strict):
    case_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
    workflow: str = Field(pattern=r"^[A-Z][A-Z0-9_]{2,63}$")
    objective: str = Field(min_length=3, max_length=2000)
    parameters: dict = Field(default_factory=dict)
    priority: int = Field(default=5, ge=0, le=9)
    idempotency_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:-]{8,128}$")

    @field_validator("objective")
    @classmethod
    def _plain_text(cls, value):
        if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
            raise ValueError("Objective must be plain text")
        return value.strip()


def json_size_ok(value: Any, limit: int) -> bool:
    import json
    return len(json.dumps(value, default=str, separators=(",", ":"))) <= limit
