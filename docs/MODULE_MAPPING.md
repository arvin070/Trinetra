# DFAP → TRINETRA module mapping

Module IDs follow [TRINETRA_ARCHITECTURE.md](TRINETRA_ARCHITECTURE.md). "Reused" means
the TRINETRA implementation calls the DFAP code directly; "Existing" means the
DFAP implementation stands in for the module but has not yet passed a TRINETRA
acceptance gate; "New" means added in `dfap/trinetra/`.

| TRINETRA module | DFAP code | TRINETRA implementation | Status |
|---|---|---|---|
| M01 Trusted ingestion | `dfap/ingestion.py`, `validation.py`, `provenance.py` | `trinetra/ingestion.py` (M01 adapter), `trinetra/evidence/engine.py` | **Implemented** (universal engine, this increment) |
| M02 Entity resolution | `dfap/linkage.py` (`EntityResolver`, `StreamingProbabilisticEntityResolver`, `_jaro_winkler_sim`) | `trinetra/resolution/` + agent A03 | **Implemented** (program Module 05: normalization, blocking, rules + Fellegi-Sunter, outcomes, review, incremental, store; reuses `dfap.linkage`) |
| M03 Canonical events / time | `dfap/schemas.py`, `pipeline.py`, `wp4/timeline.py`, `investigation/temporal_sequence.py` | `trinetra/evidence/schema.py`, `normalize.py`; `trinetra/timeline/` + agent A11 (program Module 09) | **Partial**: timestamps normalized at ingestion; the unified case timeline (time-zone, precision and uncertainty model, conflicts, clock offsets, gaps) is implemented and reuses `OrderingBasis` and `TemporalSemantics`; WP1.1 event schema frozen and not migrated; legacy `wp4/timeline.py` kept unchanged |
| M04 Temporal graph | `dfap/graph.py` (igraph + SQLite WAL) | `trinetra/graph/` + agent A04 (program Module 06) | **Implemented** (igraph reused; WP4 Cytoscape serializer reused) |
| M05 Telecom / IPDR analytics | `dfap/features.py` | — | Existing |
| M06 Financial analytics | `dfap/features.py` | — | Existing |
| M07 Social analytics | `dfap/features.py` | — | Existing |
| M08 Behavioral baselines | `dfap/m3/baseline.py`, `investigation/adaptive_baseline.py` | `trinetra/behaviour/` + agent A09 (program Module 07) | **Implemented** (reuses `EntityBaselineService` robust z; features, baselines, change points, periodicity, sequences) |
| M09 Anomalies / explainability | `dfap/m3/anomaly.py`, `investigation/explainability.py`, `graph_ml/explainer.py` | `trinetra/anomaly/` + agent A10 (program Module 08) | **Implemented** (reuses `robust_z_score` and the IsolationForest configuration; registry of 12 detectors, review queue, model records, drift) |
| M10 Sequences / motifs | `dfap/m3/sequence.py`, `investigation/temporal_sequence.py`, `temporal_motif_discovery.py` | — | Existing |
| M11 Fusion / contradiction | `dfap/m3/fusion.py` (`dempster_shafer_combine`), `investigation/cross_domain_fusion.py`, `evidential_conflict.py` | `trinetra/fusion/` + agent A12 | **Implemented** (reuses Dempster-Shafer combiner; case calibration and labeled benchmark) |
| M12 Evidence lineage / packets | `dfap/wp4/evidence.py`, `wp4/provenance.py`, `investigation/forensic_case_packet.py` | `trinetra/custody/` + agent A08 v2 (program Module 11): custody chain, lineage with PROV-O (reuses `W3CProvenanceBuilder` URIs), manifests, bundles, retention | **Implemented**; forensic reports in `trinetra/reporting/` + agent A23 (program Module 12) |
| M13 Workspace | `dfap/wp4/workspace.py`, `investigation/workspace.py`, `api_workspace.py` | — | Existing (demo) |
| M14 Grounded copilot | `investigation/copilot.py`, `agentic_orchestrator.py`, `ollama_client.py` | `trinetra/assistant/` (program Module 14: case-scoped RAG over TRINETRA findings and records, approved tools via the M04 registry, M12 citation grounding, M04 model gateway, Command Centre chat page); legacy copilot kept unchanged | **Implemented** (TRINETRA assistant); legacy copilot unchanged |
| M15 Case identity / access | LDRM `AuthAdapter`, `CaseAdapter`, `AccessPolicy` | `trinetra/access.py` (`CaseGuard`) | Partial — guard implemented; production identity adapter not configured |
| M16 Evidence catalog / admission | M01 `AdmissionGrant` | `trinetra_evidence`, admission checks in `access.py` | **Implemented** |
| M17 Local LLM gateway | `investigation/ollama_client.py` | `trinetra/orchestration/models.py` (`ModelGateway`, `OllamaProvider`) | **Partial**: gateway, transmission policy and injection defences; used only by the optional, validated report summary (program Module 12) |
| M18 Agent registry / typed messages | `ClosedDFAPToolRegistry` | `trinetra/agents/base.py`; `trinetra/orchestration/contracts.py`, `registry.py`, `events.py` | **Implemented** (pydantic contracts, versioned registry, typed events) |
| M19 Master orchestrator | `agentic_orchestrator.py` | `trinetra/orchestration/engine.py`, `workflows.py`, `context.py` (program Module 04) | **Implemented**; legacy 16 tools not migrated |
| M20 Claim verification | — | `trinetra/custody/service.py` findings verification (program Module 11) | **Partial**: references and integrity are verified; factual accuracy is not |
| M21 Investigation memory | `investigation/event_sourcing.py` | — | Planned |
| M22 Case retrieval | `investigation/search.py` | — | Planned |
| Forensic reporting | `investigation/forensic_case_packet.py`, `case_export.py` (legacy workspace cases) | `trinetra/reporting/` + agent A23 (program Module 12); reuses the M10 document writers (`docformat.py`), M11 verification, M04 gateway and approvals | **Implemented** (aggregation, citations, summaries, figures, templates, review, redacted exports) |
| M23–M25 Document, image, audio/video | — | — | Planned |
| M26 Human review / approvals | LDRM approvals, dispatch guard | Fusion reviews, ER operations, admission grants, `trinetra/orchestration/approvals.py`, `trinetra/ldra/` request review and approval (program Module 10) | Partial (workflow checkpoints and legal-request review implemented) |
| M26 report review | — | `trinetra/reporting/service.py` (investigator review, designated approval, finalization) | **Implemented** (program Module 12) |
| Legal data requests (LDRA) | LDRM `dfap/ldrm_subsystem` (provider registry, dispatch, responses) and M04 A07 | `trinetra/ldra/` + agents A24 and A07 (program Module 10); reuses LDRM `ScopeValidator`, enums and permissions | **Implemented** (preparation, review, manual-issue record, response import); LDRM dispatch kept unchanged and never called |
| M27 Audit / isolation | LDRM `JournalAuditAdapter` | Reused for every TRINETRA action | **Implemented** for TRINETRA services |
| M28 Resource scheduling | — | Bounded ingestion pool and queue; orchestration capacity, timeouts, one local model slot | Partial |
| M29 Unified API / UI | `api.py`, `api_workspace.py`, Node frontend | `trinetra/api.py`, `bootstrap.py`; Investigation Command Centre (`frontend/.../command-centre/`, `gateway.js`, `trinetra/command/`, program Module 13) on real TRINETRA data; legacy UI kept at `/legacy/` | **Implemented** (Command Centre); legacy workspace unchanged |
| M30 Evaluation / operations | Existing gates, `scripts/` | ER and fusion evaluation scripts and benchmarks; new test suites | Partial |

## Agents

| Agent | Descriptor ID | Module | Status |
|---|---|---|---|
| Entity Resolution Agent | `A03-ENTITY-RESOLUTION` | M02 | Implemented |
| Digital Footprint Fusion Agent | `A12-DIGITAL-FOOTPRINT-FUSION` | M11 | Implemented |
| Remaining 21 specialists and the master orchestrator | — | see TRINETRA_ARCHITECTURE.md | Planned |

## Domain coverage of the ingestion engine

| Domain | Typical sources | Actor identifiers | Target identifiers |
|---|---|---|---|
| `CDR` | operator call records | caller phone, IMEI, IMSI, device | callee phone |
| `IPDR` | session records | subscriber, source IP, IMEI | destination IP |
| `FINANCIAL` (legacy `BANK`) | bank / UPI transactions | debit account, registered phone/email, IP | credit account |
| `SOCIAL` | platform exports | handle (platform-scoped), linked phone/email, IP | target handle |
| `DEVICE_LOG` | syslog, endpoint logs | device, hostname, username, MAC, IP | — |
| `NETWORK_LOG` | firewall / web access logs | source IP, username | destination IP |
| `EMAIL` | mail metadata | sender address (+ display name), sender IP | To / Cc / Bcc addresses |
| `CASE_EVIDENCE` | investigator exhibit registers | identifiers listed on the exhibit | — |
