"""Standard interface implemented by every TRINETRA investigation agent.

Lifecycle (driven only by the orchestrator):

    initialize() -> health() -> validate_input() -> execute() -> validate_output() -> cleanup()
                                         \\-> cancel() (cooperative, at any time)

An agent receives an :class:`ExecutionContext` built by the orchestrator from
an authenticated, re-authorized principal. The context exposes no registry or
orchestrator handle, so an agent cannot start other agents (no recursion).
"""
from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pydantic import BaseModel, ValidationError

from dfap.trinetra.errors import ValidationFailed
from dfap.trinetra.orchestration.contracts import (
    AgentInput, AgentOutput, AgentSpec, FindingStatus, HealthReport, HealthStatus,
)


class TaskCancelled(Exception):
    """Raised by an agent that observed its cancellation token."""


class CancelToken:
    def __init__(self):
        self._event = threading.Event()
        self.reason = None

    def cancel(self, reason: str = "cancelled"):
        self.reason = reason
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self):
        if self._event.is_set():
            raise TaskCancelled(self.reason or "cancelled")


@dataclass
class ExecutionContext:
    case_id: str
    workflow_id: str
    task_id: str
    principal_id: str
    is_human: bool
    correlation_id: str
    deadline: float  # time.monotonic() value
    cancel: CancelToken = field(default_factory=CancelToken)
    user: object = None  # host UserContext, already authorized for case_id and the agent's permission
    models: object = None  # ModelGateway, only for agents whose spec declares uses_model
    _progress: callable = None
    evidence_reads: set = field(default_factory=set)

    def remaining(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    def progress(self, fraction: float, note: str = "") -> None:
        if self._progress:
            self._progress(max(0.0, min(1.0, float(fraction))), note[:200])

    def record_access(self, evidence_ids) -> None:
        self.evidence_reads.update(evidence_ids)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class InvestigationAgent(ABC):
    spec: AgentSpec
    InputModel: type[BaseModel] = AgentInput
    ConfigModel: type[BaseModel] | None = None

    def __init__(self):
        self.config: dict = {}

    # ------------------------------------------------------------- lifecycle
    def initialize(self, config: dict | None = None) -> None:
        """Validate and apply agent configuration (registry-managed)."""
        if config and self.ConfigModel is None:
            raise ValidationFailed(f"{self.spec.agent_id} accepts no configuration")
        self.config = self.ConfigModel(**(config or {})).model_dump() if self.ConfigModel else {}

    def validate_input(self, payload: dict) -> BaseModel:
        try:
            return self.InputModel(**payload)
        except ValidationError as exc:
            raise ValidationFailed(f"Invalid input for {self.spec.agent_id}: {exc.error_count()} error(s)") from None

    @abstractmethod
    def execute(self, context: ExecutionContext, data: BaseModel) -> AgentOutput:
        """Run for ``context.case_id`` only and return a structured output."""

    def validate_output(self, context: ExecutionContext, output: AgentOutput) -> AgentOutput:
        return validate_agent_output(self.spec, context, output)

    def health(self) -> HealthReport:
        return HealthReport(agent_id=self.spec.agent_id, status=HealthStatus.HEALTHY,
                            detail="no external dependencies", checked_at=now_iso())

    def cleanup(self, context: ExecutionContext) -> None:  # noqa: B027 - optional hook
        """Release per-task resources; called after every attempt."""

    # ------------------------------------------------------------- helpers
    def output(self, context: ExecutionContext, **fields) -> AgentOutput:
        return AgentOutput(agent_id=self.spec.agent_id, agent_version=self.spec.version,
                           case_id=context.case_id, **fields)


def validate_agent_output(spec: AgentSpec, context: ExecutionContext, output: AgentOutput) -> AgentOutput:
    """Enforce identity, case scope and evidence grounding on every agent output.

    * the output must name the executing agent, version and case;
    * every evidence reference must belong to the authorized case;
    * a finding that cites no evidence is downgraded to ABSTAINED (never trusted).
    """
    if not isinstance(output, AgentOutput):
        raise ValidationFailed(f"{spec.agent_id} returned an unsupported result type")
    output = AgentOutput.model_validate(output.model_dump())  # re-validate after any in-place mutation
    if (output.agent_id, output.agent_version, output.case_id) != (spec.agent_id, spec.version, context.case_id):
        raise ValidationFailed("Agent output identity or case scope does not match the task")
    refs = [r for f in output.findings for r in f.evidence_refs] + \
           [r for a in output.approval_requests for r in a.evidence_refs]
    if any(r.case_id != context.case_id for r in refs):
        raise ValidationFailed("Agent cited evidence outside the authorized case")
    for finding in output.findings:
        if finding.status is not FindingStatus.ABSTAINED and not finding.evidence_refs:
            finding.status = FindingStatus.ABSTAINED
            finding.confidence = None
            finding.review_required = True
            output.limitations.append(f"{finding.finding_id}: cited no evidence; abstained")
    return output
