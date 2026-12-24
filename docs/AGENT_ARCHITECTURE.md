# TRINETRA agent architecture (release candidate 1.0.0-rc1)

TRINETRA runs specialist agents under one orchestration engine. The agents are deterministic analyses
(statistics, graph algorithms, rules). They do not use a language model, and none of them can approve, send
or sign anything. Consequential steps wait for a designated human.

The AI Investigation Assistant is the investigator-facing conversational interface. It reads the agents'
stored outputs and calls read-only agent tools. It is **not** an agent in the orchestration catalogue.

Verified on 2026-12-24 by the M18 end-to-end run ([FINAL_TEST_REPORT.md](FINAL_TEST_REPORT.md)): every
agent below ran through orchestration on the fictional fraud case, both in-process and in the container
deployment.

## Agents

| # | Agent (catalogue id) | Capability | Code | Main output (versioned, hashed) | Human control | Detailed design |
|---|---|---|---|---|---|---|
| 01 | Digital Footprint Fusion Agent (`A12-DIGITAL-FOOTPRINT-FUSION`) | `DIGITAL_FOOTPRINT_FUSION` | `dfap/trinetra/fusion/`, `agents/fusion_agent.py` | Fusion run: confirmed / inferred / candidate / contradicted correlations | Correlation reviews | [ARCHITECTURE.md §7](ARCHITECTURE.md), [benchmark](benchmarks/trinetra_fusion.json) |
| 02 | Entity Resolution Agent (`A03-ENTITY-RESOLUTION`) | `ENTITY_RESOLUTION` | `dfap/trinetra/resolution/` | Entities, candidate matches, conflicts, review queue | Merges and splits; `AMBIGUOUS_ENTITY_MERGE` approvals | [architecture/ENTITY_RESOLUTION_AGENT.md](architecture/ENTITY_RESOLUTION_AGENT.md) |
| 03 | Link Analysis Agent (`A04-LINK-ANALYSIS`) | `LINK_ANALYSIS` | `dfap/trinetra/graph/` | Versioned knowledge graph and analytics | — (read-only analysis) | [architecture/LINK_ANALYSIS_AGENT.md](architecture/LINK_ANALYSIS_AGENT.md) |
| 04 | Behaviour Analysis Agent (`A09-BEHAVIOUR-ANALYSIS`) | `BEHAVIOUR_ANALYSIS` | `dfap/trinetra/behaviour/` | Per-subject activity features and findings | — | [architecture/BEHAVIOUR_ANALYSIS_AGENT.md](architecture/BEHAVIOUR_ANALYSIS_AGENT.md) |
| 05 | Anomaly Detection Agent (`A10-ANOMALY-DETECTION`) | `ANOMALY_DETECTION` | `dfap/trinetra/anomaly/` | 8 detectors; each anomaly with features, alternatives and evidence references | Anomaly reviews | [architecture/ANOMALY_DETECTION_AGENT.md](architecture/ANOMALY_DETECTION_AGENT.md) |
| 06 | Timeline Reconstruction Agent (`A11-TIMELINE-RECONSTRUCTION`) | `TIMELINE_RECONSTRUCTION` | `dfap/trinetra/timeline/` | UTC timeline with uncertainty, conflicts, clock offsets | — | [architecture/TIMELINE_RECONSTRUCTION_AGENT.md](architecture/TIMELINE_RECONSTRUCTION_AGENT.md) |
| 07 | Legal Data Request Agent (`A07-LEGAL-DATA-REQUEST`), with its Evidence Gap Identification component (`A24-EVIDENCE-GAP-IDENTIFICATION`) | `LEGAL_REQUEST_DRAFTING`, `EVIDENCE_GAP_IDENTIFICATION` | `dfap/trinetra/ldra/` | Gap analysis, recommendations, draft requests (template-bound) | Legal review and approval; issue is **manual and outside TRINETRA**; responses imported only against an issued request | [architecture/LDRA.md](architecture/LDRA.md) |
| 08 | Evidence Verification Agent (`A08-EVIDENCE-VERIFICATION`) | `EVIDENCE_INTEGRITY_VERIFICATION`, `FINDINGS_VERIFICATION` | `dfap/trinetra/custody/`, `orchestration/adapters.py` | Integrity results, verified findings, contradictions, custody and manifests | Legal holds, dispositions | [architecture/EVIDENCE_VERIFICATION_AGENT.md](architecture/EVIDENCE_VERIFICATION_AGENT.md) |
| 09 | Forensic Reporting Agent (`A23-FORENSIC-REPORTING`) | `FORENSIC_REPORTING` | `dfap/trinetra/reporting/` | Draft report: every statement classified (fact, inference, hypothesis, conflict, observation) and cited | Investigator review, then legal approval, then supervisor finalization; the `FINAL_REPORT` checkpoint | [architecture/FORENSIC_REPORTING_AGENT.md](architecture/FORENSIC_REPORTING_AGENT.md) |
| 10 | Multi-AI Orchestration Agent (the orchestration engine) | Workflow DAGs, scheduling, retries, approvals, impact analysis | `dfap/trinetra/orchestration/` | Workflows, tasks, results, events (hash-chained history) | Approval checkpoints; cancel and retry | [architecture/AGENT_ORCHESTRATION.md](architecture/AGENT_ORCHESTRATION.md) |
| — | AI Investigation Assistant (interface, not a catalogue agent) | Grounded question answering over one case | `dfap/trinetra/assistant/` | Answers with claims, citations, contradictions, tool trace | Proposes actions only; humans confirm | [architecture/AI_INVESTIGATION_ASSISTANT.md](architecture/AI_INVESTIGATION_ASSISTANT.md) |

The catalogue numbers (`A03`, `A12`, …) come from the 30-module target architecture
([TRINETRA_ARCHITECTURE.md](TRINETRA_ARCHITECTURE.md)); the list numbers 01–10 follow the program specification.

**Registered state** (production entry point, 2026-12-24): 10 catalogue entries, all `AVAILABLE` and enabled,
none with pending capabilities. The ten entries are the nine specialists above plus the gap-identification
component of LDRA. The orchestration engine is the runtime, not a catalogue entry.

## How the agents work together

```
evidence admission (human) ─▶ ingestion + normalization ─▶ STANDARD_INVESTIGATION workflow
  integrity_validation ─▶ footprint_fusion ─▶ entity_resolution ─▶ link_analysis ─▶ behaviour_analysis ─▶ anomaly_detection ─┐
                                        └──────────────▶ timeline_reconstruction ──────────────────────────────────────────┤
                                                                                     findings_verification ◀───────────────┘
                                                                                     forensic_reporting ─▶ FINAL_REPORT checkpoint (human)
gap analysis ─▶ LDRA draft ─▶ legal review (human) ─▶ export ─▶ manual issue (human, outside TRINETRA)
  ─▶ response import ─▶ INCREMENTAL_EVIDENCE_ANALYSIS (fusion ─▶ impact analysis ─▶ only affected agents)
```

**Built-in workflows:** `dfap/trinetra/orchestration/workflows.py` defines `STANDARD_INVESTIGATION`,
`FINANCIAL_EVIDENCE_ANALYSIS`, `EVIDENCE_GAP_RESOLUTION` and `INCREMENTAL_EVIDENCE_ANALYSIS`. Each is a
validated DAG; the definition hash is stored with each workflow.

**Contract.** Every catalogue agent implements `InvestigationAgent` (`orchestration/agent.py`):
* typed input and output;
* the required permission;
* a health check;
* findings that carry `evidence_refs` (evidence id, record id, row hash).

Results are stored with input and output digests. The orchestrator authorizes each task against the case
(`CaseGuard`), so an agent cannot read another case.

**Communication.** Agents do not call each other. They exchange data through versioned stored outputs and
the shared case context, and the orchestrator passes upstream result ids as inputs. Events (task state,
approvals) feed the realtime stream (SSE, or WebSocket where the server supports it).

**Error handling.**
* Timeouts, bounded retries and per-case concurrency limits apply.
* When a required step fails, the workflow is `FAILED` or `BLOCKED`, never reported as success.
* Optional steps (for example, link analysis in incremental runs) can fail without hiding the failure.
* Each detector reports `INSUFFICIENT_DATA` instead of guessing. This was observed in the M18 run:
  `LOCAL_OUTLIER_FACTOR` reported "12 subjects with ≥ 30 events; 15 needed".

**Audit.**
* Every task start and finish, approval, disable and enable, and every result is written to the HMAC-chained
  audit journal and the case custody log.
* Agents can be disabled and enabled by administrators, with a reason; this is audited.

## Layering note (architectural consistency)

Two agent layers exist, and they are not duplicates:

* `dfap/trinetra/agents/base.py` (Module 01) is the grounded-claim agent base that the fusion and entity resolution
  services call internally.
* `orchestration/agent.py` (Module 04) is the orchestration contract that every catalogue agent implements; the
  adapters in `orchestration/adapters.py` wrap the services.

Only fusion and ER use the first layer. Unifying them would be a refactor without functional gain at this stage;
it is listed in [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md).
