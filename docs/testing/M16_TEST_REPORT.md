# M16 test report: performance optimization and automated testing

Date: 2026-12-24. Synthetic data only. Companion reports:

* [PERFORMANCE_BENCHMARKS.md](PERFORMANCE_BENCHMARKS.md): before and after measurements, bottlenecks, limits
* [AI_MODEL_EVALUATION.md](AI_MODEL_EVALUATION.md): entity resolution, anomaly and assistant quality
* [REGRESSION_REPORT.md](REGRESSION_REPORT.md): history against the DFAP baseline, regressions, coverage, policy

## 1. Baseline analysis (M16.01)

* **M01–M15 verified:** the tracker and every module report were reviewed. The full suite under coverage at the start
  of M16 gave **1,264 passed, 0 failed** (768 s), and Node 17/17.
* **Compared with the DFAP baseline:** 888 → 1,264 tests at the start of M16. Detail in REGRESSION_REPORT.md.
* **Coverage gaps:** at the start of M16, line coverage was 80.8 % for `dfap` and 93.3 % for `dfap/trinetra`. Most
  uncovered TRINETRA lines are error branches of the optional model and embedding providers, CLI entry points, and
  launcher code that tests do not run.
* **Incomplete areas found:**
  * no single end-to-end lifecycle test (the lifecycle was covered piecewise across modules);
  * no benchmark harness for the integrated platform;
  * no CI configuration;
  * no lint gate;
  * no database-unavailable handling.

## 2. Tests added in M16

`tests/test_trinetra_quality.py` (12 tests):

| Area | Test |
|---|---|
| E2E lifecycle (M16.04) | `test_complete_investigation_lifecycle`. It covers: case creation; admission and ingestion; all agents via orchestration; graph and timeline; integrity verification and custody chain; LDRA gap analysis, draft and submit, with the drafter refused and the designated legal officer approving; and the report: investigator review, submit, legal approval, workflow COMPLETED, supervisor finalization, audit chain valid. |
| Database / audit (M16.06) | Incremental audit verification detects tampering; append cost does not grow with the journal; rolled-back appends are tolerated; indexes, WAL and query plans |
| Payloads (M16.08/10) | Entity summary projection; graph compact payload; gzip on, but not on sign-in |
| Retrieval (M16.07) | Corpus decoded once per version, with answers unchanged |
| Load / resilience (M16.11/12) | Concurrent API clients; database unavailable → 503 |
| Static analysis | Regression test for the `temporal_sequence` defect |
| Benchmarks | The harness runs and reports measured values |

Unit, integration and resilience coverage was already broad. Existing tests mapped to M16 areas:

| M16 area | Existing coverage (examples) |
|---|---|
| Unit: evidence processing | `test_trinetra_ingestion_engine.py` (65 tests: normalization, formats, limits, duplicates, quarantine, immutability) |
| Unit: agents | `test_trinetra_fusion_agent.py`, `test_trinetra_entity_resolution*.py`, `test_trinetra_knowledge_graph.py`, `test_trinetra_behaviour.py`, `test_trinetra_anomaly.py`, `test_trinetra_timeline.py`, `test_trinetra_ldra.py`, `test_trinetra_custody.py`, `test_trinetra_reporting.py`, `test_trinetra_assistant.py` |
| Unit: utilities, models, validation | `test_trinetra_foundation.py` (settings, logging redaction, errors, migrations), the contract tests in `test_trinetra_orchestration.py` |
| Integration: APIs, database, orchestration, events, approvals | Each module's HTTP API tests; `test_trinetra_orchestration.py` (events, approvals, recovery, retries, timeouts, capacity); `test_trinetra_command_centre.py` (GUI route contract, SSE) |
| Security | `test_trinetra_security.py` (25 tests, including the route sweep) |

## 3. Optimizations (summary; measurements in PERFORMANCE_BENCHMARKS.md)

1. **Audit journal:** incremental HMAC verification. Append p50 went from 4.05 ms (1k rows) and 20.5 ms (5k rows) to
   0.07 ms at any size.
2. **Assistant:** one-time corpus decode and isolation check per index version; cached names; reused integrity verdicts
   (30 s). The large-case query went from 193 to 16 ms.
3. **Entities list:** opt-in summary. 138 ms and 4.9 MB → 22.5 ms and 38.7 KB.
4. **Graph visualization:** opt-in compact payload. 741 KB → 417 KB decoded, 49 KB on the wire.
5. **HTTP compression** (gzip level 5, excluding sign-in and event streams). Timeline page transfer 5.1 MB → 580 KB.
6. **Indexes** (migration 017): four full scans or temporary sorts removed.
7. **SQLite WAL** with `synchronous=FULL`.
8. **Resilience:** database errors return 503 `DATABASE_UNAVAILABLE` with `Retry-After`, instead of 500.

Agent scheduling, concurrency bounds and retries were measured but not changed. Their latencies scale linearly, and the
existing bounds (two workers, per-case and global workflow caps, backoff retries) were adequate at the measured sizes.

## 4. Automated quality gates (M16.13)

`scripts/quality_gate.sh` (the same steps run in `.github/workflows/ci.yml`):

| Gate | Tool | Pass criterion |
|---|---|---|
| Repository hard errors | ruff E9, F63, F7, F82 | 0 findings (syntax errors, undefined names, invalid comparisons) |
| TRINETRA lint | ruff F, E9, B017, B023, B039 | 0 findings |
| Secrets | `scripts/security/scan_secrets.py` | 0 unallowed findings |
| Key material | `git ls-files` | No `*.key`, `*.pem` or demo credential files tracked |
| Frontend | `node --check` on every module; `node --test` | All pass |
| Tests | pytest (full) under coverage | 0 failures |
| Coverage | coverage.py | TRINETRA ≥ 90 %; repository ≥ 78 % |
| Dependencies (`AUDIT=1`, CI) | pip-audit on the pinned lock file | 0 known vulnerabilities |

Configuration added: `ruff.toml`, `.coveragerc`, `requirements-dev.txt`, `.github/workflows/ci.yml`; the refreshed
`requirements-lock.txt` now includes coverage.

**Acceptance criteria for a change:**
1. The gate passes.
2. New behaviour has tests, and fixed defects have regression tests.
3. Performance-sensitive changes include a before and after benchmark run.
4. Security-relevant changes keep the M15 route sweep and security suite green.
5. Reports state measured numbers only.

## 5. Completion validation (M16.16)

| Suite | Result |
|---|---|
| Full Python suite (under coverage, via the gate) | **1,276 passed, 0 failed** (764 s) |
| Node | 17 passed, 0 failed |
| Lint gates | Passed |
| Secrets scan | Passed |
| Coverage | `dfap` 80.9 %, `dfap/trinetra` 93.4 % |

The CI workflow file was written and its steps were run locally through the same script. It has not run on GitHub
Actions: no runner was used, so its first hosted run is unverified.
