# TRINETRA orchestration API

Base path `/api/trinetra/v1`, adapted from the proposed bare `/api/v1` so it cannot collide with the
legacy DFAP API (`dfap/api.py`), which is unchanged. Mounted by
`create_app(..., orchestration=services.orchestration)`; `build_services(...).app()` includes it.
OpenAPI: `GET /openapi.json` (tag `orchestration`).

Every route needs `Authorization: Bearer <credential>` (401 otherwise). Case data requires case
membership (403). Errors use `{"error": CODE, "detail": "...", "error_id"?}`. Requests are limited
per credential digest (`TRINETRA_API_RATE_PER_MINUTE`, 429). List endpoints use `offset` ≥ 0 and
`limit` 1–200.

## Agents

| Method & path | Who | Purpose |
|---|---|---|
| `GET /agents?capability=` | any authenticated user | Registry: spec, versions, status (`AVAILABLE`, `DISABLED`, `UNHEALTHY`, `PENDING_IMPLEMENTATION`), health, metrics |
| `GET /agents/{agent_id}` | authenticated | One agent |
| `GET /agents/{agent_id}/health` | authenticated | Runs the health check |
| `POST /agents/{agent_id}/enable` \| `/disable` | ADMIN role | `{"reason": "..."}`; append-only, audited |
| `POST /agents/{agent_id}/configuration` | ADMIN role | `{"config": {...}, "reason": "..."}`; validated by the agent before storing |
| `GET /orchestration/metrics` | ADMIN role | Per-agent metrics, queue depth, running tasks, event delivery failures, model usage |

## Workflows

| Method & path | Permission | Purpose |
|---|---|---|
| `GET /workflow-definitions` | authenticated | The four built-in DAGs |
| `POST /workflows` | `VERIFY_EVIDENCE` on the case | Start a workflow (201) |
| `GET /workflows?case_id=&status=&offset=&limit=` | `VERIFY_EVIDENCE` | List a case's workflows |
| `GET /workflows/{workflow_id}` | `VERIFY_EVIDENCE` | Status, outcome, progress, task-state counts, summary, `history_verified` |
| `POST /workflows/{workflow_id}/cancel` | human case member | `{"reason": "..."}`; 409 if already finished |
| `POST /workflows/{workflow_id}/retry` | human case member | Re-plan FAILED/BLOCKED steps (409 otherwise); a rejected approval is not undone |
| `GET /workflows/{workflow_id}/tasks` | `VERIFY_EVIDENCE` | Tasks with state, reason, agent, attempts, timings |
| `GET /workflows/{workflow_id}/results` | `VERIFY_EVIDENCE` | Validated agent outputs per step and the summary |
| `GET /workflows/{workflow_id}/events?after=&limit=` | `VERIFY_EVIDENCE` | Events after a sequence number (resync for live clients) |

Create request:

```json
POST /api/trinetra/v1/workflows
{"case_id": "CASE-2026-001", "workflow": "STANDARD_INVESTIGATION",
 "objective": "Correlate the seized handset with the bank transfers",
 "parameters": {}, "priority": 5, "idempotency_key": "case001-standard-0001"}
```

`parameters` may contain only `evidence_ids`, `gaps`, `max_merge_approvals` and `pinned_agents`.
Reusing an `idempotency_key` returns the original workflow; reusing it with a different body is 409.

Response (abridged, after completion):

```json
{"workflow_id": "WFL-…", "case_id": "CASE-2026-001", "status": "BLOCKED", "outcome": null,
 "progress": 0.4, "status_reason": "link_analysis: UNAVAILABLE: Link Analysis Agent: Not yet implemented …",
 "task_states": {"COMPLETED": 4, "BLOCKED": 6}, "history_verified": true,
 "summary": {"steps": [{"step_id": "footprint_fusion", "state": "COMPLETED",
                        "agent_id": "A12-DIGITAL-FOOTPRINT-FUSION", "attempts": 1, "findings": 8}, "…"],
             "unavailable_capabilities": [{"capability": "LINK_ANALYSIS", "required": true, "reason": "…"}],
             "findings_by_status": {"OBSERVED": 5, "UNCERTAIN": 3, "VERIFIED": 2},
             "limitations": ["Capabilities not executed because no operational agent exists: …"]}}
```

## Approvals

| Method & path | Who | Purpose |
|---|---|---|
| `GET /approvals?case_id=&status=&offset=&limit=` | case member with `VERIFY_EVIDENCE` or `AUTHORIZE_REQUEST` | `PENDING`, `APPROVED`, `REJECTED`, `EXPIRED` |
| `GET /approvals/{approval_id}` | same | Subject, subject SHA-256, evidence references, decision |
| `POST /approvals/{approval_id}/approve` | human; designated approver who is not the workflow initiator for `LEGAL_DATA_REQUEST`, `SENSITIVE_EVIDENCE_EXPORT`, `FINAL_REPORT` | `{"comment": "...", "expected_subject_sha256": "..."}` |
| `POST /approvals/{approval_id}/reject` | same | `{"comment": "..."}` |

Send `expected_subject_sha256`: if the subject changed since the reviewer saw it, the decision is
refused (409). Decisions are final (409 on a second decision or after expiry). Approving an
`AMBIGUOUS_ENTITY_MERGE` records an ER merge as the approver's own operation; it takes effect on the
next resolution run.

## Shared context

| Method & path | Purpose |
|---|---|
| `GET /cases/{case_id}/context?version=` | Snapshot (latest or a version) with `content_sha256` and `prev_sha256` |
| `GET /cases/{case_id}/context/history` | Versions, authors, reasons, hashes |

## Real-time stream

`WS /api/trinetra/v1/cases/{case_id}/stream`. Authenticate with the `Authorization` header or a
first message within 5 s:

```json
{"type": "auth", "token": "<credential>", "after": 0}
```

The server sends `{"type":"subscribed",...}`, then the backlog of `{"type":"event","event":{...}}`
after `after`, then live events for this case only. On authentication failure or revoked membership
it sends `{"type":"error","error":"ACCESS_DENIED"}` and closes with 4403.

## Python

```python
services = build_services(auth=host_auth, cases=host_cases, grant_lookup=grants.get,
                          request_service=ldrm.service)          # LDRM optional
wf = services.orchestration.engine.create_workflow(credential=token, request={...})
```
