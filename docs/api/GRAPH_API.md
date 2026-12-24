# Knowledge graph API (Module 06)

Base path: `/api/trinetra/v1/cases/{case_id}/graph`. It is mounted by `create_app(..., graph=…)` and
included automatically with `orchestration=` and `build_services(...).app()`.

* **Authentication:** every route needs `Authorization: Bearer …` (401) and case membership (403).
* **Audit and limits:** every route is audited in `trinetra_graph_query_audit` and rate limited per credential (429).
* **Errors:** `{"error", "detail", "error_id"?}`.
* **Common parameters:**
  * `version` (default latest);
  * `statuses` (comma-separated, default `OBSERVED,VERIFIED`);
  * `start` and `end` (ISO-8601 time window).

| Method & path | Purpose |
|---|---|
| `POST /build` | Build or refresh the graph from the latest ER and fusion runs (201). Returns version, counts, statistics and delta; `unchanged: true` when inputs did not change |
| `GET /` | Summary of a version, with the interpretation statement |
| `GET /versions` | All versions with counts and delta sizes |
| `GET /diff?from=&to=` | Added, removed and changed nodes and edges, and status changes, between versions |
| `GET /nodes?node_type=&q=&offset=&limit=` | Node search (label substring, folded) |
| `GET /nodes/{node_id}` | Node, incident edges, evidence references, edge counts by status |
| `GET /edges?edge_type=&status=&node_id=&offset=&limit=` | Edge search |
| `GET /edges/{edge_id}` | Edge with evidence, provenance, contradicting evidence, history, `is_fact` and meaning |
| `GET /neighborhood?node_id=&depth=&max_nodes=` | Bounded neighbourhood (depth 1–4, at most 5,000 nodes, `truncated`) |
| `GET /path?source=&target=&max_depth=` | Shortest path over allowed statuses (1–6 hops), or `found: false` |
| `GET /analytics?metric=centrality\|communities\|components&top=` | Graph intelligence, with its basis and limitations |
| `GET /timeline?bucket=day\|week\|month` | Relationship evolution |
| `GET /sequences?window_hours=` | Temporal-order sequences (`TEMPORAL_ORDER_ONLY`) |
| `GET /visualization?node_id=&depth=&max_nodes=` | Cytoscape payload for Module 13 (nodes and edges with status, fact flag, evidence count, contradiction flag; legend) |
| `GET /query-audit?limit=` | Recent graph queries for this case |

Example: `GET /api/trinetra/v1/cases/CASE-2026-001/graph/analytics?metric=centrality&top=3`

```json
{"version": 1, "metric": "centrality",
 "basis": {"statuses": ["OBSERVED", "VERIFIED"], "time_window": [null, null], "nodes": 824, "edges": 1332,
           "interpretation": "Graph measures describe positions in the recorded relationships of this case only. …"},
 "method": {"betweenness": "Brandes, undirected, normalized", "pagerank": "damping 0.85, weights = evidence count"},
 "nodes": [{"node_id": "ENT-…", "label": "news_desk", "node_type": "SOCIAL_ACCOUNT", "degree": 109,
            "betweenness": 0.72645, "pagerank": 0.053187}, "…"]}
```

Real-time updates: `GRAPH_UPDATED` events reach the case-scoped stream
`WS /api/trinetra/v1/cases/{case_id}/stream` (Module 04), which requires authentication and
re-checks case membership while connected.
