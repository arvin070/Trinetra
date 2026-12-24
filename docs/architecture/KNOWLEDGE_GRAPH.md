# TRINETRA knowledge graph (program Module 06)

Code: `dfap/trinetra/graph/{build,analysis,service,api}.py`. Migration `007_knowledge_graph.sql`.
Graph contract version `trinetra.graph.v1`.

## 1. Audit (M06.01)

| Existing component | Finding | Decision |
|---|---|---|
| `dfap/graph.py` `DFAPGraphService` | python-igraph graph over WP1.1 Parquet events and entities; k-hop subgraph, time windows, temporal paths; in-memory and SQLite backends | Library reused (python-igraph is a declared dependency); the service stays for the frozen pipeline because it cannot read TRINETRA records |
| `dfap/wp4/network.py` `NetworkService.to_cytoscape_payload` | Deterministic Cytoscape serializer | **Reused** as the visualization contract (`GET …/graph/visualization`) |
| networkx 3.7 | Installed transitively, not declared | Not used; one graph library (igraph) |
| Neo4j | Not installed | Not introduced (§5) |
| M05 output | Entities, assignments, attributions (`relationships.observed`), candidate matches, disputes, conflicts, `entity_interface` artifact | Graph input (validated: hash-checked run JSON; the ER run version is pinned to the workflow's) |
| M03 output | Source-stated interactions, co-attributions, probabilistic identifier correlations, contested identifiers, reviews | Graph input |

Verification of M01–M05 before starting: full regression **1098 passed**. TRINETRA suites: 283 passed.

## 2. Data model (M06.02)

**Nodes** are resolved entities (`ENT-…`): PERSON, ORGANIZATION, PHONE, EMAIL, FINANCIAL_ACCOUNT,
DEVICE, SIM_IDENTIFIER, IP_ADDRESS, SOCIAL_ACCOUNT, NETWORK_SESSION and ACCOUNT_USERNAME. Node
fields:
* `label`, `resolution_status`, `verification_status`;
* `evidence_ids`, `first_seen`, `last_seen`, `mentions`;
* `shared_identifier`, `contested` (fusion attribution-conflict correlation ids), `disputed`;
* `entity_version`.

**Edges** (`EDG-…`, deterministic from case, type, endpoints and direction; one per type and endpoints):

| Type | Direction | Source | Default status |
|---|---|---|---|
| `USES_IDENTIFIER` | person/org → identifier | M05 source attribution (actor role, the same records) | OBSERVED |
| `CALLED`, `TRANSFERRED_TO`, `EMAILED`, `INTERACTED_WITH`, `CONNECTED_TO`, `ACCESSED`, `ASSOCIATED_WITH` | directed | M03 source-stated interactions between identifiers | OBSERVED |
| `CO_ATTRIBUTED` | undirected | M03: two identifiers of the acting party of one record | OBSERVED |
| `POSSIBLE_SAME_IDENTIFIER` | undirected | M03 probabilistic correlation | INFERRED / CANDIDATE / VERIFIED / REJECTED |
| `POSSIBLE_SAME_ENTITY` | undirected | M05 ambiguous match awaiting review | CANDIDATE |

Each edge carries:
* `evidence_refs`: up to 200 (case, evidence, record, row SHA-256), plus `evidence_count`;
* the validity period `first_seen` … `last_seen`, taken from record timestamps, and `occurrences` per day;
* `provenance`: the source run versions and correlation or review ids;
* `amounts` per currency, for transfers;
* `contradicting_evidence`: contested identifiers and disputed entities touching the edge.

**Statuses**:

| Status | Meaning |
|---|---|
| OBSERVED | stated by source records |
| VERIFIED | confirmed by an investigator |
| INFERRED | algorithmic, above threshold |
| CANDIDATE | awaiting review |
| DISPUTED | contradicted |
| REJECTED | kept for traceability only |

Only OBSERVED and VERIFIED are facts. API responses flag them with `is_fact`.

## 3. Construction, versions and incremental updates (M06.03)

* `build_graph` is pure and deterministic, so the same inputs give the same `content_sha256`.
* A build is a new immutable version only when its inputs change (ER run, fusion run). An unchanged rebuild returns the existing version.
* Each version stores:
  * nodes and edges (indexed by case and version, by type, label key, source, target, and type with status);
  * statistics, and a delta against the previous version (added, removed and changed nodes and edges, plus status changes).
* `trinetra_graph_edge_history` records ADDED, REMOVED and CHANGED per edge and version. Historical relationships remain queryable in their versions, and `diff` compares any two.
* Duplicates are prevented by deterministic ids (primary keys) and by merging the evidence of repeated observations into one edge.

## 4. Analysis (M06.04–M06.07)

All analysis runs on a view:
* edges whose status is in `statuses` (default OBSERVED and VERIFIED);
* optionally inside a time window, where undated edges are excluded;
* optionally limited to edge types.

Every result includes its `basis` (statuses, window and size) and the interpretation:

> Graph measures describe positions in the recorded relationships of this case only. They are
> investigative leads about structure and data coverage, not evidence of involvement, intent or
> guilt; missing evidence changes them.

| Analysis | Method |
|---|---|
| Degree, in/out degree | igraph |
| Betweenness | Brandes on the undirected projection, normalized; exact up to 20,000 nodes, otherwise cutoff 4 (stated) |
| PageRank | directed, damping 0.85, weights = evidence count |
| Communities | Louvain multilevel (igraph), undirected, weighted, seeded for reproducibility; modularity reported |
| Connected components | weak components, with isolated nodes counted |
| Neighbourhood | breadth-first, depth ≤ 4, at most 5,000 nodes (`truncated` flag) |
| Shortest path | breadth-first over allowed statuses, at most 6 hops; the answer says indirect association is not a relationship |
| Timeline | occurrences, active edges, new edges and active nodes per day, week or month |
| Temporal sequences | A→B then B→C within a window, labelled `TEMPORAL_ORDER_ONLY`: coincidence in the evidence, not causation |

Traceability:
* Node and edge detail endpoints return the evidence references and edge history.
* Contradictory evidence is attached, never dropped.
* Inferred and candidate edges are excluded from default analysis and labelled non-facts.

## 5. Storage decision: SQLite + igraph, not Neo4j (M06.09)

The benchmark ([M06_TEST_REPORT.md](../testing/M06_TEST_REPORT.md) §3) measures analytics and SQLite
persistence at increasing sizes. A case graph is built, versioned and analysed per case:
* query patterns are case-scoped neighbourhoods, paths and whole-graph metrics;
* versions must commit atomically with the case audit trail, in the same database as the evidence;
* the deployment target is a single workstation.

Neo4j would add a second datastore, a second authorization surface and cross-store consistency
problems, without a measured need at the sizes TRINETRA cases reach. Revisit it if cases routinely
exceed the largest size the benchmark completes interactively.

## 6. Security (M06.11)

* **Access:** every build and query authorizes the case (`VERIFY_EVIDENCE`). Graphs are built only from that case's runs and records.
* **No cross-case discovery:** there is no cross-case query; an id from another case returns 404.
* **Query audit:** every query is written to `trinetra_graph_query_audit` (who, what, parameters, result size, version); the table is append-only.
* **Build audit:** builds are logged in the LDRM HMAC audit journal (`GRAPH_VERSION_CREATED`).
* **Limits:** depth, nodes, results, pagination and path length are capped, and requests are rate limited per credential.
