"""Typed contracts shared by every TRINETRA specialist agent.

An agent is a deterministic, versioned component with a declared capability
and permission. It receives an :class:`AgentContext` built by the host from an
authenticated principal (never from model output) and returns an
:class:`AgentResult` whose claims each cite evidence. Claims without
evidence references are rejected by :func:`validate_result`, so an agent
cannot fabricate findings, identities, relationships or confidence scores.
"""
from __future__ import annotations

import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable

from dfap.trinetra.errors import AuthorizationDenied, NotFound, ValidationFailed
from dfap.trinetra.log import get_logger, log_context

log = get_logger("agents")


class EpistemicStatus(str, Enum):
    OBSERVED = "OBSERVED"          # what a source artifact contains
    INFERRED = "INFERRED"          # derived by a documented algorithm
    UNCERTAIN = "UNCERTAIN"        # competing or insufficient evidence
    CONTRADICTED = "CONTRADICTED"  # sources disagree; preserved, not resolved
    ABSTAINED = "ABSTAINED"        # no supported answer


@dataclass(frozen=True)
class EvidenceRef:
    """Pointer into the case evidence store; resolvable independently of the agent."""

    case_id: str
    evidence_id: str
    record_id: str | None = None
    row_sha256: str | None = None
    field: str | None = None

    def to_dict(self):
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass(frozen=True)
class Claim:
    claim_id: str
    statement: str
    status: EpistemicStatus
    evidence: tuple[EvidenceRef, ...]
    confidence: dict | None = None  # algorithm output with method; never invented
    review_required: bool = False

    def to_dict(self):
        return {"claim_id": self.claim_id, "statement": self.statement, "status": self.status.value,
                "evidence": [e.to_dict() for e in self.evidence], "confidence": self.confidence,
                "review_required": self.review_required}


@dataclass(frozen=True)
class AgentDescriptor:
    agent_id: str
    name: str
    version: str
    capability: str
    required_permission: str
    description: str
    consumes: str
    produces: str


@dataclass(frozen=True)
class AgentContext:
    principal_id: str
    case_id: str
    request_id: str = field(default_factory=lambda: f"REQ-{uuid.uuid4().hex[:12].upper()}")
    is_human: bool = True
    max_seconds: float = 120.0


@dataclass
class AgentResult:
    agent_id: str
    agent_version: str
    case_id: str
    request_id: str
    output: dict
    claims: list[Claim] = field(default_factory=list)
    review_required: bool = False
    limitations: list[str] = field(default_factory=list)
    elapsed_seconds: float = 0.0

    def to_dict(self):
        return {"agent_id": self.agent_id, "agent_version": self.agent_version,
                "case_id": self.case_id, "request_id": self.request_id, "output": self.output,
                "claims": [c.to_dict() for c in self.claims], "review_required": self.review_required,
                "limitations": self.limitations, "elapsed_seconds": round(self.elapsed_seconds, 4)}


class BaseAgent(ABC):
    descriptor: AgentDescriptor

    @abstractmethod
    def run(self, context: AgentContext, payload: dict) -> AgentResult:
        """Execute deterministically for ``context.case_id`` only."""


def validate_result(result: AgentResult, context: AgentContext) -> AgentResult:
    """Enforce case scope and evidence grounding on every agent output."""
    if result.case_id != context.case_id or result.request_id != context.request_id:
        raise ValidationFailed("Agent output scope does not match the request")
    grounded = []
    for claim in result.claims:
        if claim.status is not EpistemicStatus.ABSTAINED:
            if not claim.evidence:
                claim = Claim(claim.claim_id, claim.statement, EpistemicStatus.ABSTAINED, (),
                              None, True)
                result.limitations.append(f"{claim.claim_id}: no evidence reference; abstained")
            elif any(ref.case_id != context.case_id for ref in claim.evidence):
                raise ValidationFailed("Agent cited evidence outside the authorized case")
        grounded.append(claim)
    result.claims = grounded
    result.review_required = result.review_required or any(c.review_required for c in grounded)
    return result


class AgentRegistry:
    """Closed registry: only agents registered by host code can be invoked."""

    def __init__(self, authorize: Callable[[str, str, str], Any]):
        # authorize(principal_id, permission, case_id) must raise PermissionError on denial.
        self._authorize = authorize
        self._agents: dict[str, BaseAgent] = {}

    def register(self, agent: BaseAgent) -> None:
        d = agent.descriptor
        if d.agent_id in self._agents:
            raise ValidationFailed(f"Agent already registered: {d.agent_id}")
        self._agents[d.agent_id] = agent

    def descriptors(self) -> list[dict]:
        return [asdict(a.descriptor) for a in sorted(self._agents.values(),
                                                     key=lambda a: a.descriptor.agent_id)]

    def invoke(self, agent_id: str, context: AgentContext, payload: dict | None = None) -> AgentResult:
        agent = self._agents.get(agent_id)
        if agent is None:
            raise NotFound("Unknown agent")
        try:
            self._authorize(context.principal_id, agent.descriptor.required_permission, context.case_id)
        except PermissionError as exc:
            raise AuthorizationDenied() from exc
        with log_context(request_id=context.request_id, case_id=context.case_id, agent_id=agent_id):
            start = time.monotonic()
            result = agent.run(context, dict(payload or {}))
            result.elapsed_seconds = time.monotonic() - start
            if result.elapsed_seconds > context.max_seconds:
                result.limitations.append("Execution exceeded the requested time budget")
            log.info("agent completed", extra={"claims": len(result.claims),
                                               "review_required": result.review_required})
            return validate_result(result, context)
