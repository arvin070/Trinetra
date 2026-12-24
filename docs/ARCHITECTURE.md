# TRINETRA architecture

TRINETRA is the product built on the DFAP code base. The `dfap` Python package,
its CLI (`main.py`, `dfap-cli`, `python -m dfap.wp4.cli`), the legacy FastAPI
app (`dfap.api`) and every frozen evidence identifier remain in place. New
TRINETRA code lives in `dfap/trinetra/` and is opt-in. Reviewed 2026-12-22.

Companion documents: [MODULE_MAPPING.md](MODULE_MAPPING.md) maps DFAP code to
TRINETRA modules, [MIGRATION_PLAN.md](MIGRATION_PLAN.md) is the phased
roadmap, [BASELINE_TEST_REPORT.md](BASELINE_TEST_REPORT.md) records measured
test results and [TRINETRA_API.md](TRINETRA_API.md) is the HTTP reference.
The earlier ledger [TRINETRA_ARCHITECTURE.md](TRINETRA_ARCHITECTURE.md) (30 modules,
23 specialist roles) remains the target-state catalogue.

## 0. Final architecture (release candidate 1.0.0-rc1, 2026-12-24)

Sections 1–8 below are the Module 01 audit and design record (2026-12-22), kept as history. This section
describes the platform as built and validated in Modules 01–18.

```
Browser ── Investigation Command Centre (13 pages, ES modules, CSP)
   │  HTTPS (reverse proxy or gateway TLS)
Gateway (Node, no npm packages): static files + same-origin proxy of /api/trinetra/* only
   │  internal network (no internet egress)
API (FastAPI, python -m dfap.trinetra.serve)
   ├─ security: local identity + TOTP, RBAC × case membership (CaseGuard), rate limits, headers, gzip
   ├─ evidence engine: admission bound to SHA-256 → sandboxed parsing → normalization (trinetra.evidence.v1)
   ├─ orchestration engine: workflows (DAG), approvals, retries, impact analysis, event stream (SSE/WebSocket)
   │    └─ agents: fusion A12, entity resolution A03, link analysis A04, behaviour A09, anomaly A10,
   │       timeline A11, evidence verification A08, LDRA A07 + gap identification A24, reporting A23
   ├─ assistant: case-scoped retrieval, claim/citation verification, deterministic or approved local model
   ├─ custody: chain of custody, manifests, lineage, reproducibility, legal holds
   └─ ops: /health/live, /health/ready, /metrics (token or auditor)
Storage: one SQLite database (WAL, synchronous=FULL), 17 checksummed migrations
   ├─ evidence originals sealed with AES-256-GCM (TRNENC1, key ring with rotation)
   ├─ records, versioned agent outputs with input/output SHA-256, workflows, approvals, reports, requests
   └─ HMAC-chained audit journal (LDRM JournalAuditAdapter, incremental verification)
Backups: encrypted, signed manifest, verified restore (every original re-hashed)
```

| Concern | Decision |
|---|---|
| Deployment unit | API and gateway containers; optional Ollama (`ai` profile) and backup job (`ops` profile) ([DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md)) |
| Storage | SQLite as the single transactional store for evidence, analyses and audit. Integrity and custody stay atomic. The price is one writer and no high availability. |
| Agents | Deterministic analyses with explicit minimums. No agent can approve, send or sign ([AGENT_ARCHITECTURE.md](AGENT_ARCHITECTURE.md)). |
| Humans in the loop | Evidence admission, entity merges, legal request approval and manual issue, report approval and finalization, workflow checkpoints |
| External transmission | None by default. Legal requests are exported, never sent. Hosted models only with an explicit approval setting and the egress override. |
| Compatibility | The DFAP package, CLIs, legacy APIs (disabled by default) and the legacy UI (`/legacy`, off in production images) remain |

Validation: [FINAL_TEST_REPORT.md](FINAL_TEST_REPORT.md), [SECURITY_REPORT.md](SECURITY_REPORT.md),
[FINAL_BENCHMARK_REPORT.md](FINAL_BENCHMARK_REPORT.md). Limits: [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md).
API: [API_DOCUMENTATION.md](API_DOCUMENTATION.md).

## 1. Repository audit (Module 01, 2026-12-22 — historical)

| Layer | Location | What it is |
|---|---|---|
| Backend (Python 3.13, FastAPI) | `dfap/` — 58,241 lines in 222 files (including 4,675 lines in `dfap/trinetra/`) | WP1 ingestion/linkage, graph, M3 analytics, WP4 evidence, investigation layer M8–M14, LDRM |
| TRINETRA services | `dfap/trinetra/` | Case-scoped ingestion engine, fusion agent, entity resolution agent, shared foundation |
| Legacy APIs | `dfap/api.py`, `dfap/api_workspace.py` | Research/demo API; disabled unless `DFAP_DEMO_MODE`/`TRINETRA_DEMO_MODE` is true |
| Authenticated LDRM | `dfap/ldrm_subsystem/` | Lawful data request lifecycle, identity/case/access/audit adapters, SQLite, HMAC audit journal |
| Frontend | `frontend/chandiger hackathon/dfap-prototype/` | Express + Socket.IO static workspace (vanilla JS); demo-labelled |
| CLI | `main.py`, `dfap-cli`, `dfap/wp4/cli.py`, `dfap/investigation/cli_*.py`, `dfap/experiments/cli_*.py` | Pipeline modes, investigation console, research harnesses |
| Databases | SQLite (LDRM + TRINETRA tables, persistent graph WAL), Parquet outputs, JSONL event logs, DuckDB (Splink) | |
| AI / ML | Splink 4 Fellegi-Sunter linkage, scikit-learn (IsolationForest, HistGradientBoosting), STUMPY motifs, DTW, GraphSAGE/TGN (torch-geometric), SHAP, local Ollama (`qwen3-fast:8b` observed) | |
| Tests | `tests/` (71 test modules), Node `node --test` (3 tests) | |

### Weaknesses found

| Area | Finding | Status after this increment |
|---|---|---|
| Security | Legacy API had no authentication; workspace API seeds mock identities; `/api/v1/ingest` accepts caller-chosen paths | Legacy API stays disabled by default; all new routes require bearer auth + case membership, accept bytes not paths |
| Security | `api_workspace.py` advances LDRM lifecycle with a hard-coded `WARRANT-2026-LDRM` | **Open** — demo-only path, listed for M26 replacement |
| Security | Saved temporal model loads with pickle-style loading (`dfap/models/temporal_model.py`) | **Open** — trusted local artifacts only |
| Security | Frontend inserts backend/model text with `innerHTML` | **Open** — demo-only; M29 |
| Duplication | Five ingestion paths (`dfap/ingestion.py`, `dfap/ldrm/ingestion.py`, LDRM ingestion adapter, `trinetra/ingestion.py`, new engine) | New engine is the TRINETRA path; WP1 parser kept for frozen artifacts |
| Duplication | Three fusion implementations (`m3/fusion.py`, `investigation/cross_domain_fusion.py`, `investigation/cross_domain.py`) | Fusion agent reuses `m3.fusion.dempster_shafer_combine`; others untouched |
| Duplication | `_tool_adaptive_baseline` defined twice in `agentic_orchestrator.py` (second shadows first) | **Open** — behaviour-preserving cleanup deferred to M19 |
| Robustness | 128 `except Exception` blocks, 1 bare `except` in `dfap/` | New code uses the central hierarchy; legacy blocks unchanged |
| Configuration | `os.getenv` scattered across modules; no secret policy | `dfap/trinetra/config.py` centralizes `TRINETRA_*` with `DFAP_*` fallbacks |
| Logging | `print` statements and ad-hoc `logging` | `dfap/trinetra/log.py`: JSON logs, context IDs, credential redaction |
| Determinism | WP1 finding IDs use `uuid4`; provenance ledger bytes differ per run | Unchanged (frozen contract); TRINETRA IDs are UUID5-deterministic |
| Tests | Suite writes to tracked `data/` files; a copied repository under `scratch/` breaks bare `pytest` collection | **Open** — run `pytest tests`; restore `data/` after runs (see baseline report) |
| Incomplete | 23-agent runtime, master orchestrator, verifier, memory, multimodal modules | Only A03 and A12 are implemented; rest remain planned |

## 2. Layered design

```
           host identity / case authority / admission grants (trusted adapters)
                                   │
 HTTP  ──►  dfap.trinetra.api  (bearer auth, request IDs, central error mapping)
                                   │
          ┌────────────────────────┼─────────────────────────┐
          ▼                        ▼                         ▼
 UniversalIngestionEngine     FusionService             EntityResolutionService
 (M01/M16)                    └► A12 Fusion Agent       └► A03 Entity Resolution Agent
          │                        │  (AgentRegistry: closed, authorizing, grounding)
          ▼                        ▼                         ▼
   trinetra.evidence.v1 records ──► versioned, immutable runs + append-only reviews/operations
          │
 SQLiteRepository (shared transaction) + JournalAuditAdapter (HMAC chain)  ◄── reused from LDRM
```

* **Foundation** — `config.py` (settings), `log.py` (structured logging),
  `errors.py` (exception hierarchy + FastAPI handlers), `db.py` (checksummed
  migrations in `migrations/`), `access.py` (case guard over LDRM
  `AccessPolicy`), `bootstrap.py` (composition from settings).
* **Agents** — `agents/base.py` defines `AgentDescriptor`, `AgentContext`,
  `AgentResult`, `Claim`, `EvidenceRef`, `EpistemicStatus` and the closed
  `AgentRegistry`. The registry authorizes every invocation against the case
  and runs `validate_result`, which downgrades any claim lacking evidence
  references to `ABSTAINED` and rejects evidence from another case. Future
  specialists (A01–A23) plug in by implementing `BaseAgent.run`.
* **Evidence** — one common schema, `trinetra.evidence.v1`, consumed by all
  downstream agents (see §4).
* **Determinism over LLMs** — ingestion, normalization, fusion and resolution
  are deterministic algorithms. No language model is called by these modules.

## 3. Cross-cutting rules enforced in code

| Rule | Mechanism |
|---|---|
| Case-level access control | `CaseGuard.require` (auth + permission + membership + active case) on every service call; queries always filter by `case_id` |
| Chain of custody | Original bytes stored once per (case, SHA-256); DB triggers forbid update/delete; every read re-hashes; processing history + HMAC audit events per step |
| Human approval | Admission grants bind exact bytes, case, filename and interpretation and need a human designated approver; reviews, merges, splits and cross-case comparisons require a human principal |
| No fabrication | Missing values stay missing with a status; ambiguous dates/currencies are not guessed; uncalibrated belief is labelled `UNCALIBRATED`; claims without evidence abstain |
| No external transmission | No network calls in TRINETRA modules; CORS wildcard refused by configuration |
| No hard-coded secrets | Audit key only from `TRINETRA_AUDIT_KEY` / host secret manager; `repr` hides it |

## 4. Common evidence schema (`trinetra.evidence.v1`)

| Field | Meaning |
|---|---|
| `record_id`, `case_id`, `evidence_id`, `record_index`, `pointer` | Deterministic IDs and the row/line/sheet in the original source |
| `domain`, `event_type` | `CDR`, `IPDR`, `FINANCIAL`, `SOCIAL`, `DEVICE_LOG`, `NETWORK_LOG`, `EMAIL`, `CASE_EVIDENCE` |
| `occurred_at`, `timestamp{original,status,note}` | UTC ISO-8601; status `OK`, `ASSUMED` (declared zone or naive), `MISSING` |
| `identifiers[]` | `{type, value (normalized), original, field, source_field, role ACTOR/TARGET/ATTRIBUTE, status, note}` |
| `names[]` | Person / organization names with the same structure; e-mail display names flagged "not verified identity" |
| `amount` | Exact decimal string, ISO-4217 currency and currency status; no conversion without a supplied rate |
| `duration_seconds`, `attributes` | Other normalized fields |
| `raw_fields` | Original field strings, unmodified |
| `quality` | Missing optional fields, warnings, `duplicate_of`, `duplicate_kind` (`WITHIN_SOURCE`/`CROSS_SOURCE`) |
| `provenance` | Source name and SHA-256, row SHA-256, mapping version and field map, job ID, ingestion time |
| `interpretation` | Always `OBSERVED_SOURCE_RECORD_NOT_VERIFIED_REAL_WORLD_FACT` |

## 5. Configuration

All settings are read by `TrinetraSettings.from_env()`; invalid values fail fast.

| Variable | Default | Notes |
|---|---|---|
| `TRINETRA_DATA_DIR` | `data/trinetra` | |
| `TRINETRA_DATABASE_PATH` | `<data_dir>/trinetra.sqlite3` | Shared by evidence, runs, reviews and audit journal |
| `TRINETRA_AUDIT_KEY` | *(none)* | Required by `bootstrap.build_services`; ≥32 bytes; never logged |
| `TRINETRA_LOG_LEVEL` / `TRINETRA_LOG_FORMAT` | `INFO` / `json` | `text` for local use |
| `TRINETRA_DEMO_MODE` (fallback `DFAP_DEMO_MODE`) | `false` | Required to use mock identity adapters |
| `TRINETRA_ALLOWED_ORIGINS` (fallback `DFAP_ALLOWED_ORIGINS`) | empty | `*` is refused |
| `TRINETRA_MAX_UPLOAD_BYTES` | 25 MiB | Streamed byte count, not Content-Length |
| `TRINETRA_MAX_RECORDS_PER_SOURCE` / `TRINETRA_MAX_COLUMNS` | 250,000 / 256 | |
| `TRINETRA_MAX_XLSX_UNCOMPRESSED_BYTES` | 200 MiB | Plus per-part compression-ratio limit of 200 |
| `TRINETRA_INGEST_WORKERS` / `TRINETRA_INGEST_QUEUE_SIZE` | 2 / 16 | Bounded; overflow returns 429 |
| `TRINETRA_QUARANTINE_MALFORMED_RATIO` | 0.5 | Source quarantined above this rejected-record ratio |
| `TRINETRA_DEFAULT_SOURCE_TIMEZONE` | none | Validated IANA zone |
| `TRINETRA_OLLAMA_BASE_URL` (fallback `OLLAMA_BASE_URL`) | `http://127.0.0.1:11434` | Reserved for M17; unused by these modules |

## 6. Database migrations

`dfap/trinetra/db.py` applies `dfap/trinetra/migrations/NNN_*.sql` in order and
records each in `trinetra_schema_migrations` with a SHA-256 checksum; an edited
migration is refused. LDRM's `PRAGMA user_version` scheme is not touched.

| Migration | Tables |
|---|---|
| `001_evidence_ingestion.sql` | `trinetra_evidence` (immutable original bytes), `trinetra_ingestion_jobs`, `trinetra_records`, `trinetra_quarantine`, `trinetra_processing_history` |
| `002_fusion.sql` | `trinetra_fusion_runs` (immutable), `trinetra_fusion_reviews` (append-only) |
| `003_entity_resolution.sql` | `trinetra_er_runs` (immutable), `trinetra_er_operations` (append-only, no delete) |
| `004_fusion_calibration.sql` | `trinetra_fusion_calibrations` (append-only, no delete; latest row per case in force) |
| `007_knowledge_graph.sql` | `trinetra_graph_versions` (immutable), `trinetra_graph_nodes` / `trinetra_graph_edges` (per version, indexed, immutable), `trinetra_graph_edge_history` and `trinetra_graph_query_audit` (append-only) |
| `008_behaviour_analysis.sql` | `trinetra_behaviour_runs` (immutable, no delete), `trinetra_behaviour_features` / `trinetra_behaviour_findings` (per version, indexed, immutable) |
| `009_anomaly_detection.sql` | `trinetra_anomaly_runs` (immutable), `trinetra_anomalies` (per version, indexed, immutable), `trinetra_anomaly_models` (insert-only model registry), `trinetra_anomaly_reviews` (append-only investigator decisions) |
| `010_timeline.sql` | `trinetra_timeline_runs` (immutable, with `parent_version`), `trinetra_timeline_events` (per version, indexed by time, immutable), `trinetra_timeline_event_entities` (per-version event ↔ resolved-entity links, immutable) |
| `011_ldra.sql` | `trinetra_ldra_analyses`, `trinetra_ldra_templates`, `trinetra_ldra_request_versions` (immutable); `trinetra_ldra_template_reviews`, `trinetra_ldra_approvals`, `trinetra_ldra_comments`, `trinetra_ldra_responses` (append-only); `trinetra_ldra_history` (append-only, SHA-256 hash chain); `trinetra_ldra_requests` (status pointer; identity columns immutable, never deleted) |
| `012_custody.sql` | Triggers making `trinetra_records` and `trinetra_quarantine` immutable and `trinetra_processing_history` append-only; `trinetra_custody_events` (per-case SHA-256 chain), `trinetra_custody_checkpoints` (HMAC), `trinetra_integrity_checks`, `trinetra_findings_reports`, `trinetra_retention_policies`, `trinetra_legal_hold_events`, `trinetra_disposition_events` (all append-only or immutable); `trinetra_custody_sync` (import positions) |
| `014_command_centre.sql` | `trinetra_cases` (status pointer; identity immutable, never deleted), `trinetra_case_assignments`, `trinetra_case_notes`, `trinetra_case_history` (append-only; history SHA-256 hash-chained), `trinetra_admission_requests` (held upload bytes released after decision; identity, decision and grant columns written once) |
| `015_assistant.sql` | `trinetra_assistant_index` (per-case index version and freshness fingerprint), `trinetra_assistant_chunks` (derived, case-scoped retrieval chunks with evidence references and text digest), `trinetra_assistant_conversations` (owner and case immutable), `trinetra_assistant_messages` (append-only, hash-chained; content may only be purged by retention), `trinetra_assistant_actions` (proposed consequential actions and their human decisions) |
| `016_security.sql` | `trinetra_users` (scrypt hashes, sealed MFA secrets; identity immutable, never deleted), `trinetra_sessions` (token SHA-256 only, idle/absolute expiry, revocation), `trinetra_login_attempts` (keyed hashes only, purged after 30 days) |
| `013_reporting.sql` | `trinetra_report_templates`, `trinetra_report_versions` (immutable); `trinetra_report_history` (append-only, SHA-256 hash chain); `trinetra_report_exports` (append-only); `trinetra_reports` (status pointer; identity columns immutable, frozen once FINALIZED, never deleted) |
| `006_entity_resolution_store.sql` | `trinetra_er_entities`, `trinetra_er_entity_evidence`, `trinetra_er_candidates` (materialized per run; retention-pruned), `trinetra_er_lineage`, `trinetra_er_review_actions`, `trinetra_er_executions` (append-only), `trinetra_er_review_tasks`, `trinetra_er_action_applications` |
| `005_orchestration.sql` | `trinetra_agent_controls`, `trinetra_task_results`, `trinetra_workflow_history` (hash-chained), `trinetra_events` (hash-chained, `UNIQUE(case_id, dedup_key)`), `trinetra_approvals`, `trinetra_approval_decisions` (all append-only); `trinetra_workflows`, `trinetra_tasks` (mutable state, immutable identity columns); `trinetra_context_snapshots` (immutable; retention deletes only) |

## 7. Implemented TRINETRA modules (Module 01 increment — historical)

### Universal Evidence Ingestion Engine (`dfap/trinetra/evidence/`)
Formats: CSV, TSV, JSON (array / `{records:[…]}` / single object), JSON Lines,
XLSX (visible sheets, cached values, formula text kept literal), logs (RFC 5424
and RFC 3164 syslog, Apache/Nginx combined/common, key=value). Schema detection
scores every domain on required-field coverage, signature fields and header
coverage, reports alternatives and refuses ambiguous or weak matches.
Normalization covers time zones, epoch values, day/month ambiguity, syslog
years, E.164 phones, e-mail, IPv4/IPv6, MAC, IMEI (Luhn), handles, accounts,
amounts (including lakh grouping and decimal commas) and currencies. Jobs run
asynchronously on a bounded pool; records, quarantine entries, the validation
report and the audit event are written in one transaction.

### Digital Footprint Fusion Agent (`dfap/trinetra/fusion/`, `agents/fusion_agent.py`)
Deterministic observation graph (co-attribution, interactions, same identifier
across sources), probabilistic identifier and temporal correlation combined with
`dfap.m3.fusion.dempster_shafer_combine`, contradiction detection, competing
hypotheses, investigator reviews, immutable versioned runs with deltas and a
run history. Confidence is calibrated where labels exist: a case-scoped Platt
calibrator fitted on the investigator's own ACCEPT/REJECT decisions
(append-only, withdrawable), measured by Brier score and expected calibration
error. A labeled synthetic benchmark (`fusion/evaluation.py`,
`scripts/evaluate_trinetra_fusion.py` → `docs/benchmarks/trinetra_fusion.json`)
measures false correlations, footprint purity and held-out calibration. Details
in [TRINETRA_API.md](TRINETRA_API.md#fusion).

### Multi-AI Agent Orchestration Engine (`dfap/trinetra/orchestration/`, program Module 04)
Standard pydantic agent interface, central registry (4 operational agents, 6 pending capabilities),
deterministic DAG workflows (standard, financial, evidence-gap/LDRA, incremental), parallel and
sequential execution with timeouts, retries, cancellation and restart recovery, versioned shared
investigation context, validated and deduplicated hash-chained events, human approval checkpoints,
a provider-independent model gateway, REST routes and a case-scoped WebSocket stream. See
[architecture/AGENT_ORCHESTRATION.md](architecture/AGENT_ORCHESTRATION.md).

### Entity Resolution Agent (`dfap/trinetra/resolution/`, `agents/entity_resolution_agent.py`, program Module 05)
Extended in Module 05:
* normalization engine, similarity toolkit and explained blocking;
* deterministic rules plus Fellegi-Sunter with missing-attribute handling, under a versioned decision policy with six outcomes;
* identifier usage analysis (shared vs possible reassignment) and transitive-consistency clustering;
* canonical profiles, stable ids, lineage and versions;
* investigator review actions and persistent review tasks;
* incremental resolution, a materialized store, ENTITY_* events, orchestration integration after fusion, and an extended API.

See [architecture/ENTITY_RESOLUTION_AGENT.md](architecture/ENTITY_RESOLUTION_AGENT.md).
Exact identifier entities, Fellegi-Sunter scoring of named party mentions using
the `dfap.linkage` formulation and Jaro-Winkler, conservative auto-merge rules,
shared-identifier detection, reversible merge/split/undo, authorized cross-case
comparison and a labeled synthetic evaluation (results in
`docs/benchmarks/trinetra_entity_resolution.json`).

## 8. Decisions

1. **Additive package, not a rename.** Renaming `dfap` would break imports,
   pickled model paths, frozen manifests and research harnesses.
2. **Reuse LDRM trust infrastructure.** `AccessPolicy`, the auth/case adapter
   interfaces, `SQLiteRepository` transactions and the HMAC audit journal are
   already tested; TRINETRA composes them instead of adding new ones.
3. **One shared transaction for evidence and audit.** A failed audit append
   rolls back evidence writes (inherited from M01).
4. **Audit at job granularity.** The journal re-verifies its chain on each
   append (O(n)); TRINETRA logs per submission/job/run, never per record.
5. **Inferred ≠ merged.** Fusion reports inferred links beside confirmed
   footprints; entity resolution never auto-merges on names, devices or IPs alone.
6. **Reviews are data, not mutations.** Investigator decisions are appended and
   replayed; no run or original evidence is ever rewritten.
7. **Calibration is case-scoped and never changes decisions.** A calibrator
   fitted on synthetic data describes the synthetic noise model, not a case, so
   it is a benchmark artefact only. A case is calibrated on its own reviewed
   correlations, and the result is reported as in-sample because reviewed
   items are not a random sample. Fusion keeps accepting on belief, so a poor
   calibration cannot silently add or remove links. Platt's method is
   implemented directly (smoothed targets, Newton steps) instead of through
   scikit-learn, which keeps the fit deterministic and finite on separable labels.
