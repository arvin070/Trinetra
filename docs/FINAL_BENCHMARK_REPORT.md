# Final benchmark report (Module 18, M18.08)

**Date:** 2026-12-24.

**Host:** 12-thread Intel i5-12450HX, 15.3 GB RAM, Linux 7.3.8, Python 3.13.18, SQLite 3.53.1.

**Harness:** `scripts/benchmarks/trinetra_benchmark.py` (the same harness as M16). It builds a full stack in a temporary
directory, ingests the synthetic case at three sizes, runs `STANDARD_INVESTIGATION`, then times the API with
in-process HTTP calls (20 repetitions per endpoint; p50 and p95).

**Files:**
* Raw results: [testing/benchmarks/m18_final.json](testing/benchmarks/m18_final.json).
* M16 baselines: [testing/benchmarks/m16_after.json](testing/benchmarks/m16_after.json) and
  [m16_after_large_rerun.json](testing/benchmarks/m16_after_large_rerun.json).

All figures are measured. None is estimated or extrapolated.

## Results at three case sizes (M18)

| | Small (289 records) | Medium (1,031) | Large (4,133) |
|---|---:|---:|---:|
| Ingestion (records/s) | 1,711 | 1,961 | 2,050 |
| Full 10-step workflow | 0.37 s | 1.01 s | 3.65 s |
| Audit append p50 | 0.08 ms | 0.08 ms | 0.08 ms |
| Database size | 10.2 MB | 28.4 MB | 97.3 MB |
| `GET /me` p50 | 2.9 ms | 2.1 ms | 2.1 ms |
| Dashboard overview p50 | 4.6 ms | 4.6 ms | 4.9 ms |
| 100 records p50 (≈ 200 KB) | 14.0 ms | 14.0 ms | 14.3 ms |
| Entity list, summary fields (Command Centre) p50 | 6.2 ms (13.5 KB) | 9.5 ms (22.8 KB) | 24.3 ms (38.7 KB) |
| Entity list, full payload p50 | 20.9 ms (382 KB) | 60.2 ms (1.27 MB) | 218 ms (4.9 MB) |
| Graph visualization p50 | 6.6 ms | 14.5 ms | 43.5 ms (741 KB) |
| Timeline page of 200 p50 / p95 | 19.7 / 24.0 ms | 25.1 / 96.9 ms | 56.6 / 150.7 ms |
| Assistant query p50 / p95 | 9.6 / 103 ms | 9.7 / 295 ms | 17.7 / 1,158 ms |
| Peak process RSS (all three sizes in one process) | | | 505 MB |

The assistant p95 is the first, cold query, which builds the case index. Later queries reuse it (the p50).

## Comparison with M16

| Large case | M16 report | M18 report | M16 code, re-measured today | M18 code, today |
|---|---:|---:|---:|---:|
| Entities (full) p50 | 146.4 ms | 218.3 ms | **209.5 ms** | **210.4 ms** |
| Graph visualization p50 | 32.2 ms | 43.5 ms | **45.0 ms** | **45.9 ms** |
| Timeline 200 p50 | 53.2 ms | 56.6 ms | 54.1 ms | 53.9 ms |
| Records 100 p50 | 13.9 ms | 14.3 ms | 15.3 ms | 14.1 ms |
| Workflow | 3.51 s | 3.65 s | — | — |
| Ingestion | 2,106 rec/s | 2,050 rec/s | — | — |
| Audit append p50 | 0.08 ms | 0.08 ms | — | — |

**Finding.** The two large-payload endpoints measured 35–50% slower than in the M16 report. To separate code
from environment, the M16 commit (`e0456ce`) was checked out in a separate worktree and benchmarked on the same
host, minutes apart from the M18 code (the A/B files are
[m18_ab_m16_code_same_host.json](testing/benchmarks/m18_ab_m16_code_same_host.json) and
[m18_ab_m18_code_same_host.json](testing/benchmarks/m18_ab_m18_code_same_host.json)). The A/B shows the
same times for both versions, so **the difference is the host, not a code regression**. Other users' container
stacks and an open browser session were running during M18. No M17/M18 change touches these code paths.

A first M18 run that overlapped with end-to-end tests was discarded as contaminated, not reported.

## End-to-end figures (M18.04)

| Run | Duration |
|---|---|
| 21-step fictional fraud investigation, in-process through HTTP (999 rows, 5 sources plus 1 response) | 16.8–18.5 s |
| Same, through the container gateway | 78.2 s (including about 60 s of sign-in rate-limit waits; 10 sign-ins per minute is the deployment setting) |
| Clean-environment build and installation and validation (M17) | 2 min 5 s |
| Idle container memory after validation (M17) | API 213 MiB, gateway 9 MiB |

## Remaining bottlenecks

1. **Large unpaginated payloads.**
   * The full entity list (4.9 MB at 4,133 records) and the graph visualization payload grow linearly with the
     case.
   * The Command Centre already uses the summary projection (38.7 KB), but API clients requesting `fields=full`
     pay this cost.
   * Pagination or streaming would be the next step.
2. **Cold assistant index.** The first query per case pays about 1.2 s at 4,133 records. It is cached per index
   version afterwards.
3. **In-memory analysis.** Each agent loads the case's records into memory (peak 505 MB here), so case size is
   bounded by RAM.
4. **Single SQLite writer.** This bounds concurrent ingestion and workflows per deployment. Scaling is vertical,
   or across separate deployments.

## Resource limits and failure recovery (verified)

**Container limits:**
* API: 4 GiB memory, 512 pids. Gateway: 256 MiB.
* Parser sandbox: 1 GiB memory and 120 s CPU per file (`TRINETRA_PARSE_MEMORY_MB`, `_CPU_SECONDS`).
* Bounded worker pools and queues.

**Behaviour under failure:**
* Exceeding a parser limit quarantines the file.
* A full ingestion queue, or the global or per-case workflow limits, answer 429 `CAPACITY_EXCEEDED` with
  `Retry-After`.
* An unavailable database answers 503 `DATABASE_UNAVAILABLE` with `Retry-After`. Readiness reports it
  (`tests/test_trinetra_deployment.py`).
* Orchestration recovers queued and running tasks after a restart (M04 tests), and ingestion jobs resume (M02
  tests).
