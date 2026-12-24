"""Structured inter-agent events: validated, deduplicated, hash-chained and case-scoped.

Agents never call each other. The orchestrator publishes events when work
changes state; downstream tasks receive upstream *outputs* through their
inputs, and observers (API polling, the case-scoped WebSocket stream) read
events. Payloads are treated as untrusted data: they are validated against a
per-type key allow-list, bounded in size and depth, and never executed.

DFAP's existing ``investigation.event_sourcing`` stores identity decisions in
JSONL for the legacy workspace; it has no case isolation or deduplication, so
TRINETRA events use the shared SQLite repository and the LDRM audit journal.
"""
from __future__ import annotations

import json
import threading
import uuid
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from dfap.trinetra.errors import ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.log import get_logger
from dfap.trinetra.orchestration.agent import now_iso
from dfap.trinetra.orchestration.contracts import CONTRACT_SCHEMA_VERSION, EvidenceRefModel

log = get_logger("orchestration.events")
GENESIS = "0" * 64
MAX_PAYLOAD_BYTES = 16 * 1024


class EventType(str, Enum):
    EVIDENCE_INGESTED = "EVIDENCE_INGESTED"
    EVIDENCE_VALIDATED = "EVIDENCE_VALIDATED"
    FUSION_COMPLETED = "FUSION_COMPLETED"
    ENTITY_RESOLUTION_COMPLETED = "ENTITY_RESOLUTION_COMPLETED"
    GRAPH_UPDATED = "GRAPH_UPDATED"
    BEHAVIOUR_ANALYSIS_COMPLETED = "BEHAVIOUR_ANALYSIS_COMPLETED"
    ANOMALY_DETECTED = "ANOMALY_DETECTED"
    TIMELINE_UPDATED = "TIMELINE_UPDATED"
    EVIDENCE_GAP_IDENTIFIED = "EVIDENCE_GAP_IDENTIFIED"
    LEGAL_REQUEST_DRAFTED = "LEGAL_REQUEST_DRAFTED"
    LEGAL_REQUEST_STATUS_CHANGED = "LEGAL_REQUEST_STATUS_CHANGED"   # program Module 10 lifecycle
    HUMAN_APPROVAL_REQUIRED = "HUMAN_APPROVAL_REQUIRED"
    ADDITIONAL_EVIDENCE_RECEIVED = "ADDITIONAL_EVIDENCE_RECEIVED"
    EVIDENCE_VERIFIED = "EVIDENCE_VERIFIED"
    EVIDENCE_INTEGRITY_FAILED = "EVIDENCE_INTEGRITY_FAILED"     # program Module 11
    FINDINGS_VERIFIED = "FINDINGS_VERIFIED"                     # program Module 11
    LEGAL_HOLD_CHANGED = "LEGAL_HOLD_CHANGED"                   # program Module 11
    REPORT_GENERATED = "REPORT_GENERATED"
    REPORT_STATUS_CHANGED = "REPORT_STATUS_CHANGED"             # program Module 12 review lifecycle
    AGENT_EXECUTION_FAILED = "AGENT_EXECUTION_FAILED"
    WORKFLOW_COMPLETED = "WORKFLOW_COMPLETED"
    # lifecycle events for monitoring (Module 13 command centre)
    WORKFLOW_STARTED = "WORKFLOW_STARTED"
    AGENT_EXECUTION_STARTED = "AGENT_EXECUTION_STARTED"
    AGENT_EXECUTION_PROGRESS = "AGENT_EXECUTION_PROGRESS"
    AGENT_EXECUTION_COMPLETED = "AGENT_EXECUTION_COMPLETED"
    HUMAN_APPROVAL_DECIDED = "HUMAN_APPROVAL_DECIDED"
    # entity resolution (program Module 05)
    ENTITY_CREATED = "ENTITY_CREATED"
    ENTITY_UPDATED = "ENTITY_UPDATED"
    ENTITY_MATCH_PROPOSED = "ENTITY_MATCH_PROPOSED"
    ENTITY_CONFLICT_DETECTED = "ENTITY_CONFLICT_DETECTED"
    ENTITY_REVIEW_REQUIRED = "ENTITY_REVIEW_REQUIRED"
    ENTITY_MERGED = "ENTITY_MERGED"
    ENTITY_SPLIT = "ENTITY_SPLIT"


_COMMON = {"task_id", "step_id", "agent_id", "agent_version", "state", "reason", "summary", "attempt"}
PAYLOAD_KEYS: dict[EventType, set[str]] = {
    EventType.EVIDENCE_INGESTED: {"evidence_id", "job_id", "domain", "records_accepted"},
    EventType.EVIDENCE_VALIDATED: _COMMON | {"evidence_checked", "integrity_failures"},
    EventType.EVIDENCE_VERIFIED: _COMMON | {"evidence_checked", "integrity_failures"},
    EventType.FUSION_COMPLETED: _COMMON | {"fusion_run_version", "unchanged", "delta_counts"},
    EventType.ENTITY_RESOLUTION_COMPLETED: _COMMON | {"er_run_version", "unchanged"},
    EventType.GRAPH_UPDATED: _COMMON, EventType.BEHAVIOUR_ANALYSIS_COMPLETED: _COMMON,
    EventType.ANOMALY_DETECTED: _COMMON, EventType.TIMELINE_UPDATED: _COMMON,
    EventType.EVIDENCE_GAP_IDENTIFIED: _COMMON, EventType.REPORT_GENERATED: _COMMON,
    EventType.LEGAL_REQUEST_DRAFTED: _COMMON | {"drafts_created", "request_ids"},
    EventType.HUMAN_APPROVAL_REQUIRED: {"approval_id", "kind", "blocking", "task_id", "step_id", "expires_at"},
    EventType.HUMAN_APPROVAL_DECIDED: {"approval_id", "kind", "decision", "task_id", "decided_by"},
    EventType.ADDITIONAL_EVIDENCE_RECEIVED: {"evidence_ids"},
    EventType.AGENT_EXECUTION_FAILED: _COMMON | {"error_code", "retryable"},
    EventType.WORKFLOW_STARTED: {"name", "objective_sha256", "steps", "priority"},
    EventType.WORKFLOW_COMPLETED: {"name", "status", "outcome", "progress", "reason"},
    EventType.AGENT_EXECUTION_STARTED: _COMMON,
    EventType.AGENT_EXECUTION_PROGRESS: _COMMON | {"progress", "note"},
    EventType.AGENT_EXECUTION_COMPLETED: _COMMON | {"findings", "elapsed_seconds"},
}
_ENTITY = {"er_run_version", "entity_ids", "count", "chunk"}
PAYLOAD_KEYS.update({
    EventType.ENTITY_CREATED: _ENTITY, EventType.ENTITY_UPDATED: _ENTITY, EventType.ENTITY_MERGED: _ENTITY,
    EventType.ENTITY_SPLIT: _ENTITY, EventType.ENTITY_MATCH_PROPOSED: _ENTITY | {"review_ids"},
    EventType.ENTITY_CONFLICT_DETECTED: _ENTITY | {"conflict_ids"},
    EventType.ENTITY_REVIEW_REQUIRED: _ENTITY | {"review_ids"},
})
PAYLOAD_KEYS[EventType.GRAPH_UPDATED] = PAYLOAD_KEYS[EventType.GRAPH_UPDATED] | {"graph_version", "nodes", "edges",
                                                                                "delta_counts"}
PAYLOAD_KEYS[EventType.BEHAVIOUR_ANALYSIS_COMPLETED] = PAYLOAD_KEYS[EventType.BEHAVIOUR_ANALYSIS_COMPLETED] | {
    "behaviour_version", "subjects", "findings"}
PAYLOAD_KEYS[EventType.TIMELINE_UPDATED] = PAYLOAD_KEYS[EventType.TIMELINE_UPDATED] | {
    "timeline_version", "events", "conflicts", "gaps"}
PAYLOAD_KEYS[EventType.EVIDENCE_GAP_IDENTIFIED] = PAYLOAD_KEYS[EventType.EVIDENCE_GAP_IDENTIFIED] | {
    "gap_analysis_version", "gaps", "recommendations"}
PAYLOAD_KEYS[EventType.EVIDENCE_INTEGRITY_FAILED] = {"evidence_ids", "failures"}
PAYLOAD_KEYS[EventType.FINDINGS_VERIFIED] = _COMMON | {"report_version", "findings", "unsupported", "invalid_references",
                                                       "contradicted"}
PAYLOAD_KEYS[EventType.LEGAL_HOLD_CHANGED] = {"hold_id", "action", "scope"}
PAYLOAD_KEYS[EventType.REPORT_STATUS_CHANGED] = {"report_id", "report_number", "from_status", "to_status",
                                                 "report_version"}
PAYLOAD_KEYS[EventType.LEGAL_REQUEST_STATUS_CHANGED] = {"request_id", "request_number", "from_status", "to_status",
                                                        "request_version"}
PAYLOAD_KEYS[EventType.ANOMALY_DETECTED] = PAYLOAD_KEYS[EventType.ANOMALY_DETECTED] | {
    "anomaly_version", "anomalies", "new"}
PAYLOAD_KEYS[EventType.ENTITY_RESOLUTION_COMPLETED] = PAYLOAD_KEYS[EventType.ENTITY_RESOLUTION_COMPLETED] | \
    _ENTITY | {"mode"}
# Capability -> domain event announced when that capability completes.
COMPLETION_EVENTS = {
    "EVIDENCE_INTEGRITY_VERIFICATION": EventType.EVIDENCE_VERIFIED,
    "DIGITAL_FOOTPRINT_FUSION": EventType.FUSION_COMPLETED,
    "ENTITY_RESOLUTION": EventType.ENTITY_RESOLUTION_COMPLETED,
    "LINK_ANALYSIS": EventType.GRAPH_UPDATED,
    "BEHAVIOUR_ANALYSIS": EventType.BEHAVIOUR_ANALYSIS_COMPLETED,
    "ANOMALY_DETECTION": EventType.ANOMALY_DETECTED,
    "TIMELINE_RECONSTRUCTION": EventType.TIMELINE_UPDATED,
    "EVIDENCE_GAP_IDENTIFICATION": EventType.EVIDENCE_GAP_IDENTIFIED,
    "LEGAL_REQUEST_DRAFTING": EventType.LEGAL_REQUEST_DRAFTED,
    "FINDINGS_VERIFICATION": EventType.FINDINGS_VERIFIED,
    "FORENSIC_REPORTING": EventType.REPORT_GENERATED,
}


def _check_value(value, depth=0):
    if depth > 4:
        raise ValidationFailed("Event payload is nested too deeply")
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str) or len(k) > 64:
                raise ValidationFailed("Event payload keys must be short strings")
            _check_value(v, depth + 1)
    elif isinstance(value, list):
        if len(value) > 500:
            raise ValidationFailed("Event payload list is too long")
        for v in value:
            _check_value(v, depth + 1)
    elif isinstance(value, str):
        if len(value) > 4000:
            raise ValidationFailed("Event payload string is too long")
    elif value is not None and not isinstance(value, (int, float, bool)):
        raise ValidationFailed("Event payload values must be JSON primitives")


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(default_factory=lambda: f"EVT-{uuid.uuid4().hex[:20].upper()}")
    event_type: EventType
    case_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
    workflow_id: str | None = None
    source_agent: str = Field(min_length=1, max_length=64)
    timestamp: str = Field(default_factory=now_iso)
    evidence_refs: list[EvidenceRefModel] = Field(default_factory=list, max_length=200)
    correlation_id: str = Field(min_length=1, max_length=128)
    payload: dict = Field(default_factory=dict)
    schema_version: str = CONTRACT_SCHEMA_VERSION
    dedup_key: str | None = Field(default=None, max_length=256)

    @field_validator("payload")
    @classmethod
    def _payload(cls, value, info):
        _check_value(value)
        if len(canonical_json(value)) > MAX_PAYLOAD_BYTES:
            raise ValidationFailed("Event payload is too large")
        return value

    def validated(self) -> "Event":
        allowed = PAYLOAD_KEYS[self.event_type]
        extra = set(self.payload) - allowed
        if extra:
            raise ValidationFailed(f"Unexpected payload keys for {self.event_type.value}: {sorted(extra)}")
        if any(r.case_id != self.case_id for r in self.evidence_refs):
            raise ValidationFailed("Event cites evidence outside its case")
        return self


class EventBus:
    """Persistent case-scoped event log with deduplication and in-process subscribers."""

    def __init__(self, repository, audit):
        self.repository, self.audit = repository, audit
        self._subscribers: dict[str, dict[int, callable]] = {}
        self._sub_lock = threading.Lock()
        self._next = 0
        self.delivery_failures = 0

    def publish(self, event: Event) -> tuple[dict, bool]:
        """Store and deliver an event. Returns (stored_event, created); duplicates are not re-delivered."""
        event = Event.model_validate(event.model_dump()).validated()
        dedup = event.dedup_key or event.event_id
        db = self.repository.connection
        with self.repository.transaction():
            existing = db.execute("SELECT * FROM trinetra_events WHERE case_id=? AND dedup_key=?",
                                  (event.case_id, dedup)).fetchone()
            if existing:
                return self._row(existing), False
            prev = db.execute("SELECT event_hash FROM trinetra_events WHERE case_id=? ORDER BY seq DESC LIMIT 1",
                              (event.case_id,)).fetchone()
            prev_hash = prev["event_hash"] if prev else GENESIS
            refs = [r.model_dump(exclude_none=True) for r in event.evidence_refs]
            body = {"event_id": event.event_id, "event_type": event.event_type.value, "case_id": event.case_id,
                    "workflow_id": event.workflow_id, "source_agent": event.source_agent,
                    "timestamp": event.timestamp, "correlation_id": event.correlation_id, "dedup_key": dedup,
                    "evidence_refs": refs, "payload": event.payload, "schema_version": event.schema_version}
            event_hash = sha256_text(prev_hash + canonical_json(body))
            cur = db.execute("INSERT INTO trinetra_events (event_id, case_id, workflow_id, event_type, source_agent, "
                             "created_at, correlation_id, dedup_key, evidence_refs, payload, schema_version, "
                             "prev_hash, event_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (event.event_id, event.case_id, event.workflow_id, event.event_type.value,
                              event.source_agent, event.timestamp, event.correlation_id, dedup,
                              canonical_json(refs), canonical_json(event.payload), event.schema_version,
                              prev_hash, event_hash))
            stored = {**body, "seq": cur.lastrowid, "event_hash": event_hash}
        self._deliver(stored)
        return stored, True

    def _deliver(self, stored: dict):
        with self._sub_lock:
            targets = list(self._subscribers.get(stored["case_id"], {}).values())
        for callback in targets:
            try:
                callback(stored)
            except Exception:  # a failing observer never breaks the workflow
                self.delivery_failures += 1
                log.warning("event subscriber failed", extra={"event_type": stored["event_type"]})

    def subscribe(self, case_id: str, callback) -> int:
        """Register an in-process observer for one case (callers authorize the case first)."""
        with self._sub_lock:
            self._next += 1
            self._subscribers.setdefault(case_id, {})[self._next] = callback
            return self._next

    def unsubscribe(self, case_id: str, token: int) -> None:
        with self._sub_lock:
            self._subscribers.get(case_id, {}).pop(token, None)

    @staticmethod
    def _row(row) -> dict:
        return {"seq": row["seq"], "event_id": row["event_id"], "event_type": row["event_type"],
                "case_id": row["case_id"], "workflow_id": row["workflow_id"], "source_agent": row["source_agent"],
                "timestamp": row["created_at"], "correlation_id": row["correlation_id"],
                "dedup_key": row["dedup_key"], "evidence_refs": json.loads(row["evidence_refs"]),
                "payload": json.loads(row["payload"]), "schema_version": row["schema_version"],
                "event_hash": row["event_hash"]}

    def list(self, case_id: str, *, workflow_id: str | None = None, after_seq: int = 0, limit: int = 100) -> list[dict]:
        query, args = "SELECT * FROM trinetra_events WHERE case_id=? AND seq>?", [case_id, after_seq]
        if workflow_id:
            query, args = query + " AND workflow_id=?", args + [workflow_id]
        with self.repository.lock:
            rows = self.repository.connection.execute(query + " ORDER BY seq LIMIT ?", args + [limit]).fetchall()
        return [self._row(r) for r in rows]

    def verify_chain(self, case_id: str) -> bool:
        prev = GENESIS
        with self.repository.lock:
            rows = self.repository.connection.execute("SELECT * FROM trinetra_events WHERE case_id=? ORDER BY seq",
                                                      (case_id,)).fetchall()
        for row in rows:
            body = {"event_id": row["event_id"], "event_type": row["event_type"], "case_id": row["case_id"],
                    "workflow_id": row["workflow_id"], "source_agent": row["source_agent"],
                    "timestamp": row["created_at"], "correlation_id": row["correlation_id"],
                    "dedup_key": row["dedup_key"], "evidence_refs": json.loads(row["evidence_refs"]),
                    "payload": json.loads(row["payload"]), "schema_version": row["schema_version"]}
            if row["prev_hash"] != prev or sha256_text(prev + canonical_json(body)) != row["event_hash"]:
                return False
            prev = row["event_hash"]
        return True
