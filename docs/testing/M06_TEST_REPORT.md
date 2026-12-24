# Module 06 test report — Link Analysis Agent and Knowledge Graph

Date: 2026-12-23. Host: 12th Gen Intel Core i5-12450HX, 12 logical CPUs, 15.3 GiB RAM, Linux,
Python 3.13.18. Data: synthetic only.

## 1. Results

| Run | Result |
|---|---|
| Before M06 (baseline; M01–M05), `pytest tests` | **1098 passed** |
| New suite `tests/test_trinetra_knowledge_graph.py` | **14 passed**, stable over 3 repeated runs |
| All TRINETRA suites and the compatibility gate | 283 passed before the new suite (14 added) |
| **Full regression after M06**, `venv/bin/python -m pytest tests -q -p no:cacheprovider` | **1112 passed**, 0 failed, 0 errors, 0 skipped, 737 warnings, 631.5 s |

1112 − 1098 = 14 new tests. Six assertions in five M04 tests were updated, because they encoded
"Link Analysis is pending", which M06 deliberately changes. No assertion was removed or weakened.

| Test | Covers |
|---|---|
| `test_graph_construction_is_evidence_backed_typed_and_deduplicated` | nodes = resolved entities; typed edges; every reference resolves to a stored row hash; one edge per (type, endpoints); candidates are CANDIDATE |
| `test_deterministic_and_idempotent` | identical content hash; an unchanged rebuild reuses the version |
| `test_contradictory_relationships_are_preserved` | contested identifiers and investigator disputes carried as contradicting evidence |
| `test_incremental_versions_history_and_diff` | new evidence → version 2, delta, edge history ADDED, old version queryable, triggers refuse edits |
| `test_stale_entity_input_is_refused`, `test_graph_requires_entity_resolution` | input validation |
| `test_centrality_components_and_communities_on_known_graphs` | star centre ranked first; PageRank sums to 1; components 5/3/2; deterministic communities |
| `test_analytics_exclude_hypotheses_by_default` | CANDIDATE edges excluded unless requested; unknown statuses refused |
| `test_bounded_traversal_and_limits` | depth and node caps, truncation flag, bounded path search |
| `test_time_filtered_graph_evolution_and_sequences` | time windows (undated excluded), monthly evolution, `TEMPORAL_ORDER_ONLY` sequences |
| `test_node_and_edge_evidence_details` | `is_fact` flags; node evidence; search; limits |
| `test_case_isolation_and_query_audit` | 401 / 403 / no cross-case graph; every query audited; audit append-only |
| `test_orchestration_integration` | A04 registered and available; runs after ER; INFERRED centrality findings with evidence; GRAPH_UPDATED; context `graph_refs`; incremental re-run unchanged |
| `test_api_routes` | every route, validation errors, Cytoscape visualization, OpenAPI |

## 2. Demonstration (synthetic M05 output, `generate_extended(7, 60)`)

Fusion and entity-resolution runs over 395 records produced graph version 1:
* **Size:** 824 nodes (173 persons) and 1,497 edges.
* **Edge types:**
  * USES_IDENTIFIER: 501
  * CALLED: 332
  * CO_ATTRIBUTED: 168
  * POSSIBLE_SAME_ENTITY: 163
  * TRANSFERRED_TO: 158
  * INTERACTED_WITH: 109
  * EMAILED: 64
  * POSSIBLE_SAME_IDENTIFIER: 2
* **Statuses:** 1,332 OBSERVED, 164 CANDIDATE (excluded from default analysis) and 1 REJECTED (kept for traceability).
* **Contradictions:** 20 contested nodes, and 144 edges carrying contradicting evidence.
* **Analysis:** 54 communities (modularity 0.884).
* **Build time:** 0.12 s; an unchanged rebuild was recognized.

The highest-betweenness node was a shared social account that every synthetic person posted to.
This shows why centrality is reported as structure, never as involvement.

## 3. Benchmark (`scripts/benchmark_trinetra_graph.py` → [M06_benchmark.json](M06_benchmark.json))

Synthetic preferential-attachment graphs; each size runs in its own process with a 6 GiB
address-space limit and a 30-minute timeout. Times are seconds.

| Edges | Nodes | View | Centrality | Communities | Components | Neighbourhood (2 hops, hub) | Shortest path | Timeline | SQLite persist | SQLite load | Peak RSS |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1,000 | 333 | 0.09 | 0.02 | 0.001 | 0.000 | 0.000 | 0.000 | 0.001 | 0.01 | 0.01 | 0.04 GiB |
| 10,000 | 3,333 | 0.05 | 0.73 | 0.02 | 0.001 | 0.003 | 0.001 | 0.01 | 0.07 | 0.06 | 0.09 GiB |
| 100,000 | 33,333 | 0.19 | 5.82 (betweenness cutoff 3) | 0.31 | 0.006 | 0.009 | 0.02 | 0.15 | 0.73 | 0.94 | 0.54 GiB |
| 1,000,000 | 333,333 | 2.21 | 0.78 (betweenness not computed) | 8.03 | 0.12 | 0.05 | 0.17 | 1.53 | 8.92 | 10.00 | 5.04 GiB |

End to end, from 9,816 resolved synthetic records (20,759 entities, 18,217 edges, without a
fusion run): resolution 4.87 s, then graph construction 0.49 s.

Optimizations found by the benchmark:
* Indexing identifier references cut end-to-end construction from 9.82 s to 0.49 s. Before, each candidate and each disputed entity triggered a full entity scan.
* Exact betweenness cut-offs: exact up to 20,000 nodes; path-length cutoff 3 up to 150,000 nodes (29.3 s → 5.8 s at 100k edges); above that it is not computed, which is stated in the result.

The first benchmark run, before these changes, timed out at 1M edges.

**Storage decision:** at the largest measured size, all case-scoped queries (neighbourhood, path,
components) answer in under 0.2 s from the in-memory igraph view. Persisting or loading a
1M-edge version takes about 9–10 s in SQLite. That does not justify a second datastore such as
Neo4j; see [KNOWLEDGE_GRAPH.md §5](../architecture/KNOWLEDGE_GRAPH.md).

## 4. Known limitations

* Betweenness is approximate between 20,000 and 150,000 nodes and not computed above that. Degree and PageRank are always computed.
* A 1M-edge graph needs about 5 GiB of resident memory, because all nodes and edges are held as Python dicts plus the igraph view. Loading is cached per version (LRU of 4).
* Interaction edges exist only where a fusion run exists. Record-level fusion correlations (TEMPORAL_CO_OCCURRENCE) are not represented as entity edges.
* Temporal sequences are reported at relationship level (first-seen times), not per occurrence.
* The visualization contract is the WP4 Cytoscape payload. Module 13 decides layout and styling.
* Live updates use the Module 04 WebSocket; the legacy Socket.IO frontend is not connected yet.
