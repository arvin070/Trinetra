# TRINETRA API documentation (release candidate 1.0.0-rc1)

**Base path:** `/api/trinetra/v1`.

**Inventory:** counted from the production application (`python -m dfap.trinetra.serve`) on 2026-12-24.
* **199** HTTP operations under the base path, plus 1 WebSocket (`/cases/{case_id}/stream`).
* Operational endpoints outside it: `/health/live`, `/health/ready`, `/metrics`.

**Machine-readable schema:** FastAPI generates the OpenAPI document at `/openapi.json` (interactive at `/docs`
and `/redoc`). The container gateway proxies only `/api/trinetra/*`, so those pages are reachable only inside the
deployment network.

## Conventions

| Topic | Rule |
|---|---|
| Authentication | `Authorization: Bearer <session token>` from `POST /auth/login` (username, password and, where required, a TOTP code). Sessions are restricted until a forced password change or MFA enrolment is done. |
| Authorization | The role decides *what* a user may do (permission matrix in `dfap/trinetra/security/rbac.py`); case membership decides *where*. A case the user is not assigned to answers 403 or 404. |
| Errors | JSON body `{"error", "detail", "error_id"}`. Status codes: 401, 403, 404, 409 (state conflict or stale `expected_version`), 422 (validation), 429 (rate limit, with `Retry-After`), 503 (`DATABASE_UNAVAILABLE`). No stack traces. |
| Concurrency | Mutations of versioned documents (reports, legal requests) take `expected_version`. |
| Uploads | Raw bytes (`application/octet-stream`) with metadata in the query string; never server paths. |
| Rate limits | Per client, per sign-in and per credential (configurable; see [deployment/CONFIGURATION_GUIDE.md](deployment/CONFIGURATION_GUIDE.md)). |
| Compression | gzip for responses of 1 KiB and over, except authentication routes and event streams. |
| Exports | Integrity headers: `X-Document-SHA256`, `X-Content-SHA256` and `X-Document-State` (legal requests); `x-trinetra-report-state`, `x-trinetra-redaction` and `x-trinetra-document-sha256` (reports). |

## Operations by area

| Area | Operations | Reference |
|---|---:|---|
| Case-scoped (`/cases/{case_id}/…`): evidence, admissions, records, fusion, entities, graph, behaviour, anomalies, timeline, verification, LDRA, reports, assistant, context, notes, members | 154 | Per-module references below |
| Workflows and orchestration (`/workflows`, `/workflow-definitions`, `/orchestration`) | 10 | [api/ORCHESTRATION_API.md](api/ORCHESTRATION_API.md) |
| Approvals (`/approvals`) | 4 | [api/ORCHESTRATION_API.md](api/ORCHESTRATION_API.md) |
| Agents (`/agents`) | 6 | [api/ORCHESTRATION_API.md](api/ORCHESTRATION_API.md) |
| Authentication and the current user (`/auth`, `/me`) | 7 | [security/ACCESS_CONTROL.md](security/ACCESS_CONTROL.md) |
| Administration and security (`/admin`, `/security`, `/retention-policy`, `/audit`) | 10 | [deployment/ADMINISTRATOR_GUIDE.md](deployment/ADMINISTRATOR_GUIDE.md) |
| LDRA templates (`/ldra/templates`) | 3 | [api/LDRA_API.md](api/LDRA_API.md) |
| Report templates (`/report-templates`) | 3 | [api/REPORTING_API.md](api/REPORTING_API.md) |
| Command Centre and assistant shared routes | 2 | [frontend/COMMAND_CENTRE.md](frontend/COMMAND_CENTRE.md) |

## Per-module references

* Ingestion, evidence, records, fusion: [TRINETRA_API.md](TRINETRA_API.md)
* Entity resolution: [api/ENTITY_RESOLUTION_API.md](api/ENTITY_RESOLUTION_API.md)
* Knowledge graph: [api/GRAPH_API.md](api/GRAPH_API.md)
* Behaviour: [api/BEHAVIOUR_ANALYSIS_API.md](api/BEHAVIOUR_ANALYSIS_API.md)
* Anomalies: [api/ANOMALY_DETECTION_API.md](api/ANOMALY_DETECTION_API.md)
* Timeline: [api/TIMELINE_API.md](api/TIMELINE_API.md)
* LDRA: [api/LDRA_API.md](api/LDRA_API.md)
* Evidence verification and custody: [api/EVIDENCE_VERIFICATION_API.md](api/EVIDENCE_VERIFICATION_API.md)
* Reporting: [api/REPORTING_API.md](api/REPORTING_API.md)
* Orchestration: [api/ORCHESTRATION_API.md](api/ORCHESTRATION_API.md)
* Assistant: [architecture/AI_INVESTIGATION_ASSISTANT.md](architecture/AI_INVESTIGATION_ASSISTANT.md)

## Worked example

`dfap/trinetra/demo/final_validation.py` is an executable example of the whole API. It drives the complete
21-step investigation through these endpoints, as the Command Centre does, and checks every response.

## Compatibility

The legacy DFAP APIs (`dfap.api`, `dfap.api_workspace`) and CLIs remain in place unchanged. The legacy demo API
stays disabled unless demo mode is set. The LDRM lawful-request API (`dfap/ldrm_subsystem`) is unchanged and is
used underneath TRINETRA's audit.
