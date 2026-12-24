# TRINETRA performance benchmarks (Module 16)

All numbers below were measured on synthetic data. None are estimates. Raw results:

* `docs/testing/benchmarks/m16_before.json` (before the M16 changes)
* `m16_after.json`
* `m16_after_large_rerun.json`
* `m16_after_isolated.json`

Harness: `scripts/benchmarks/trinetra_benchmark.py`. It builds the stack with
`build_services(local_identity=True, command_centre=True)`, which means encrypted evidence, local accounts and the real ASGI
app through `TestClient`.

## Environment

| Item | Value |
|---|---|
| CPU | 12th Gen Intel Core i5-12450HX, 12 logical CPUs |
| Memory | 15.3 GB |
| OS | Linux 7.3.8 (Arch), x86-64 |
| Python / SQLite | 3.13.18 / 3.53.1 (journal: WAL after M16, rollback journal before) |
| Storage | local SSD, single process, single SQLite file |
| Parsing | in-process unless stated (`TRINETRA_ISOLATE_PARSING` off) |

Other desktop applications were running during the runs, so treat differences under about 10 % as noise.

## Datasets

The timeline generator (`dfap.trinetra.timeline.synthetic`) produces 5 sources per case: two operator CDRs, a handset
log, a bank statement and router IPDR. The datasets include duplicates, conflicting timestamps and gaps.

| Size | People × days | Records | Source bytes | Graph (nodes / edges) |
|---|---|---:|---:|---|
| small | 6 × 21 | 289 | 23,502 | 29 / 101 |
| medium | 12 × 42 | 1,031 | 82,608 | 50 / 327 |
| large | 24 × 84 | 4,133 | 328,813 | 86 / 1,205 |

## Bottlenecks found and fixed

| # | Bottleneck (how found) | Fix | Before | After |
|---|---|---|---|---|
| B1 | **Audit append re-verified the whole HMAC chain on every write.** Cost was O(journal size), so total cost was O(n²). Found by profiling, then a dedicated scaling probe. | Incremental verification from the last verified head; full verification every 1,000 appends and on every explicit check; triggers still forbid UPDATE and DELETE. | p50 4.05 ms at 1,000 rows; 20.5 ms at 5,000 rows | p50 0.086–0.089 ms at 1,000, 5,000, 20,000 and 50,000 rows. Mean including periodic full checks: 0.11 ms at 1k rows, 1.09 ms at 50k rows. Full verification of 50,200 rows: 0.2 s. |
| B2 | **Assistant question redid per-index work:** decoded every chunk's JSON, rebuilt the name list from every record, the citation engine reloaded every record name, and integrity was re-verified per answer (cProfile). | Chunks decoded and isolation-checked once per index version; name list cached per version; citation engine reuses names; integrity verdicts reused for at most 30 s (only VERIFIED ones). | API p50 26.5 / 61.5 / 193.5 ms (small / medium / large) | 11.3 / 11.5 / 16.0 ms (large re-run: 19.1 ms) |
| B3 | **Entities list sent full profiles:** about 57 KB per entity because of per-mention references. The Entity explorer uses 6 fields (payload measurement). | Opt-in `?fields=summary` (the default is unchanged); the GUI uses it. | 138.5 ms, 4,907,923 bytes (large) | 22.5 ms, 38,680 bytes |
| B4 | **Graph visualization sent up to 50 record ids per edge.** The GUI only counted them. | Opt-in `include_record_ids=false`; the GUI uses `metadata.evidence_count`, which is exact rather than capped at 50. | 741 KB (max 300 nodes) | 417 KB for the full graph (max 2,000 nodes), 49 KB on the wire |
| B5 | **No HTTP compression.** JSON travelled uncompressed, and the gateway dropped `Accept-Encoding`. | gzip (level 5, responses of 1 KiB or more) on API responses, except sign-in routes (BREACH) and event streams; the gateway forwards the encoding headers. | Timeline page transfer 5,134 KB | 580 KB (decoded size unchanged) |
| B6 | **Full-table scans and temporary sorts** (`EXPLAIN QUERY PLAN` over 20 hot queries): task results per case, ingestion jobs per evidence item, record pages, legal requests, timeline order. | Migration `017_performance_indexes.sql` (6 indexes). | `SCAN trinetra_task_results`, `SCAN trinetra_ingestion_jobs`, `USE TEMP B-TREE` on record pages | Index searches, no temporary B-tree (asserted by a test) |
| B7 | **Rollback-journal SQLite.** Readers block the writer, and commits fsync more. | WAL with `synchronous=FULL`, for file databases. | — | Ingestion +5–7 % (within noise; see below); backups and admin tools can read during writes |

## Platform measurements (after M16)

### Evidence ingestion (admission → normalized records, encrypted originals)

| Size | Records | Seconds | Records/s before → after | Parse memory (tracemalloc peak) |
|---|---:|---:|---|---:|
| small | 289 | 0.18 | 1,626 → 1,609 | 1.0 MB |
| medium | 1,031 | 0.50 | 1,913 → 2,053 | 4.0 MB |
| large | 4,133 | 1.96 | 1,975 → 2,106 | 17.2 MB |

With **isolated parsing** (a spawned, rlimited process per file): small 969 records/s, medium 1,519 records/s. The
process spawn adds a fixed cost of roughly 0.1 s per file. That is the price of the M15 sandbox. It is on by default in
environment-configured deployments.

### Agent execution latency (STANDARD_INVESTIGATION, task seconds, after)

| Agent capability | small | medium | large |
|---|---:|---:|---:|
| Evidence integrity verification | 0.008 | 0.019 | 0.063 |
| Digital footprint fusion | 0.027 | 0.081 | 0.397 |
| Entity resolution | 0.031 | 0.099 | 0.476 |
| Link analysis (graph build) | 0.059 | 0.089 | 0.434 |
| Timeline reconstruction | 0.032 | 0.194 | 0.523 |
| Behaviour analysis | 0.030 | 0.126 | 0.467 |
| Anomaly detection | 0.014 | 0.045 | 0.338 |
| Findings verification | 0.027 | 0.068 | 0.185 |
| **Workflow wall time** (to the report approval checkpoint) | **0.31 s** | **1.04 s** | **3.51 s** |

Before M16, workflow wall time was 0.33 / 1.05 / 3.55 s. Agents were not changed in M16. Scheduling was already
bounded: `orchestration_workers` defaults to 2, with per-case and global workflow caps; dependencies are resolved by the
engine and retries use backoff (M04). Cost grows roughly linearly with records, at about 0.85 ms per record.

### Graph queries (p50, ms, 20 repetitions, after)

| Query | small | medium | large |
|---|---:|---:|---:|
| Node search | 0.07 | 0.07 | 0.15 |
| Neighbourhood depth 1 | 0.16 | 0.34 | 1.24 |
| Neighbourhood depth 2 | 0.15 | 0.37 | 1.28 |
| Shortest path | 0.16 | 0.41 | 1.44 |
| Visualization (300 nodes) | 0.44 | 1.34 | 5.48 |
| Centrality | 0.27 | 0.60 | 1.89 |

Graph storage: `trinetra_graph_edges` takes 5.9 MB for the large case (1,205 edges plus their evidence references), with
versions kept immutably.

### API latency (p50, ms, through the ASGI app, large case)

| Endpoint | Before | After |
|---|---:|---:|
| `GET /me` | 3.19 | 2.12 |
| `GET /cases` | 3.03 | 2.40 |
| `GET /command-centre/overview` | 5.40 | 4.89 |
| `GET …/records?limit=100` | 14.01 | 13.91 |
| `GET …/entities` (full, default) | 141.75 | 146.38 (unchanged by design) |
| `GET …/entities?fields=summary` | — | 22.49 |
| `GET …/graph/visualization` | 32.52 | 32.22 |
| `GET …/timeline?limit=200` | 53.77 | 53.18 |
| `GET …/anomalies` | 4.36 | 3.46 |
| `GET …/agent-board` | 15.07 | 15.72 |
| `POST …/assistant/query` | 193.49 | 15.96 |

### Frontend (Command Centre in the in-app browser, large case, local gateway)

* First load: `DOMContentLoaded` at 23 ms; no framework and no bundle.
* 11 of 13 pages are ready within 76–102 ms, the polling resolution of the measurement.

| Page | API requests | Transfer before → after | Ready (ms) before → after |
|---|---:|---|---|
| Timeline | 6 | 5,134 KB → 580 KB | 603 → 605–680 |
| Knowledge graph | 1 | 417 KB → 49 KB | 147 → 134–179 |
| Entity explorer | 1 | 4.9 MB (full list) → 38 KB → 4 KB | — → 101 |
| Behaviour | 3 | 130 KB → 33 KB | 101 → 102 |

On loopback, compression does not make pages faster, because the server spends CPU to save transfer that costs nothing
locally. It matters on real networks: on a 10 Mbit/s link the timeline transfer drops from about 4 s to about 0.5 s. The
GUI client already de-duplicates concurrent GETs and caches them for 15 s (M13).

### CPU, memory and storage

* **Whole benchmark** (3 sizes: setup, ingestion, workflow, queries): 23.8 s user CPU, 0.9 s system, peak RSS 483 MB.
  Peak RSS is mostly the analysis libraries (pandas, numpy, igraph, scikit-learn) plus one large case in memory.
* **Database size:** 10.2 / 28.3 / 97.2 MB (small / medium / large).
* **Largest tables at the large size:**
  * `trinetra_records` 17.0 MB
  * `trinetra_context_snapshots` 15.4 MB (full context copy per update, hash-chained)
  * `trinetra_timeline_events` 8.5 MB
  * `trinetra_graph_edges` 5.9 MB
  * `trinetra_er_runs` 5.6 MB

  Context snapshots are the largest avoidable overhead; see the limitations below.

## Load, stress and resilience

| Scenario | Result | Evidence |
|---|---|---|
| 10 concurrent API clients × 5 requests (two users, one not a member) | No errors; members get 200, the non-member 403 | `test_concurrent_api_clients_get_consistent_answers` |
| Concurrent workflows and the per-case/global caps | Caps enforced; excess refused | `test_trinetra_orchestration.py::test_22_concurrent_workflows_and_capacity` |
| Ingestion queue backpressure | Bounded queue → `CAPACITY_EXCEEDED` (429), capacity released | `test_trinetra_ingestion_engine.py::test_async_processing_reports_status_and_bounded_queue`, `test_trinetra_m01.py::test_http_upload_capacity_is_bounded_before_reading_second_body` |
| Resource exhaustion in parsing | A memory-limit breach in the isolated parser becomes `InvalidSource` | `test_trinetra_security.py::test_isolated_parsing_matches_in_process_and_contains_failures` |
| Growing datasets | Linear growth from 289 to 4,133 records in ingestion and workflow | this report |
| Interrupted agent execution / workflow recovery | Interrupted workflows recovered after restart | `test_trinetra_orchestration.py::test_12_workflow_recovery_after_interruption`, `test_09_agent_timeout`, `test_10_retry_handling` |
| Interrupted ingestion | Jobs marked `INTERRUPTED_BY_RESTART` | `test_trinetra_ingestion_engine.py::test_restart_marks_interrupted_jobs` |
| Database unavailable | API answers 503 `DATABASE_UNAVAILABLE` with `Retry-After` (was a generic 500) | `test_database_unavailable_is_a_503_not_a_crash` |
| AI provider failure | Deterministic fallback, typed reason | `test_trinetra_assistant.py::test_model_provider_failures_fall_back_to_deterministic` (5 cases) |
| Backup restoration | Verified restore; tampering detected | `test_trinetra_security.py::test_backup_restore_verifies_integrity_and_detects_tampering` |

## Practical scalability limits (measured or derived)

* **Single writer.** One SQLite file and one process. Writes are serialized by a process lock. That suits a single
  investigation unit, not many concurrent heavy ingestions.
* **Cases are analyzed in memory.** Analysis loads a whole case. At about 0.85 ms per record in the workflow, a
  100,000-record case takes about 1.5 minutes of workflow time. Memory was not measured at that size; extrapolating the
  4,133-record peak suggests several GB, which is unverified.
* **The timeline page downloads every event.** About 1.2 KB per event decoded, 0.14 KB transferred. Above about 50,000
  events the page will be slow; server-side paging in the GUI would be needed.
* **Assistant index:** 50,000 records per case (M14 cap), BM25 in Python.
* **Context snapshots** store full copies: 15 MB at 4k records, and they grow with every context update.
* **Isolated parsing** adds about 0.1 s per file.

## Reproduce

```bash
venv/bin/python scripts/benchmarks/trinetra_benchmark.py --sizes small,medium,large --out /tmp/bench.json
venv/bin/python scripts/benchmarks/trinetra_benchmark.py --sizes small,medium --isolate-parsing --out /tmp/bench_iso.json
```
