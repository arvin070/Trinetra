# TRINETRA Multi-AI Agent Orchestration Engine (Module 04)

Status: implemented and validated, 2026-12-23. Code: `dfap/trinetra/orchestration/`.
Related: [Agent interface](AGENT_INTERFACE.md) ·
[Workflows](INVESTIGATION_WORKFLOWS.md) ·
[Inter-agent communication](INTER_AGENT_COMMUNICATION.md) ·
[API](../api/ORCHESTRATION_API.md) · [Test report](../testing/M04_TEST_REPORT.md).

## 1. What existed before M04 (analysis)

| Area | Existing component | Decision |
|---|---|---|
| Agent contract | `dfap/trinetra/agents/base.py`: `BaseAgent`, `AgentRegistry`, `validate_result` (M01–M03) | Kept unchanged; M04 adds a richer pydantic contract and wraps the existing agents with adapters |
| Legacy orchestration | `investigation/agentic_orchestrator.py`: `ClosedDFAPToolRegistry` (16 tools over the legacy workspace, one duplicated `_tool_adaptive_baseline`), `AgentState` | Left in place for the legacy copilot; not reused because its tools read the legacy workspace, not case-scoped TRINETRA evidence |
| Fusion | `FusionService` / A12 (M03) | Integrated through `DigitalFootprintFusionAgentAdapter` |
| Entity resolution | `EntityResolutionService` / A03 | Integrated through `EntityResolutionAgentAdapter` |
| Legal requests | LDRM `RequestService` (draft → legal review → authorization → signature → dispatch) | Integrated through `LegalDataRequestAgent`, which may only create DRAFTs |
| Link, behaviour, anomaly, timeline, report analytics | `graph.py`, `m3/baseline.py`, `m3/anomaly.py`, `investigation/temporal_sequence.py`, `forensic_case_packet.py` | Registered as **PENDING_IMPLEMENTATION**: they read WP1.1 Parquet/WP2 feature tables or legacy workspace cases, not TRINETRA records, so calling them on a case would need a migration first |
| Task execution | Ingestion engine thread pool + bounded queue | Same pattern reused (thread pool, bounded capacity) |
| Events | `investigation/event_sourcing.py` (JSONL identity decisions, no case isolation) | Not suitable; events use the shared SQLite repository |
| Audit | LDRM `JournalAuditAdapter` (HMAC chain) | Reused for every orchestration action |
| Access | `CaseGuard` over LDRM `AccessPolicy` | Reused; added `require_principal` (re-authorize by user id) and `authenticate` |
| LLM | `investigation/ollama_client.py` | Wrapped by `OllamaProvider` in the model gateway |
| Real-time | Node `socketHandler.js`: Socket.IO broadcasting telemetry with `cors: '*'` and no authentication | Not used for case data; FastAPI serves an authenticated, case-scoped WebSocket instead (see §6) |

Baseline before M04: **1016 passed** (`venv/bin/python -m pytest tests`, 667.7 s), covering M01–M03.

## 2. Framework evaluation

LangGraph, Celery, Redis and similar were evaluated and **not introduced**:

* Workflows are small DAGs (≤ 50 steps) on one host; scheduling needs a priority queue, a deadline and a retry timer, all of which the standard library provides.
* Workflow state must commit in the same SQLite transaction as the audit record and evidence references it governs; an external broker would split that transaction.
* The deployment profile is a single laptop or workstation with a local model; extra services add attack surface and operations cost without benefit.
* Planning is deterministic. An LLM-driven graph framework is unnecessary for choosing agents from declared capabilities.

No new dependency was added in M04.

## 3. Architecture

```mermaid
flowchart LR
  subgraph API["FastAPI /api/trinetra/v1"]
    R[REST routes] --- WS[WebSocket /cases/{id}/stream]
  end
  R --> E[OrchestrationEngine]
  WS --> B[EventBus]
  E --> C[AgentCatalog]
  E --> L[WorkflowLibrary + validate_dag]
  E --> X[InvestigationContextStore]
  E --> B
  E --> P[ApprovalService]
  E --> Q[(PriorityQueue + workers)]
  Q --> A1[A08 Evidence Verification]
  Q --> A2[A12 Fusion adapter] --> FS[FusionService]
  Q --> A3[A03 ER adapter] --> ERS[EntityResolutionService]
  Q --> A4[A07 LDRA] --> LDRM[LDRM RequestService: DRAFT only]
  C -.pending.-> PX[A04 Link · A09 Behaviour · A10 Anomaly · A11 Timeline · A23 Report · A24 Gap]
  E --> G[(SQLite: workflows, tasks, results, history, events, context, approvals)]
  E --> J[LDRM audit journal]
  M[ModelGateway] -.only for agents that declare uses_model.-> Q
```

Components:

| Module | Responsibility |
|---|---|
| `contracts.py` | pydantic data contracts: specs, inputs, outputs, findings, approvals, workflow definitions, states |
| `agent.py` | `InvestigationAgent` lifecycle, `ExecutionContext`, cooperative cancellation, output validation |
| `registry.py` | `AgentCatalog`: registration, versions, capability selection, enable/disable/configure (append-only, admin only), health, metrics, dependency validation |
| `adapters.py` | Operational adapters (A12, A03, A08, A07) and the pending-capability registrations |
| `workflows.py` | The four built-in workflows and DAG validation (duplicates, unknown deps, self-loops, cycles, size limit) |
| `engine.py` | Planning, scheduling, parallel/sequential execution, timeouts, retries, approvals, cancellation, recovery, summaries, hash-chained history |
| `context.py` | Versioned shared context with optimistic concurrency, fact/hypothesis/contradiction separation, retention |
| `events.py` | Validated, deduplicated, hash-chained events and case-scoped subscribers |
| `approvals.py` | Human approval checkpoints bound to an exact subject hash |
| `models.py` | Provider-independent model gateway with transmission restrictions and injection defences |
| `api.py` | REST routes, rate limiting and the WebSocket stream |

## 4. Execution model

```mermaid
stateDiagram-v2
  [*] --> PENDING: planned (agent selected)
  [*] --> BLOCKED: required capability unavailable / permission missing
  [*] --> SKIPPED: optional capability unavailable
  PENDING --> WAITING_FOR_DEPENDENCY
  WAITING_FOR_DEPENDENCY --> QUEUED: all deps COMPLETED/SKIPPED
  PENDING --> QUEUED
  WAITING_FOR_DEPENDENCY --> BLOCKED: a dependency FAILED/BLOCKED/CANCELLED
  QUEUED --> RUNNING: compare-and-set claim (no duplicate execution)
  RUNNING --> COMPLETED
  RUNNING --> WAITING_FOR_APPROVAL: checkpoint or blocking approval request
  WAITING_FOR_APPROVAL --> COMPLETED: approved by an authorized human
  WAITING_FOR_APPROVAL --> BLOCKED: rejected / expired
  RUNNING --> RETRYING: timeout or transient error, attempts left
  RETRYING --> QUEUED: backoff timer
  RUNNING --> FAILED: non-retryable error or attempts exhausted
  RUNNING --> CANCELLED
  QUEUED --> CANCELLED
```

1. **Request.** `create_workflow` authenticates the bearer credential and authorizes `VERIFY_EVIDENCE` on the case. It validates the request (pydantic, plain-text objective, allow-listed parameters, 64 KiB cap), enforces capacity (global, per case, queue), honours an idempotency key, and plans one task per step.
2. **Planning** is deterministic. Each AGENT step selects the highest-version operational, enabled, healthy agent providing the capability (or a pinned version). The requester must hold that agent's permission on the case (least privilege), or the task is BLOCKED with `PERMISSION_REQUIRED`.
3. **Advancing.** `_advance` (one transaction) propagates blocks and failures, queues ready tasks by priority, finalizes terminal workflows and enforces the workflow deadline and approval expiry.
4. **Execution.** A worker claims the task with `UPDATE … WHERE state='QUEUED' AND attempts=n-1`, then re-authorizes the principal; revoked access fails closed. It runs the agent in a watched thread with a deadline and validates the output contract and grounding. The result is stored immutably, folded into the shared context, events are published, approvals requested, and the evidence ids read are audited.
5. **Failure handling.** Timeouts and transient errors (connection, OS, SQLite busy, capacity) retry with exponential backoff up to `max_attempts`. Validation, authorization, not-found, integrity and conflict errors do not retry. Failures block dependents and are reported per step.
6. **Finalization.** The workflow outcome is:
   * FAILED if a required step failed;
   * BLOCKED if a required step is blocked, for example because its agent is unavailable or an approval was rejected or expired;
   * CANCELLED if cancelled;
   * otherwise COMPLETED, with `outcome=COMPLETED_WITH_LIMITATIONS` when an optional step did not run.
   A workflow that needs an unavailable agent therefore never claims success.
7. **Recovery.** On start, RUNNING/QUEUED/RETRYING tasks of unfinished workflows return to PENDING with their used attempts counted, so a crash loop ends in FAILED, and the workflows resume. Agents are idempotent: fusion and ER return the existing version when inputs are unchanged.

Loop and resource protections: DAG validation, attempt caps, a workflow deadline, and per-task timeouts capped by the agent's declared `max_seconds`. Output is limited (`TRINETRA_MAX_AGENT_OUTPUT_BYTES`, 5,000 findings, 200 references each) and workflows are limited per case and globally. Agents get no orchestrator or registry handle, so they cannot call agents or start workflows.

## 5. Shared investigation context

`trinetra_context_snapshots` holds one immutable JSON snapshot per version per case, SHA-256 chained.

* **Sections:**
  * Workflow inputs: objectives, principals.
  * Evidence: inventory (ids, hashes, domains, integrity), normalized evidence counts.
  * Analysis results: entities (ER run version and resolved ids), relationships (fusion run version and candidate correlation ids), graph references, timeline, anomalies, evidence gaps.
  * Findings: facts (OBSERVED/VERIFIED), hypotheses (INFERRED/UNCERTAIN), contradictions (kept, never dropped).
  * Records: investigator feedback, agent outputs, workflows, approvals.
* **References only:** raw content keys (`raw`, `raw_fields`, `record`, …) are rejected, and the size limit is 4 MiB.
* **Concurrent updates:** `update(expected_version=…)` raises `SourceConflict` if another writer committed first. `update_with_retry` re-reads and re-applies the change.
* **Access:** reads require case authorization, and a case's context never contains another case's ids.
* **Retention:** snapshots past `retain_until` (`TRINETRA_CONTEXT_RETENTION_DAYS`) are pruned, except the latest, and every pruning is audited.

## 6. Real-time monitoring

`WS /api/trinetra/v1/cases/{case_id}/stream`:

* **Authentication:** an `Authorization` header, or a first message `{"type":"auth","token":"…","after":<seq>}` within 5 s, for browsers.
* **Authorization:** case membership is checked before subscribing, and re-checked at least every 5 s and on each event. Revocation sends `{"type":"error","error":"ACCESS_DENIED"}` and closes with code 4403.
* **Delivery:** the server first sends `subscribed`, then the backlog after `after`, then live events for that case only. A slow consumer loses the oldest messages and can resync with `GET /workflows/{id}/events?after=`.

The Node Socket.IO server is unchanged: it broadcasts to anyone and must not carry case data. Module 13 (Command Centre) should relay this WebSocket per user, or add handshake authentication to Socket.IO, rather than broadcast.

## 7. Security and observability

| Control | Implementation |
|---|---|
| Authentication / case authorization | Every route and stream; tasks re-authorize at execution time |
| Least privilege | Agents declare one permission; the requester must hold it on the case. LDRA needs `CREATE_REQUEST` |
| Human approval | Approvals bound to the subject SHA-256. Humans only. Legal requests, sensitive exports and final reports need a designated approver who did not start the workflow. Decisions are final; requests expire |
| Tamper evidence | Hash-chained workflow history and events (`history_verified`, `verify_chain`), immutable results/snapshots/approvals via SQLite triggers, and LDRM HMAC audit journal entries for every create, decision, control, access and finish |
| Evidence access tracking | `AGENT_EVIDENCE_ACCESS` audit event per task with the evidence ids read |
| Logging | Structured JSON logs with `case_id`, `workflow_id`, `task_id` context; the existing redaction filter masks secrets and bearer tokens. Logs and events carry ids and hashes, never record content |
| Metrics | Per agent: executions, completions, failures, timeouts, cancellations, failure rate, mean/max duration, CPU seconds, output bytes. Also queue depth, running tasks, event delivery failures and model usage (`GET /orchestration/metrics`, admin) |
| Limits | API rate limit per credential digest, capacity limits (429), timeouts, output and context size caps |
| External transmission | No agent may declare external transmission. The model gateway refuses evidence to unapproved external providers |
| Prompt injection | Evidence is passed to models as delimited data with a random boundary, and injection patterns (including forged boundaries) are flagged. Model output must validate against a schema and may cite only supplied evidence ids. The model has no tools |

## 8. Configuration

| Variable | Default | Meaning |
|---|---|---|
| `TRINETRA_ORCHESTRATION_WORKERS` | 2 | Concurrent agent tasks |
| `TRINETRA_ORCHESTRATION_QUEUE_SIZE` | 64 | Queue depth above which new workflows get 429 |
| `TRINETRA_MAX_ACTIVE_WORKFLOWS` / `_PER_CASE` | 16 / 4 | Running workflows |
| `TRINETRA_MAX_TASKS_PER_WORKFLOW` | 50 | DAG size |
| `TRINETRA_TASK_TIMEOUT_SECONDS` | 300 | Default task deadline (capped by the agent's declared maximum) |
| `TRINETRA_WORKFLOW_TIMEOUT_SECONDS` | 3600 | Whole-workflow deadline |
| `TRINETRA_MAX_TASK_ATTEMPTS` / `TRINETRA_RETRY_BACKOFF_SECONDS` | 3 / 1.0 | Retry policy (exponential) |
| `TRINETRA_MAX_AGENT_OUTPUT_BYTES` | 4 MiB | Per-task output cap |
| `TRINETRA_APPROVAL_TTL_HOURS` | 72 | Approval expiry |
| `TRINETRA_CONTEXT_RETENTION_DAYS` | 365 | Context snapshot retention |
| `TRINETRA_API_RATE_PER_MINUTE` | 120 | Per-credential request rate |
| `TRINETRA_LOCAL_MODEL` (falls back to `OLLAMA_MODEL`) | unset | Local model name; no model is configured unless set |
| `TRINETRA_MODEL_TIMEOUT_SECONDS` | 60 | Model call deadline |
| `TRINETRA_APPROVED_EXTERNAL_MODEL_PROVIDERS` | empty | Comma-separated provider names allowed to receive evidence |

Composition: `build_services(...)` builds the orchestrator automatically. Pass `request_service=` to wire LDRM for the LDRA.

## 9. Known limitations

* Five of the nine named agents are not implemented: Link Analysis, Behaviour Analysis, Anomaly Detection, Timeline Reconstruction and Forensic Reporting. Two capabilities are also pending: Findings Verification (claim checking) and Evidence Gap Identification. They are registered as PENDING_IMPLEMENTATION, so the standard and financial workflows end **BLOCKED** at the first missing step.
* Real agents that share the case database serialize on the single shared SQLite connection (`repository.lock`), so DAG parallelism helps them only outside database work. In M04, fusion ran beside ER and measured 1.97 s wall time against 0.41 s CPU. Since Module 05, ER runs after fusion by design. True parallelism needs separate connections or WAL readers.
* Timeouts are cooperative: Python threads cannot be killed. A timed-out agent is marked FAILED and its late result discarded, but its thread runs to completion. Fusion and ER do not poll the cancellation token mid-run.
* Identity and case adapters are still the LDRM mocks in tests; production adapters are M15 in the architecture plan.
* The model gateway is implemented and tested with test providers, but no registered agent uses a model yet. Ollama reports output tokens but not prompt tokens, so input tokens and cost are left unknown rather than estimated.
* The Node Socket.IO frontend is not yet connected to the authenticated stream (planned for Module 13).
* Rate limiting is in-process (per worker process).
