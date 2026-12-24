# TRINETRA inter-agent communication

Code: `dfap/trinetra/orchestration/events.py`, `context.py`, `engine.py`.

Agents never call each other. Information moves in three ways, all through the orchestrator:

1. **Structured inputs.** A task's `AgentInput.upstream` holds every completed ancestor's summary, artifacts and finding stubs.
2. **Shared context.** Each completed task's output is folded into the versioned, case-scoped context.
3. **Events.** State changes and domain results are published to the case's event log, which the API and WebSocket stream read.

```mermaid
sequenceDiagram
  participant W as Worker
  participant F as A12 Fusion
  participant B as EventBus
  participant C as Context
  participant R as A03 ER / downstream
  W->>F: execute(context, AgentInput{upstream: integrity})
  F-->>W: AgentOutput (validated)
  W->>W: store immutable result, audit evidence access
  W->>B: AGENT_EXECUTION_COMPLETED, FUSION_COMPLETED
  W->>C: merge(findings -> facts / hypotheses / contradictions)
  W->>R: AgentInput{upstream: {EVIDENCE_INTEGRITY_VERIFICATION, DIGITAL_FOOTPRINT_FUSION}}
```

## Event envelope

| Field | Meaning |
|---|---|
| `event_id` | `EVT-…` |
| `event_type` | See below |
| `case_id`, `workflow_id` | Scope; subscribers only ever receive their own case |
| `source_agent` | Agent id or `TRINETRA-ORCHESTRATOR` |
| `timestamp` | UTC ISO-8601 |
| `evidence_refs[]` | Evidence references; must belong to `case_id` |
| `correlation_id` | Workflow id by default; per-task correlation is `workflow:step:attempt` |
| `payload` | Validated per event type (key allow-list, JSON primitives, depth ≤ 4, lists ≤ 500, strings ≤ 4000, ≤ 16 KiB) |
| `schema_version` | `trinetra.orchestration.v1` |
| `dedup_key` | Idempotency key, unique per case |
| `seq`, `event_hash` | Order and SHA-256 chain link (`prev_hash` + canonical body) |

Event types: `EVIDENCE_INGESTED`, `EVIDENCE_VALIDATED`, `FUSION_COMPLETED`,
`ENTITY_RESOLUTION_COMPLETED`, `GRAPH_UPDATED`, `BEHAVIOUR_ANALYSIS_COMPLETED`, `ANOMALY_DETECTED`,
`TIMELINE_UPDATED`, `EVIDENCE_GAP_IDENTIFIED`, `LEGAL_REQUEST_DRAFTED`, `HUMAN_APPROVAL_REQUIRED`,
`ADDITIONAL_EVIDENCE_RECEIVED`, `EVIDENCE_VERIFIED`, `REPORT_GENERATED`, `AGENT_EXECUTION_FAILED`,
`WORKFLOW_COMPLETED`. Monitoring events: `WORKFLOW_STARTED`, `AGENT_EXECUTION_STARTED`,
`AGENT_EXECUTION_PROGRESS`, `AGENT_EXECUTION_COMPLETED`, `HUMAN_APPROVAL_DECIDED`.

`GRAPH_UPDATED`, `BEHAVIOUR_ANALYSIS_COMPLETED`, `ANOMALY_DETECTED`, `TIMELINE_UPDATED`,
`EVIDENCE_GAP_IDENTIFIED` and `REPORT_GENERATED` are defined and mapped to their capabilities. They
are emitted only once those agents exist.

## Guarantees

* **Validation.** Payloads and evidence content are untrusted data. Unknown payload keys, nested objects beyond depth 4, non-JSON values, oversized payloads and references to another case are rejected.
* **Deduplication.** `UNIQUE(case_id, dedup_key)`. Publishing an existing key returns the stored event (`created=False`) and is not re-delivered. The engine derives keys such as `{task}:{attempt}:completed`, so retries and recovery cannot double-announce.
* **Failure handling.**
  * A failing subscriber is isolated (logged and counted in `event_delivery_failures`) and never breaks a workflow.
  * A rejected engine event is logged and the workflow continues.
  * Events are persisted before delivery, so an observer that misses a live message can resync with `GET /workflows/{id}/events?after=<seq>`.
* **Tamper evidence.** Events are append-only (SQLite triggers) and hash-chained per case (`EventBus.verify_chain`).
* **Isolation.** Subscriptions are registered per case after authorization. The WebSocket stream re-checks membership while open.
