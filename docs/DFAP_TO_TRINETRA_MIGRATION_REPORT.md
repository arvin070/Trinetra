# DFAP → TRINETRA migration report (Module 18, M18.10)

This report compares the repository **before** the transformation with the release candidate. Only repository
evidence and measured results are used.

**Before:** upstream DFAP commit `8f79fa7`, measured at `e894a53`, which only made the existing test suite pass on
a fresh checkout. **After:** the M18 working tree, version 1.0.0-rc1. Counts are physical lines, including comments
and blank lines.

## 1. Size and structure

| | DFAP (before) | TRINETRA (after) | Source |
|---|---:|---:|---|
| Python files in `dfap/` | 195 | 327 (132 in `dfap/trinetra/`) | `git ls-tree`, `git ls-files` |
| Python lines in `dfap/` | 53,515 | 82,823 (29,189 in `dfap/trinetra/`) | `wc -l` |
| SQL migrations | 0 (ad-hoc LDRM schema) | 17 versioned and checksummed (1,489 lines) | `dfap/trinetra/migrations/` |
| Test functions (Python) | 780 | 1,127 | `def test_` count |
| Python tests passing | 888 passed (parametrized) | 1,308 passed, 0 failed | [BASELINE_TEST_REPORT.md](BASELINE_TEST_REPORT.md), [FINAL_TEST_REPORT.md](FINAL_TEST_REPORT.md) |
| Node tests | 3 | 17 | `node --test` |
| Markdown documents in `docs/` | 24 | 98+ | `git ls-tree` |
| HTTP API | Legacy demo API without authentication (disabled by default after M01) | 199 authenticated, case-scoped operations plus health and metrics | Production app route table |
| Deployment | None | Hardened Docker Compose stack, CI and release workflows | M17 |

## 2. Functionality

| Capability | DFAP | TRINETRA |
|---|---|---|
| Ingestion | Five separate ingestion paths; WP1 parser for fixed research artifacts | One case-scoped engine (8 domains, CSV/JSON/JSONL/XLSX and more). Admission bound to the file's SHA-256. Originals sealed. Quarantine with reasons. Sandboxed parsing. |
| Entity resolution | `linkage.py` (Splink and Jaro-Winkler) on research data | Agent A03: rules plus Fellegi-Sunter. Namesakes and shared identifiers go to review. Reversible human merges and splits. Measured precision 1.0 and 0 false merges (M16). |
| Fusion | Three implementations (`m3/fusion.py`, `cross_domain_fusion.py`, `cross_domain.py`) | Agent A12 reuses `dempster_shafer_combine`: confirmed, inferred, candidate and contradicted, with calibration |
| Graph | `graph.py` (igraph and SQLite WAL) | Agent A04: versioned graph per case, analytics, diffs, paths (reuses igraph) |
| Behaviour and anomalies | `m3/baseline.py`, `m3/anomaly.py`, investigation layer | Agents A09 and A10: 8 detectors with explicit minimums, alternatives and evidence; versioned and reviewable (reuse `robust_z_score` and the IsolationForest configuration) |
| Timeline | `wp4/timeline.py`, `temporal_sequence.py` | Agent A11: UTC, uncertainty intervals, clock-offset detection, conflicts kept side by side, re-execution check |
| Lawful requests | LDRM subsystem (provider registry, dispatch) | LDRA (A07, A24): gap analysis, template-bound drafts, legal review, export, **manual issue only**, scoped response import, incremental re-analysis. LDRM is reused underneath. |
| Verification and custody | WP4 evidence and provenance | Agent A08: integrity, findings verification, custody chain, manifests and bundles, lineage, legal holds and dispositions, reproducibility |
| Reporting | Forensic case packet and export (legacy workspace) | Agent A23: every statement classified and cited; investigator review, legal approval and finalization; PDF/DOCX/JSON with digests |
| Orchestration | `agentic_orchestrator.py`: 16 tools, in-process | Engine: typed contracts, DAG workflows, retries, timeouts, approvals, incremental impact analysis, event stream |
| Assistant | `copilot.py` with Ollama | Case-scoped retrieval over TRINETRA outputs; claims verified against citations; deterministic mode without any model; injection defences; actions proposed only |
| User interface | Express + Socket.IO prototype; static and illustrative displays | Command Centre: 13 pages on live backend data, CSP, accessible components; the legacy UI kept under `/legacy` (off in production) |

## 3. Architecture improvements

* **Case isolation.** Every TRINETRA service authorizes through `CaseGuard` → `AccessPolicy` (role × case
  membership). DFAP's legacy API had no authentication.
* **Evidence immutability.** SQLite triggers, sealed originals, input and output digests on every derived run,
  and an HMAC-chained audit journal (LDRM's `JournalAuditAdapter`, reused and made incremental in M16).
* **One configuration model** (`TrinetraSettings`, environment and `*_FILE` secrets) with validation, and one
  error hierarchy mapped to HTTP.
* **Reuse rather than rewrite.** Reused: Dempster-Shafer, robust z and the IsolationForest configuration, igraph,
  the W3C PROV builder, the LDRM scope validator and audit, the WP4 Cytoscape serializer.
* **Duplicates.** The duplicated `_tool_adaptive_baseline` method was removed in M18 (identical bodies; the second
  definition was the active one). The dangling `DFAP---Lunar` gitlink (no `.gitmodules`; nothing referenced it)
  was removed. The older parallel ingestion and fusion paths remain for frozen DFAP research artifacts and their
  tests (backward compatibility, rule 20).

## 4. Multi-agent capabilities

* **DFAP:** two descriptors were implemented at M01 (`A03`, `A12`); the rest were plans.
* **TRINETRA:**
  * 10 catalogue entries, all `AVAILABLE`, run by the orchestration engine;
  * plus the assistant;
  * all exercised end to end on the fictional fraud case ([AGENT_ARCHITECTURE.md](AGENT_ARCHITECTURE.md)).

## 5. Security improvements (M15, M17)

| Area | DFAP | TRINETRA |
|---|---|---|
| Authentication | None (legacy API); mock identities in demo | Local identity: scrypt password hashing, lockout, TOTP MFA for approver roles, sessions with idle and absolute expiry |
| Authorization | — | Least-privilege role matrix, separation of duties (no self-approval), case membership |
| Evidence | Plain files | AES-256-GCM sealing with key rotation; encrypted, verified backups |
| Network | — | Internal container network without egress; one loopback-published port; strict CSP and security headers |
| AI | Local model reachable from tools | Transmission policy (no evidence to unapproved providers, audited), grounding checks, injection heuristics |
| Secrets | Demo audit key committed (found in M15) | Untracked, owner-only files, secret scan in the gate. **The key remains in git history (open).** |

Details and residual risks: [SECURITY_REPORT.md](SECURITY_REPORT.md).

## 6. User interface

* **Before:** a hackathon prototype with illustrative displays, demo-labelled in M01.
* **After:** the Investigation Command Centre:
  * case, evidence, entity, graph, behaviour, anomaly, timeline, agent, LDRA, report, assistant and
    audit/security pages, plus the dashboard;
  * native ES modules with no build step, served by a dependency-free Node gateway;
  * every figure from the API (verified page by page in M18 against the container stack).

## 7. Test and performance results

| | DFAP | TRINETRA |
|---|---|---|
| Python suite | 888 passed | 1,308 passed, 0 failed |
| Coverage | not measured | `dfap/trinetra` 93.2%, `dfap` 81.0% |
| End-to-end investigation | none | 21/21 steps passed in-process and in containers |
| Benchmarks | WP2 research benchmarks | Platform benchmark at 3 sizes. Large case (4,133 records): full workflow 3.65 s, ingestion 2,050 records/s, audit append 0.08 ms ([FINAL_BENCHMARK_REPORT.md](FINAL_BENCHMARK_REPORT.md)) |

## 8. Remaining limitations

See [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md). The most significant:
* synthetic-only validation;
* single-node SQLite;
* reproducibility re-execution only for timelines;
* no model validated in containers;
* the legacy key still in git history;
* TLS, alerting and hosted CI unverified.
