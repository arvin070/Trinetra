# Existing M01–M14 inventory and acceptance scope

Status refers to the synthetic research baseline, not operational certification.
Final suite totals and unresolved failures are in REPORT.md and test_results.json.
No M15 functionality is introduced. Historical work-package names remain intact.

| Module | Existing implementation reused | Audit, repair and acceptance evidence | Remaining limitation |
|---|---|---|---|
| M01 trusted ingestion | ingestion, validation, pipeline, provenance; separate TRINETRA adapter | Exact schemas/hashes, accepted/rejected accounting, original raw-row checks; prevent frozen writes and implicit raw regeneration | Legacy research API is demo-only; secure adapter requires trusted host dependencies |
| M02 entity resolution | linkage, schemas | Preserve canonical IDs and uncertain matches; serialize confirmed aliases in existing evidence JSON; identity ambiguity and POSSIBLE regressions | Historical frozen rows cannot acquire missing aliases without a separately authorized rebaseline |
| M03 canonical integration | schemas, pipeline | Exact column order, Arrow types and source ledger equality; fresh four-domain integration | Timestamp normalization retains existing assumptions; malformed inputs rejected by current policy |
| M04 temporal heterogeneous graph | graph | Confirmed alias joins, parameterized Parquet paths, resource cleanup; WAL/FULL persistence; graph/subgraph and streaming tests | 10k timing is host/load dependent; global legacy graph is not a multi-tenant boundary |
| M05 telecom | features | Existing analytics; normalize duration/byte field aliases and preserve event references | Tiny synthetic sample does not establish real-world precision |
| M06 financial | features | Existing financial algorithms; confirmed multi-domain entities participate regardless of representative node type | Heuristic scores are analytical indications, not probability of guilt |
| M07 social | features | Preserve confirmed social aliases; empty feature frames retain contract columns | No unauthorized social collection; sparse data and cross-domain inference remain uncertain |
| M08 behavioral baseline | m3/baseline, investigation/adaptive_baseline | Existing baseline, drift and temporal causality tests; fresh pipeline produces 71 records | Calibration/generalization not established on this sample |
| M09 multi-level anomaly | m3/anomaly, investigation/explainability | Existing IsolationForest/SHAP and explanation tests; confirmed alias event lookup | Explanations describe model behavior, not independent factual proof |
| M10 temporal sequence | m3/sequence, investigation temporal/motif components | Canonicalize confirmed aliases in analysis copy; existing sequence, DTW, motif, no-future-leakage tests | Fresh small scenario yields zero motif matches; this is an observed result, not missing evidence to invent |
| M11 cross-domain fusion | m3/fusion, investigation/evidential_conflict | Reuse weights/algorithms; repair alias selection in finding provenance; conflict and human-review tests | Fusion/fixture scores are not calibrated forensic confidence |
| M12 evidence provenance | wp4/evidence, investigation forensic packet/provenance | All frozen and fresh finding chains plus original source rows verified; remove invented API chain | Integrity does not establish source authenticity, lawful acquisition or legal admissibility |
| M13 workspace | wp4/workspace/timeline, investigation/workspace/event_sourcing/risk | Missing Set import repaired; alias timelines, case-filtered decisions, real ranked risk; workspace and adversarial tests | Legacy case state largely in memory; JSONL lacks durable multi-writer/tamper guarantees; UI unsafe sinks remain |
| M14 copilot/orchestrator | investigation/copilot, agentic_orchestrator, ollama_client | Valid/ambiguous/insufficient scope, bounded local inference, no stale tool cache, unverified model prose excluded from authoritative answer | No independent semantic verifier; separate narrative path still requires review; live model availability affects tests |

Supporting LDRM retains the existing authenticated API, case policy, state machine,
SQLite storage, approval and sandbox interfaces. The sandbox enum annotation was
repaired. The legacy workspace wrapper still assumes demonstration actors and
mock approval flows, so the default legacy API is disabled. It must not be used
for actual requests, signatures or external dispatch. Production readiness,
certificate/provider onboarding and evidence authority are not established by a
passing mock test.

The frontend retains its existing integration. External random-user acquisition
and random threat telemetry were removed; explicit synthetic telemetry has three
Node tests. A persistent demo label is shown. HTTP integration tests exercise
FastAPI routes, but no browser interaction/accessibility test was performed.

The machine-readable source inventory indexes source, tests, research documents,
frontend files and top-level Python definitions. Historical audit assertions are
context, not substituted for the new executions. Research review focused on WP1,
WP2 feature contracts, M3 methods/features and WP4 workspace/provenance contracts.
