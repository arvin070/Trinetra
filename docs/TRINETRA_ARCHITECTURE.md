# TRINETRA upgrade architecture and delivery ledger

Status: target architecture. Implemented so far: M01 adapter, universal ingestion engine (M01/M16),
agent contracts (M18), fusion agent A12 (M11), entity resolution agent A03 (M02) and the
orchestration engine with its registry, workflows, approvals and model gateway (M19, part of M17/M26;
program Module 04, see [architecture/AGENT_ORCHESTRATION.md](architecture/AGENT_ORCHESTRATION.md)) — see
[ARCHITECTURE.md](ARCHITECTURE.md) and [MODULE_MAPPING.md](MODULE_MAPPING.md).
This document is not a certification that 30 modules or 23 agents are operational.
Review date: 2026-12-20 (Asia/Kolkata).

## Compatibility and current findings

The Python namespace, DFAP UUID namespace, WP1.1 schema, Parquet columns, and
evidence identifiers remain unchanged. TRINETRA is the new product boundary.
Case scope is an enclosing contract: an evidence reference is resolved using
`(case_id, batch_id, event_id, sha256_hash)`, never an event ID alone.

Existing documentation uses M1–M4 both for work packages and architectural
modules. This plan uses architectural M01–M14 from `M1_RESEARCH_METHOD.md`,
`WP2.md`, `M3_RESEARCH_METHOD.md`, and the WP4 contracts. Work packages retain
their original names. No historical capability is considered newly validated
merely because an old audit says PASS.

Inspected: module layout, ingestion/validation/provenance/schema code, API routes,
LDRM identity/case/access/audit/storage interfaces, tests, dependency manifests,
frontend package manifest, local Ollama client, agent tool registry, inference
contract, event store, and upstream manifests. Inspection is not a complete
security audit of every legacy module. The legacy `/api/v1/ingest` route accepts
caller-specified directories; it is not mounted in the new application.
Existing mock identity and case adapters must not be mistaken for production
identity infrastructure. The frontend now has three synthetic-demo boundary tests; browser end-to-end coverage remains absent.
The foundation gate is documented in [foundation/REPORT.md](foundation/REPORT.md).
M15 remains unimplemented; this gate does not certify production readiness.

## Thirty architectural modules

“Existing; pending” means implementation exists but its TRINETRA acceptance gate
has not been evaluated. “Planned” means an architectural slot, not a working
feature. Modules are implemented and evaluated sequentially; this ledger does
not authorize marking a stub complete.

| ID | Responsibility | Reuse / integration point | Upgrade status |
|---|---|---|---|
| M01 | Trusted ingestion and source accountability | `ingestion.py`, `validation.py`, `provenance.py`; `trinetra/ingestion.py`, `trinetra/evidence/` | Universal engine implemented and tested |
| M02 | Entity resolution and ambiguity | `linkage.py`; `trinetra/resolution/` | Agent A03 implemented; synthetic evaluation recorded |
| M03 | Canonical events and temporal normalization | `schemas.py`, `pipeline.py`; `trinetra/evidence/schema.py`, `normalize.py` | Partial: TRINETRA evidence records carry normalized events and timestamps; the legacy WP1.1 event schema is not migrated |
| M04 | Temporal heterogeneous graph | `graph.py` | Existing; pending |
| M05 | Telecom and IPDR analytics | `features.py` | Existing; pending |
| M06 | Financial analytics | `features.py` | Existing; pending |
| M07 | Social interaction analytics | `features.py` | Existing; pending |
| M08 | Behavioral baselines | `m3/baseline.py`, `investigation/adaptive_baseline.py` | Existing; pending |
| M09 | Anomalies and explainability | `m3/anomaly.py`, `investigation/explainability.py` | Existing; pending |
| M10 | Temporal sequences and motifs | `m3/sequence.py`, `investigation/temporal_sequence.py` | Existing; pending |
| M11 | Cross-domain fusion and contradiction | `m3/fusion.py`, `investigation/evidential_conflict.py`; `trinetra/fusion/` | Agent A12 implemented and tested |
| M12 | Evidence lineage and forensic packets | `wp4/evidence.py`, `wp4/provenance.py`, `investigation/forensic_case_packet.py` | Existing; pending |
| M13 | Investigation workspace | `wp4/workspace.py`, `investigation/workspace.py` | Existing; pending |
| M14 | Grounded copilot | `investigation/copilot.py`, `investigation/agentic_orchestrator.py` | Existing; pending |
| M15 | Case identity, access, and capability policy | Reuse LDRM AuthAdapter, CaseAdapter, AccessPolicy | Planned |
| M16 | Evidence catalog and source admission | Extend M01 case envelope, retain original raw bytes | Implemented (`trinetra_evidence`, admission grants) |
| M17 | Shared local LLM gateway | Adapt `investigation/ollama_client.py`; one process-wide scheduler | Planned |
| M18 | Specialist agent registry and typed messages | Explicit capabilities, input/output contracts, versions | Contracts and closed registry implemented |
| M19 | Master orchestrator | Reuse closed deterministic tool registry and state transitions | Planned |
| M20 | Independent claim verification | Reference resolution, source support, contradictions, abstention | Planned |
| M21 | Persistent investigation memory | Case-scoped records, provenance, revisions and deletion policy | Planned |
| M22 | Case-scoped retrieval | Deterministic lexical retrieval first; optional bounded embeddings | Planned |
| M23 | Document and OCR intelligence | Page/region references, original files, approved local parsers | Planned |
| M24 | Image and visual evidence intelligence | Region references, original metadata, uncertainty | Planned |
| M25 | Audio and video intelligence | Timecode references, transcript uncertainty, bounded jobs | Planned |
| M26 | Human review and sensitive-operation approvals | Reuse LDRM approval and dispatch guards; exact action binding | Planned |
| M27 | Audit and execution isolation | Reuse transactional journal; restricted tool invocations | Planned |
| M28 | Resource scheduling and model lifecycle | Memory budgets, one LLM request, deadlines, cancellation | Planned |
| M29 | Unified TRINETRA API and workspace UI | M01 opt-in API as first slice; migrate legacy UI incrementally | Planned |
| M30 | Evaluation, reproducibility, and operations | Existing gates plus per-module negative and regression suites | Planned |

## Twenty-three specialist roles and one master

These are proposed roles, not 23 loaded models or implemented agents. Each will
use M17; deterministic tools compute scores and references. The master in M19
is separate from the following 23 specialists. It schedules approved tool calls
and never independently determines guilt, makes accusations, or authorizes an
external action.

| Agent | Role | Primary modules |
|---|---|---|
| A01 | Source admission and ingestion review | M01, M16 |
| A02 | Data quality and accountability | M01, M03 |
| A03 | Entity ambiguity review | M02 |
| A04 | Graph relationships | M04 |
| A05 | Telecom analysis | M05 |
| A06 | Network-session analysis | M05 |
| A07 | Financial analysis | M06 |
| A08 | Social interaction analysis | M07 |
| A09 | Behavioral baselines | M08 |
| A10 | Anomaly explanation | M09 |
| A11 | Timeline and temporal sequence analysis | M03, M10 |
| A12 | Cross-domain synthesis | M11 |
| A13 | Contradiction review | M11, M20 |
| A14 | Provenance review | M12 |
| A15 | Case retrieval | M22 |
| A16 | Document and OCR review | M23 |
| A17 | Image evidence review | M24 |
| A18 | Audio evidence review | M25 |
| A19 | Video evidence review | M25 |
| A20 | Memory curation | M21 |
| A21 | Independent claim verification | M20 |
| A22 | Human-review preparation | M26 |
| A23 | Grounded report drafting | M12, M14 |

## Required contracts for subsequent modules

Every invocation must carry a host-authenticated principal, case scope, allowed
capabilities, request ID, resource budget, and explicit input references.
Documents and model responses remain data. They cannot introduce tool names,
credentials, permissions, filesystem paths, or executable code.

Findings must carry their own identifiers, case ID, tool/model version, evidence
references, and an epistemic status: OBSERVED, INFERRED, UNCERTAIN, or
CONTRADICTED. Observed describes what an artifact contains, not proof of a
real-world allegation. Missing references cause abstention. No synthetic score,
relationship, identity, or placeholder evidence may fill a missing result.

M20 must resolve references independently of the generating agent and check the
actual source/tool output. The generating model's self-assessment is not
verification. Semantic uncertainty must remain explicit even when hashes and
references are valid. Verification and human approval are distinct operations.

Memory and retrieval must enforce case and permission filters before selection,
not filter leaked output afterward. Derived memory records retain source refs,
versions, and supersession status. Revocation applies to subsequent reads.

M17/M28 target one loaded local model and one generation at a time, bounded
contexts/output tokens, bounded queues, and timeout/cancellation. Optional ML,
OCR, transcription, and visual models must load on demand, not together at
startup. Actual RTX 3050 VRAM capacity must be measured before selecting a model
profile. No GPU performance or 12 GB end-to-end memory claim has been validated.

## Sequential acceptance procedure

For each module: read existing code/contracts/tests; document gaps and proposed
files; implement an adapter or targeted fix; run unit, integration, negative,
and regression tests with authorised data; record actual performance where
applicable; document API changes and limitations; evaluate acceptance before
starting the next module. A failed or blocked gate remains visible. A registry
entry, UI card, mock test, or successful import is not functional acceptance.

Implemented modules are listed in the table above. The master orchestrator,
the other 21 specialists and modules M04–M10, M12–M15, M17 and M19–M30 remain outstanding. Product-wide case isolation, independent
claim verification, multimodal inference, memory, and the unified UI are not
claimed complete.
