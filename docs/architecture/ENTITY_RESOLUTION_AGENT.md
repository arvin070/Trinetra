# TRINETRA Entity Resolution Agent (program Module 05)

Agent `A03-ENTITY-RESOLUTION`, version `trinetra.entity-resolution.v2`, decision policy
`trinetra.er.policy.v1`. Code: `dfap/trinetra/resolution/`.
Related: [data model](ENTITY_DATA_MODEL.md) · [matching pipeline](ENTITY_MATCHING_PIPELINE.md) ·
[review workflow](ENTITY_REVIEW_WORKFLOW.md) · [API](../api/ENTITY_RESOLUTION_API.md) ·
[test report](../testing/M05_TEST_REPORT.md) · [benchmark](../testing/M05_BENCHMARK_REPORT.md).

## 1. Audit (M05.01)

| Component | Finding | Decision |
|---|---|---|
| `dfap/linkage.py` `EntityResolver` | Legacy WP1.1 pipeline resolver over DataFrames (deterministic id + Jaro-Winkler tiers) | Kept unchanged for the frozen pipeline |
| `dfap/linkage.py` `StreamingProbabilisticEntityResolver` | Fellegi-Sunter log-likelihood with prior odds, used by `wp4/stream.py` | Formulation reused; class unchanged |
| `dfap/linkage.py` `_jaro_winkler_sim` | Exact Jaro-Winkler (integer-halved transpositions); also used by search and fusion | Reused, memoized in the resolver (bit-identical) |
| `dfap/trinetra/resolution/` (earlier TRINETRA increment) | Working resolver: exact identifier entities, Fellegi-Sunter party mentions, cannot-link clustering, reversible merge/split/undo, cross-case authorization, labeled synthetic evaluation, 23 tests | **Extended in place**; no parallel implementation |
| Module 02 normalizers | Phone (E.164 with declared country code), e-mail, IP, MAC, IMEI (Luhn), IMSI, account, handle, timestamps with status | Reused; added NFKC (full-width digits) in M02 and ER-specific kinds on top |
| Module 03 fusion | Investigator-confirmed identifier variants; contested identifiers | Consumed as verified must-links and conflicts |
| Module 04 interface | `InvestigationAgent` adapter, registry, events, approvals | Agent adapter updated; ENTITY_* events added |
| Dependencies | `splink` 4.0.17 is installed (unused); no RapidFuzz/jellyfish | Pure-Python similarities added; no new dependency (see §4) |
| Duplicates | Three resolvers (legacy pipeline, WP4 stream, TRINETRA) | Documented. The legacy two serve frozen research paths; TRINETRA cases use only this agent |

Accuracy of the earlier resolver on labeled synthetic data was precision 1.0, auto-merge recall
about 0.45, review-inclusive recall about 0.94 and false-merge rate 0. Its limitations:
* uncalibrated "probability" output;
* missing attributes counted as disagreements;
* an order-dependent family-name rule (found and fixed in this module: "Duarte Suresh" vs "L. Duarte");
* no incremental reuse;
* no queryable store, review tasks or reassignment detection.

Baseline before M05: **1045 passed** (`pytest tests`, M01–M04 included).

## 2. Architecture

```mermaid
flowchart LR
  R[(trinetra_records<br/>M02)] --> B[build_units<br/>observations + mentions]
  F[(fusion runs<br/>M03 reviews)] --> X[external must-links<br/>and conflicts]
  B --> U[identifier usage<br/>shared / possible reassignment]
  B --> C[blocking.py<br/>explained candidates]
  U --> S[score_pair<br/>rules + Fellegi-Sunter]
  C --> S
  O[(operations + review actions)] --> K[constraints<br/>must / cannot]
  X --> K
  S --> L[clustering<br/>transitive consistency]
  K --> L
  L --> P[profiles, stable ids,<br/>lineage, conflicts, relationships]
  P --> Run[(trinetra_er_runs<br/>immutable JSON)]
  P --> M[(materialized store<br/>entities, evidence, candidates, lineage)]
  P --> T[(review tasks)]
  P --> E[ENTITY_* events]
```

| Module | Role |
|---|---|
| `identifiers.py` | Normalization engine (delegates to M02; adds SIM, session, case identifier, names; configurable rules; provenance) |
| `similarity.py` | Jaro-Winkler (reused), Levenshtein, token-sort, token-set, bigram Dice, Soundex, transliteration key |
| `blocking.py` | Candidate generation strategies with recorded explanations and exclusions |
| `core.py` | Usage analysis, rules, probabilistic linkage, outcomes, clustering, profiles, lineage, conflicts, relationships, incremental reuse, bounded parallel scoring |
| `model.py` | Typed pydantic entity schemas and output validation |
| `service.py` | Versioned runs, materialized store, review actions and tasks, incremental execution, events, retention, reads, cross-case |
| `benchmark.py` | Extended labeled generator, direct-record scale generator, extended metrics, calibration study |
| `agents/entity_resolution_agent.py`, `orchestration/adapters.py` | Legacy agent contract and Module 04 adapter |

## 3. Orchestration integration (M05.12)

Universal Evidence Ingestion → Digital Footprint Fusion → **Entity Resolution** → human review (approvals and review tasks) → structured entity results → Link Analysis (Module 06).

* Registered in the M04 registry as operational, with `depends_on = ["DIGITAL_FOOTPRINT_FUSION"]`. In `STANDARD_INVESTIGATION` and `FINANCIAL_EVIDENCE_ANALYSIS`, entity resolution now runs **after** fusion. In `INCREMENTAL_EVIDENCE_ANALYSIS` it runs after impact analysis.
* The adapter checks that the fusion run the service read matches the workflow's fusion output, and records a limitation if not.
* It calls `resolve_for(..., mode=er_mode, workflow_id, should_stop=cancel_token, progress=...)`, so cancellation, timeouts, progress, retries and recovery from M04 apply.
* Output to downstream agents:
  * findings: resolved persons and organizations, ambiguous matches and conflicts;
  * non-blocking `AMBIGUOUS_ENTITY_MERGE` approval requests: approving merges as the approver's own operation, rejecting records a REJECT decision;
  * an `entity_interface` artifact describing where Module 06 reads entities and relationships;
  * ENTITY_* events on the M04 bus;
  * a shared-context update with the ER run version and the resolved entity ids.
* Workflow parameter `er_mode` is `auto` (default), `incremental` or `full`.

**Interface for Module 06 (Link Analysis).** Read entities through
`GET /cases/{case_id}/entities?version=<er_run_version>`, or the run JSON. Read relationships from
the run's `relationships` layers:
* `observed`: `USES_IDENTIFIER` attributions from source records;
* `inferred`: algorithmic same-entity links;
* `verified`: investigator or fusion-review links;
* `disputed`.

Shared identifiers appear in `shared_identifiers` with their usage pattern. Link analysis must treat
`USES_IDENTIFIER` edges to a `SHARED_IDENTIFIER` entity as shared infrastructure, not as identity.

## 4. Decisions

1. **Extend, don't replace.** The earlier resolver's contract, ids, operations and tests are kept. `probability` remains as a deprecated alias of `model_posterior`, with `probability_basis`.
2. **Fellegi-Sunter over logistic regression or ML.**
   * Labeled data exists only as synthetic benchmarks.
   * FS gives per-feature, documented weights that an investigator can read.
   * The decision rule needs a strong identifier for automatic merges, so a model fitted on synthetic data would add risk without verifiable benefit.
   * Calibration is supported where labels exist (`calibrator=`), and is measured on held-out synthetic seeds.
3. **No RapidFuzz, no Splink at runtime.**
   * Comparisons run only inside bounded blocks and are memoized, so the pure-Python cost is acceptable (benchmark).
   * Splink's EM estimation is not deterministic enough for forensic reproduction, and it adds a DuckDB execution path.
4. **Safety over recall.** The policy requires a strong shared identifier to auto-merge, refuses transitive merges across disagreeing full names, and never uses IP or device evidence alone. The cost, measured on synthetic data: auto-merge recall of about 0.45 and person-level splits; review-inclusive recall is about 0.95.
5. **Shared or possibly reassigned is a pattern, not a verdict.** Single observations an hour apart cannot distinguish sharing from reassignment, so "sequential" needs a dormant gap of at least `reassignment_min_gap_hours` (72 h default, configurable). Ownership is never asserted.
6. **The store is an index, not the record.** Immutable run JSON remains authoritative. Materialized tables serve case-scoped queries, and retention prunes only them.

## 5. Security, privacy and forensic integrity (M05.16)

| Control | Implementation |
|---|---|
| Case isolation | Every read, run and review authorizes the case; records are loaded case-scoped; cross-case comparison needs an independent human approval and returns candidates only |
| RBAC | `VERIFY_EVIDENCE` for reads and runs; human reviewer for every decision; designated approvers for M04 legal/export/report checkpoints |
| Input validation | Allow-listed review fields, entity membership checks, evidence references limited to the reviewed entities, LDRA-format gap validation, pagination limits, rate limiting |
| Log masking | `dfap.trinetra.log.mask_identifiers` masks e-mail addresses and phone/account digit runs in every log message and string field; TRINETRA ids and timestamps are untouched |
| Evidence-backed decisions | Every decision carries evidence references; corrections need supporting evidence from the entity's own records |
| Tamper evidence and lineage | Immutable runs, append-only operations, review actions, lineage and execution history (SQLite triggers) and LDRM HMAC audit events; previous and updated versions recorded per decision |
| No unauthorized export | The API returns references and profiles, never raw evidence; originals stay behind the M02 evidence API, and exports are an M04 approval kind |
| Protected traits | Profiles carry no demographic attributes; `CORRECT_ATTRIBUTE` accepts only `canonical_name` and explicitly refuses gender, religion, caste, ethnicity, race, nationality, age and similar |
| External enrichment and AI | No network calls. The resolver is deterministic, and no LLM takes part in resolution; optional AI goes through the M04 gateway (local only, injection defences) |

## 6. Known limitations

* Accuracy figures come from a synthetic noise model. Real-world accuracy is not established.
* Auto-merge recall is deliberately low. Mentions linked only by a mailbox, an IP address or a name wait for review.
* `model_posterior` is uncalibrated unless a calibrator is supplied. The held-out calibration study (benchmark report) is synthetic.
* ICCID is supported by the normalization engine, but no ingestion mapping emits it yet. User-supplied case identifiers have a normalizer and an entity type (`CASE_IDENTIFIER`), but no review action maps them to entities yet.
* Materialized tables are rebuilt per run, which costs storage at very large scale; retention defaults to 10 versions.
* Parallel scoring (`workers`) uses `fork` and is meant for batch or benchmark processes, not a threaded server. It is off by default.
