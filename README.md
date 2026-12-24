# TRINETRA

TRINETRA is an AI-assisted, multi-agent digital forensic investigation
platform built on the DFAP (Digital Footprint Fusion & Analysis Platform) code
base. DFAP's `dfap` Python package, CLI, legacy API, evidence identifiers and
frozen analytical contracts remain intact; TRINETRA services live in
`dfap/trinetra/`.

**Status: release candidate 1.0.0-rc1 (2026-12-24). Not declared production-ready.**

All 18 program modules are implemented. Validation results:
* the full quality gate ([docs/FINAL_TEST_REPORT.md](docs/FINAL_TEST_REPORT.md));
* a complete 21-step investigation of a fictional fraud case, through the API, in-process and in the container
  deployment.

It has been validated on synthetic data only and has no security certification. Read
[docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md) before any use with real evidence, which must be
authorized.

Start here:
* [architecture](docs/ARCHITECTURE.md) and [agents](docs/AGENT_ARCHITECTURE.md);
* [user guide](docs/USER_GUIDE.md), [API](docs/API_DOCUMENTATION.md), [developer guide](docs/DEVELOPER_GUIDE.md)
  and [deployment](docs/DEPLOYMENT_GUIDE.md);
* [security report](docs/SECURITY_REPORT.md), [benchmarks](docs/FINAL_BENCHMARK_REPORT.md),
  [DFAP → TRINETRA comparison](docs/DFAP_TO_TRINETRA_MIGRATION_REPORT.md) and [changelog](CHANGELOG.md).

**Implemented now:**
- **Universal Evidence Ingestion Engine:** CDR, IPDR, financial, social, device and network logs, email metadata and case exhibits, from CSV, TSV, JSON, JSON Lines, XLSX or log files.
- **Digital Footprint Fusion Agent (A12).**
- **Entity Resolution Agent (A03, Module 05).** Normalization, explained blocking, deterministic rules plus
  Fellegi-Sunter, six evidence outcomes, shared and reassigned identifier detection, reversible review
  decisions, incremental runs, and a queryable store and API.
- **Multi-AI Agent Orchestration Engine (Module 04).** Agent registry, DAG workflows, shared case
  context, events, human approvals, model gateway, REST API and a case-scoped live stream. It runs all
  ten catalogue agents ([docs/AGENT_ARCHITECTURE.md](docs/AGENT_ARCHITECTURE.md)).
- **Link Analysis Agent and knowledge graph (A04, Module 06).** A versioned, evidence-backed case graph,
  with centrality, communities, components, bounded queries, temporal views and a Cytoscape contract.
- **Behaviour Analysis Agent (A09, Module 07).** Evidence-referenced activity features per resolved entity,
  versioned baselines (or an explicit INSUFFICIENT_DATA), statistically tested changes, periodicity,
  recurring sequences and cross-domain co-variation, each with uncertainty and alternative
  explanations. It describes recorded activity only: no profiling, protected-trait inference or risk scoring.
- **Anomaly Detection Agent (A10, Module 08).** A registry of statistical, temporal, sequence, machine-learning
  and graph detectors, selected and thresholded by labeled evaluation. Each anomaly has a detector-native
  score (never a probability of misconduct), feature explanations, evidence references and alternative
  explanations, and goes to a human review queue with false-positive tracking.
- **Timeline Reconstruction Agent (A11, Module 09).** One evidence-referenced UTC timeline across sources that
  keeps each original timestamp, zone and precision, and states each event's uncertainty interval. It detects
  duplicate and conflicting reports, source clock offsets and DST-ambiguous local times, and keeps alternative
  timelines. It reports evidence gaps, with LDRA-shaped candidates for human review, and never invents events.
- **Legal Data Request Agent (A24 + A07, Module 10).** Finds missing and conflicting evidence and unresolved
  questions, and recommends minimum-scope requests tied to an objective and to evidence. It drafts versioned
  requests on administrator-managed, legally reviewed templates, and validates their scope and references.
  Requests go through human review and approval, with separation of duties, and are exported as JSON, PDF or
  DOCX marked DRAFT or APPROVED. TRINETRA never sends a request: issue is recorded after it happens outside
  TRINETRA. A lawfully obtained response is imported through M02 and triggers incremental analysis, and the
  history is hash-chained.
- **Evidence Verification Agent and chain of custody (A08, Module 11).** Streaming SHA-256 verification of
  originals, records and ingestion digests, with quarantine on failure. A per-case, hash-chained custody log
  (acquisition, upload, access, processing, transformation, transfer, export, retention, legal hold,
  disposition) with keyed checkpoints. Lineage from evidence to derived runs, findings and exports, with
  PROV-O and timeline re-execution. Findings verification (references and integrity, never factual
  accuracy); HMAC-tagged manifests and verifiable case bundles; retention policies, legal holds and
  two-person disposition. Hashing shows bytes are unchanged; it does not establish truth or admissibility.
- **Forensic Reporting Agent (A23, Module 12).** Evidence-grounded case reports assembled from the stored agent
  outputs: findings aggregated (duplicates merged, cross-agent conflicts kept), every statement classified
  (fact, hypothesis, conflict) and tied to citations validated against the evidence store, including a check
  that the identifiers a statement mentions occur in its cited records; unsupported statements are excluded
  and listed. Deterministic summaries, or optional model summaries validated sentence by sentence; knowledge
  graph, timeline and activity figures that mark inferred and uncertain content; versioned templates
  (technical, executive); investigator review, approval by a designated approver (the workflow's FINAL_REPORT
  checkpoint) and finalization; JSON, PDF and DOCX exports with the evidence manifest and role-based redaction
  applied before rendering. A report does not establish truth, guilt or admissibility.
- **Investigation Command Centre (Module 13).** A graphical interface on real TRINETRA data: dashboard, case
  management (assignments, objectives, notes, archival), evidence admission and ingestion with progress,
  hash verification and chain of custody, entity explorer with merge review, interactive knowledge graph
  (observed vs inferred), behaviour, anomaly, timeline, AI agent, legal request, report and audit centres,
  with case-scoped live updates, dark and light themes, responsive layout and keyboard access. Served by a
  dependency-free gateway (`node command-centre.js`); the legacy workspace stays at `/legacy/`.
- **AI Investigation Assistant (Module 14).** Case-scoped questions in the Command Centre (Assistant page):
  hybrid retrieval over the case's verified findings, records and evidence; approved read-only tools (graph
  paths and neighbours, transactions, timeline, anomalies, gaps, legal-request and report status) selected
  through the agent registry; every claim cited and integrity-checked, labelled fact, hypothesis, conflict,
  gap or status; insufficient evidence stated, never guessed; streamed progress; consequential actions only
  as proposals a human confirms. Works fully without a language model; a local or explicitly approved hosted
  model may word the summary under per-sentence validation. Decision support only.
- **Security and privacy (Module 15).** Optional TRINETRA accounts with scrypt passwords, TOTP MFA (required
  for approver, auditor and admin roles), expiring revocable sessions, lockout and throttling; a least-privilege
  RBAC matrix including an auditor role; AES-256-GCM encryption of evidence originals at rest; security headers,
  HTTPS options and rate limits; isolated, resource-limited file parsing; protected, verified backups; privacy
  inventory and retention maintenance. A self-assessment, not a certification.
- **Shared foundation:** configuration, logging, errors, migrations, case guard and agent registry.

- **Deployment (Module 17)** and **final integration (Module 18):** hardened Docker deployment,
  health and metrics, backups, and the 21-step end-to-end validation (`dfap/trinetra/demo/`).

Multimodal modules (document, image and audio/video analysis) are **planned, not implemented**. Workflows that
would need a missing capability end BLOCKED instead of claiming success.
Inputs must be authorised or synthetic; all tests use synthetic data only.

## Documentation

- [Architecture, audit findings, evidence schema, configuration](docs/ARCHITECTURE.md)
- [DFAP → TRINETRA module mapping](docs/MODULE_MAPPING.md)
- [Phased migration plan and compatibility notes](docs/MIGRATION_PLAN.md)
- [Baseline and regression test report](docs/BASELINE_TEST_REPORT.md)
- [HTTP API reference](docs/TRINETRA_API.md), [orchestration API](docs/api/ORCHESTRATION_API.md)
- [Agent orchestration](docs/architecture/AGENT_ORCHESTRATION.md), [agent interface](docs/architecture/AGENT_INTERFACE.md), [workflows](docs/architecture/INVESTIGATION_WORKFLOWS.md), [inter-agent communication](docs/architecture/INTER_AGENT_COMMUNICATION.md)
- [Entity resolution agent](docs/architecture/ENTITY_RESOLUTION_AGENT.md), [data model](docs/architecture/ENTITY_DATA_MODEL.md), [matching pipeline](docs/architecture/ENTITY_MATCHING_PIPELINE.md), [review workflow](docs/architecture/ENTITY_REVIEW_WORKFLOW.md), [API](docs/api/ENTITY_RESOLUTION_API.md)
- [Knowledge graph](docs/architecture/KNOWLEDGE_GRAPH.md), [Link Analysis Agent](docs/architecture/LINK_ANALYSIS_AGENT.md), [graph API](docs/api/GRAPH_API.md), [M06 test report](docs/testing/M06_TEST_REPORT.md)
- [Behaviour Analysis Agent](docs/architecture/BEHAVIOUR_ANALYSIS_AGENT.md), [behaviour API](docs/api/BEHAVIOUR_ANALYSIS_API.md), [M07 test report](docs/testing/M07_TEST_REPORT.md)
- [Anomaly Detection Agent](docs/architecture/ANOMALY_DETECTION_AGENT.md), [anomaly API](docs/api/ANOMALY_DETECTION_API.md), [M08 test report](docs/testing/M08_TEST_REPORT.md), [M08 model evaluation](docs/testing/M08_MODEL_EVALUATION.md)
- [Timeline Reconstruction Agent](docs/architecture/TIMELINE_RECONSTRUCTION_AGENT.md), [timeline API](docs/api/TIMELINE_API.md), [M09 test report](docs/testing/M09_TEST_REPORT.md)
- [Legal Data Request Agent](docs/architecture/LDRA.md), [legal request workflow](docs/architecture/LEGAL_REQUEST_WORKFLOW.md), [LDRA API](docs/api/LDRA_API.md), [M10 test report](docs/testing/M10_TEST_REPORT.md)
- [Evidence Verification Agent](docs/architecture/EVIDENCE_VERIFICATION_AGENT.md), [chain of custody](docs/architecture/CHAIN_OF_CUSTODY.md), [verification API](docs/api/EVIDENCE_VERIFICATION_API.md), [M11 test report](docs/testing/M11_TEST_REPORT.md)
- [Forensic Reporting Agent](docs/architecture/FORENSIC_REPORTING_AGENT.md), [reporting API](docs/api/REPORTING_API.md), [M12 test report](docs/testing/M12_TEST_REPORT.md)
- [Investigation Command Centre](docs/frontend/COMMAND_CENTRE.md), [design system](docs/frontend/DESIGN_SYSTEM.md), [user guide](docs/frontend/USER_GUIDE.md), [M13 test report](docs/testing/M13_TEST_REPORT.md)
- [AI Investigation Assistant](docs/architecture/AI_INVESTIGATION_ASSISTANT.md), [RAG pipeline](docs/architecture/RAG_PIPELINE.md), [assistant security](docs/security/AI_ASSISTANT_SECURITY.md), [M14 evaluation report](docs/testing/M14_EVALUATION_REPORT.md)
- [Threat model](docs/security/THREAT_MODEL.md), [security architecture](docs/security/SECURITY_ARCHITECTURE.md), [access control](docs/security/ACCESS_CONTROL.md), [privacy architecture](docs/security/PRIVACY_ARCHITECTURE.md), [M15 security assessment](docs/security/M15_SECURITY_ASSESSMENT.md)
- [Installation](docs/deployment/INSTALLATION_GUIDE.md), [Docker deployment](docs/deployment/DOCKER_DEPLOYMENT.md), [configuration](docs/deployment/CONFIGURATION_GUIDE.md), [administration](docs/deployment/ADMINISTRATOR_GUIDE.md), [disaster recovery](docs/deployment/DISASTER_RECOVERY.md), [M17 deployment report](docs/testing/M17_DEPLOYMENT_REPORT.md)
- [Module execution tracker](docs/MODULE_EXECUTION_TRACKER.md), test reports: [M04](docs/testing/M04_TEST_REPORT.md), [M05](docs/testing/M05_TEST_REPORT.md), [M05 benchmark](docs/testing/M05_BENCHMARK_REPORT.md)
- [Entity resolution benchmark (synthetic)](docs/benchmarks/trinetra_entity_resolution.json)
- [Fusion benchmark and calibration (synthetic)](docs/benchmarks/trinetra_fusion.json)
- [Target architecture: 30 modules, 23 specialist roles](docs/TRINETRA_ARCHITECTURE.md)
- [M01 adapter report](docs/TRINETRA_M01_REPORT.md), [foundation gate](docs/foundation/REPORT.md), [original WP1 docs](docs/WP1.md)

## Quick start (development)

```bash
uv venv venv --python 3.13 && uv pip install --python venv/bin/python -r requirements.txt
venv/bin/python -m pytest tests          # always target tests/ (scratch/ holds a repository copy)
venv/bin/python scripts/evaluate_trinetra_entity_resolution.py
```

Hosting the TRINETRA API requires real identity, case and admission-grant
adapters and an audit key:

```python
from dfap.trinetra.bootstrap import build_services
services = build_services(auth=my_auth_adapter, cases=my_case_adapter, grant_lookup=my_grants.get)
app = services.app()   # FastAPI app; TRINETRA_AUDIT_KEY must be set
```

`build_services` refuses the LDRM mock adapters unless `TRINETRA_DEMO_MODE=true`.

## Container deployment (single server)

```bash
deploy/setup.sh                 # owner-only secrets, data directories and .env
docker compose up -d --build    # api (internal network, no egress) + gateway on 127.0.0.1:8080
scripts/deploy_smoke_test.sh    # health, connectivity, protected metrics, egress blocked, backup
```

Synthetic demonstration: `docker compose -f docker-compose.demo.yml up -d --build` (127.0.0.1:8090).
The production entry point (`python -m dfap.trinetra.serve`) uses TRINETRA's local identity and case
management. TLS, alerting and hosted CI are documented but were not exercised on real infrastructure;
see the [M17 deployment report](docs/testing/M17_DEPLOYMENT_REPORT.md).
