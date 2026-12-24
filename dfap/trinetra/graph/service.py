"""Case-scoped knowledge graph service (program Module 06).

* Builds a graph version from the latest validated entity-resolution run (required) and fusion
  run (optional) of one case. Unchanged inputs return the existing version (idempotent); otherwise
  a new immutable version is stored with nodes, edges, statistics and a delta, and edge history
  records which relationships were added, removed or changed. Older versions stay queryable.
* Every query authorizes the case, runs within resource limits, and is written to the query audit.
* No query spans cases; there is no cross-case endpoint.
"""
from __future__ import annotations

import json
import threading
import uuid
from collections import Counter, OrderedDict
from datetime import datetime, timezone

from dfap.trinetra.access import READ
from dfap.trinetra.db import apply_migrations
from dfap.trinetra.errors import EvidenceIntegrityError, NotFound, ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.graph import analysis as A
from dfap.trinetra.graph.build import GRAPH_VERSION, build_graph, graph_delta
from dfap.trinetra.log import get_logger
from dfap.trinetra.resolution.similarity import fold

log = get_logger("graph")


def _now():
    return datetime.now(timezone.utc).isoformat()


class GraphService:
    def __init__(self, engine, *, events=None, cache_size: int = 4):
        self.engine, self.guard, self.repository, self.audit = engine, engine.guard, engine.repository, engine.audit
        self.events = events
        self._cache: OrderedDict = OrderedDict()
        self._cache_size = cache_size
        self._cache_lock = threading.Lock()
        apply_migrations(self.repository)

    def _db(self):
        return self.repository.connection

    # ------------------------------------------------------------------ inputs
    def _latest_run(self, table, case_id):
        row = self._db().execute(f"SELECT version, output, output_sha256 FROM {table} WHERE case_id=? "
                                 "ORDER BY version DESC LIMIT 1", (case_id,)).fetchone()
        if row is None:
            return None
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        out = json.loads(row["output"])
        out["run_version"], out["output_sha256"] = row["version"], row["output_sha256"]
        return out

    # ------------------------------------------------------------------ build
    def build(self, *, credential: str, case_id: str) -> dict:
        return self.build_for(self.guard.require(credential, case_id, READ), case_id)

    def build_for(self, user, case_id: str, *, workflow_id: str | None = None, should_stop=None,
                  expected_er_version: int | None = None) -> dict:
        """Build for a principal already authorized for ``case_id`` (orchestrator use)."""
        stop = should_stop or (lambda: None)
        with self.repository.lock:
            er = self._latest_run("trinetra_er_runs", case_id)
            if er is None:
                raise NotFound("No entity resolution run exists for this case; resolve entities first")
            if expected_er_version is not None and er["run_version"] != expected_er_version:
                raise ValidationFailed(f"Entity resolution run v{expected_er_version} is no longer the latest "
                                       f"(v{er['run_version']}); refusing to build from stale input")
            fusion = self._latest_run("trinetra_fusion_runs", case_id)
            stop()
            times = {r["record_id"]: r["occurred_at"] for r in self.engine.case_records(case_id, include_duplicates=True)}
            graph = build_graph(case_id, er, fusion, times)
            stop()
            digest = sha256_text(canonical_json(graph["input"]))
            with self.repository.transaction():
                latest = self._db().execute("SELECT * FROM trinetra_graph_versions WHERE case_id=? ORDER BY version "
                                            "DESC LIMIT 1", (case_id,)).fetchone()
                if latest and latest["input_digest"] == digest and latest["graph_version"] == GRAPH_VERSION:
                    return {**self._version_row(latest), "unchanged": True}
                previous = self._load(case_id, latest["version"]) if latest else None
                version = latest["version"] + 1 if latest else 1
                delta = graph_delta(previous, graph)
                stats = self._stats(graph)
                self._db().execute("INSERT INTO trinetra_graph_versions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                   (case_id, version, _now(), user.user_id, GRAPH_VERSION, er["run_version"],
                                    fusion["run_version"] if fusion else None, digest, len(graph["nodes"]),
                                    len(graph["edges"]), canonical_json(stats), canonical_json(delta),
                                    graph["content_sha256"]))
                self._db().executemany(
                    "INSERT INTO trinetra_graph_nodes VALUES (?,?,?,?,?,?,?)",
                    [(case_id, version, n["node_id"], n["node_type"], n["label"], fold(n["label"]), canonical_json(n))
                     for n in graph["nodes"].values()])
                self._db().executemany(
                    "INSERT INTO trinetra_graph_edges VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    [(case_id, version, e["edge_id"], e["edge_type"], e["source"], e["target"], e["status"],
                      e["first_seen"], e["last_seen"], e["evidence_count"], canonical_json(e))
                     for e in graph["edges"].values()])
                history = [(case_id, k, version, "ADDED", graph["edges"][k]["status"]) for k in delta["added_edges"]] + \
                          [(case_id, k, version, "REMOVED", None) for k in delta["removed_edges"]] + \
                          [(case_id, k, version, "CHANGED", graph["edges"][k]["status"]) for k in delta["changed_edges"]]
                self._db().executemany("INSERT INTO trinetra_graph_edge_history VALUES (?,?,?,?,?)", history)
                self.audit.log_event("GRAPH_VERSION_CREATED", "TRINETRAKnowledgeGraph", case_id, user.user_id,
                                     {"version": version, "content_sha256": graph["content_sha256"],
                                      "er_run_version": er["run_version"],
                                      "fusion_run_version": fusion["run_version"] if fusion else None,
                                      "nodes": len(graph["nodes"]), "edges": len(graph["edges"])})
                row = self._db().execute("SELECT * FROM trinetra_graph_versions WHERE case_id=? AND version=?",
                                         (case_id, version)).fetchone()
        result = {**self._version_row(row), "unchanged": False}
        self._publish(case_id, result, workflow_id)
        return result

    @staticmethod
    def _stats(graph):
        nodes, edges = graph["nodes"].values(), graph["edges"].values()
        return {"node_types": dict(sorted(Counter(n["node_type"] for n in nodes).items())),
                "edge_types": dict(sorted(Counter(e["edge_type"] for e in edges).items())),
                "edge_statuses": dict(sorted(Counter(e["status"] for e in edges).items())),
                "contested_nodes": sum(1 for n in nodes if n["contested"]),
                "edges_with_contradicting_evidence": sum(1 for e in edges if e["contradicting_evidence"]),
                "undated_edges": sum(1 for e in edges if not e["first_seen"])}

    @staticmethod
    def _version_row(row) -> dict:
        delta = json.loads(row["delta"])
        return {"case_id": row["case_id"], "version": row["version"], "created_at": row["created_at"],
                "created_by": row["created_by"], "graph_version": row["graph_version"],
                "er_run_version": row["er_run_version"], "fusion_run_version": row["fusion_run_version"],
                "nodes": row["nodes"], "edges": row["edges"], "content_sha256": row["content_sha256"],
                "stats": json.loads(row["stats"]),
                "delta_counts": {k: len(v) for k, v in delta.items()}, "delta": delta}

    def _publish(self, case_id, result, workflow_id):
        if self.events is None or workflow_id is not None:  # inside a workflow the orchestrator announces it
            return
        from dfap.trinetra.orchestration.events import Event, EventType
        try:
            self.events.publish(Event(event_type=EventType.GRAPH_UPDATED, case_id=case_id, source_agent=
                                      "A04-LINK-ANALYSIS", correlation_id=f"graph:{case_id}:{result['version']}",
                                      payload={"graph_version": result["version"], "nodes": result["nodes"],
                                               "edges": result["edges"], "delta_counts": result["delta_counts"]},
                                      dedup_key=f"graph:{result['version']}:updated"))
        except Exception:
            log.warning("graph event rejected")

    # ------------------------------------------------------------------ loading
    def _version(self, case_id, version=None) -> int:
        row = self._db().execute("SELECT max(version) AS v FROM trinetra_graph_versions WHERE case_id=?",
                                 (case_id,)).fetchone()
        if row["v"] is None:
            raise NotFound("No graph exists for this case; build it first")
        if version is None:
            return row["v"]
        if not isinstance(version, int) or not 1 <= version <= row["v"]:
            raise NotFound("Graph version not found")
        return version

    def _load(self, case_id, version) -> dict:
        key = (case_id, version)
        with self._cache_lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        with self.repository.lock:
            meta = self._db().execute("SELECT content_sha256 FROM trinetra_graph_versions WHERE case_id=? AND "
                                      "version=?", (case_id, version)).fetchone()
            nodes = {r["node_id"]: json.loads(r["node"]) for r in self._db().execute(
                "SELECT node_id, node FROM trinetra_graph_nodes WHERE case_id=? AND version=?", (case_id, version))}
            edges = {r["edge_id"]: json.loads(r["edge"]) for r in self._db().execute(
                "SELECT edge_id, edge FROM trinetra_graph_edges WHERE case_id=? AND version=?", (case_id, version))}
        if meta is None or sha256_text(canonical_json({"nodes": nodes, "edges": edges})) != meta["content_sha256"]:
            raise EvidenceIntegrityError()
        graph = {"nodes": nodes, "edges": edges}
        with self._cache_lock:
            self._cache[key] = graph
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return graph

    def _authorized(self, credential, case_id, version=None):
        user = self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            v = self._version(case_id, version)
        return user, v, self._load(case_id, v)

    def _audit(self, user, case_id, version, kind, params, count):
        with self.repository.lock:
            self._db().execute("INSERT INTO trinetra_graph_query_audit VALUES (?,?,?,?,?,?,?,?)",
                               (f"GQ-{uuid.uuid4().hex[:16].upper()}", case_id, version, user.user_id, kind,
                                canonical_json(params), count, _now()))

    def _view(self, graph, statuses=None, start=None, end=None, edge_types=None):
        return A.GraphView(graph["nodes"], graph["edges"], statuses, start, end, edge_types)

    # ------------------------------------------------------------------ reads
    def versions(self, *, credential, case_id) -> list[dict]:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_graph_versions WHERE case_id=? ORDER BY version",
                                      (case_id,)).fetchall()
        out = []
        for r in rows:
            item = self._version_row(r)
            item.pop("delta")
            out.append(item)
        return out

    def summary(self, *, credential, case_id, version=None) -> dict:
        user, v, _ = self._authorized(credential, case_id, version)
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_graph_versions WHERE case_id=? AND version=?",
                                     (case_id, v)).fetchone()
        self._audit(user, case_id, v, "SUMMARY", {}, 1)
        return {**self._version_row(row), "interpretation": A.INTERPRETATION}

    def search_nodes(self, *, credential, case_id, node_type=None, q=None, offset=0, limit=100, version=None):
        user, v, graph = self._authorized(credential, case_id, version)
        if offset < 0 or not 1 <= limit <= 500:
            raise ValidationFailed("offset must be >= 0 and limit 1..500")
        key = fold(q) if q else None
        if q and len(q) > 100:
            raise ValidationFailed("search text is too long")
        items = [n for n in sorted(graph["nodes"].values(), key=lambda n: n["node_id"])
                 if (node_type is None or n["node_type"] == node_type) and (key is None or key in fold(n["label"]))]
        self._audit(user, case_id, v, "SEARCH_NODES", {"node_type": node_type, "q": bool(q)}, len(items))
        return {"version": v, "total": len(items), "offset": offset, "limit": limit, "items": items[offset:offset + limit]}

    def search_edges(self, *, credential, case_id, edge_type=None, status=None, node_id=None, offset=0, limit=100,
                     version=None):
        user, v, graph = self._authorized(credential, case_id, version)
        if offset < 0 or not 1 <= limit <= 500:
            raise ValidationFailed("offset must be >= 0 and limit 1..500")
        items = [e for e in sorted(graph["edges"].values(), key=lambda e: e["edge_id"])
                 if (edge_type is None or e["edge_type"] == edge_type) and (status is None or e["status"] == status)
                 and (node_id is None or node_id in (e["source"], e["target"]))]
        self._audit(user, case_id, v, "SEARCH_EDGES", {"edge_type": edge_type, "status": status, "node": node_id},
                    len(items))
        return {"version": v, "total": len(items), "offset": offset, "limit": limit, "items": items[offset:offset + limit]}

    def node(self, *, credential, case_id, node_id, version=None) -> dict:
        user, v, graph = self._authorized(credential, case_id, version)
        node = graph["nodes"].get(node_id)
        if node is None:
            raise NotFound("Node not found in this graph")
        incident = [e for e in graph["edges"].values() if node_id in (e["source"], e["target"])]
        refs = {r["record_id"]: r for e in incident for r in e["evidence_refs"]}
        self._audit(user, case_id, v, "NODE", {"node_id": node_id}, len(incident))
        return {"version": v, "node": node, "edges": sorted(incident, key=lambda e: e["edge_id"]),
                "evidence_refs": [refs[k] for k in sorted(refs)][:500],
                "by_status": dict(Counter(e["status"] for e in incident))}

    def edge(self, *, credential, case_id, edge_id, version=None) -> dict:
        user, v, graph = self._authorized(credential, case_id, version)
        edge = graph["edges"].get(edge_id)
        if edge is None:
            raise NotFound("Edge not found in this graph")
        with self.repository.lock:
            history = [dict(r) for r in self._db().execute(
                "SELECT version, change, status FROM trinetra_graph_edge_history WHERE case_id=? AND edge_id=? "
                "ORDER BY version", (case_id, edge_id))]
        self._audit(user, case_id, v, "EDGE", {"edge_id": edge_id}, 1)
        from dfap.trinetra.graph.build import EDGE_TYPES
        return {"version": v, "edge": edge, "meaning": EDGE_TYPES.get(edge["edge_type"]), "history": history,
                "is_fact": edge["status"] in A.FACT_STATUSES,
                "note": "OBSERVED/VERIFIED relationships are stated by sources or confirmed by investigators; "
                        "INFERRED and CANDIDATE relationships are hypotheses and must not be treated as facts."}

    def neighborhood(self, *, credential, case_id, node_id, depth=1, statuses=None, max_nodes=500, version=None,
                     start=None, end=None):
        user, v, graph = self._authorized(credential, case_id, version)
        out = A.neighborhood(self._view(graph, statuses, start, end), node_id, depth, max_nodes)
        self._audit(user, case_id, v, "NEIGHBORHOOD", {"node_id": node_id, "depth": depth, "statuses": statuses},
                    len(out["nodes"]))
        return {"version": v, **out}

    def path(self, *, credential, case_id, source, target, max_depth=4, statuses=None, version=None):
        user, v, graph = self._authorized(credential, case_id, version)
        out = A.shortest_path(self._view(graph, statuses), source, target, max_depth)
        self._audit(user, case_id, v, "PATH", {"source": source, "target": target, "max_depth": max_depth},
                    out.get("length", 0))
        return {"version": v, **out}

    def analytics(self, *, credential, case_id, metric="centrality", statuses=None, start=None, end=None,
                  top=25, version=None):
        user, v, graph = self._authorized(credential, case_id, version)
        view = self._view(graph, statuses, start, end)
        if metric == "centrality":
            out = A.centrality(view, top)
        elif metric == "communities":
            out = A.communities(view)
        elif metric == "components":
            out = A.components(view)
        else:
            raise ValidationFailed("metric must be centrality, communities or components")
        self._audit(user, case_id, v, f"ANALYTICS_{metric.upper()}", {"statuses": statuses, "window": [start, end]},
                    view.g.ecount())
        return {"version": v, "metric": metric, **out}

    def timeline(self, *, credential, case_id, bucket="week", statuses=None, start=None, end=None, version=None):
        user, v, graph = self._authorized(credential, case_id, version)
        out = A.evolution(self._view(graph, statuses, start, end), bucket)
        self._audit(user, case_id, v, "TIMELINE", {"bucket": bucket, "window": [start, end]}, len(out["series"]))
        return {"version": v, **out}

    def sequences(self, *, credential, case_id, window_hours=24, statuses=None, version=None):
        user, v, graph = self._authorized(credential, case_id, version)
        out = A.temporal_sequences(self._view(graph, statuses), window_hours)
        self._audit(user, case_id, v, "SEQUENCES", {"window_hours": window_hours}, len(out["sequences"]))
        return {"version": v, **out}

    def diff(self, *, credential, case_id, from_version, to_version):
        user = self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            a, b = self._version(case_id, from_version), self._version(case_id, to_version)
        out = graph_delta(self._load(case_id, a), self._load(case_id, b))
        self._audit(user, case_id, b, "DIFF", {"from": a, "to": b}, sum(len(x) for x in out.values()))
        return {"from_version": a, "to_version": b, **out}

    def visualization(self, *, credential, case_id, node_id=None, depth=1, statuses=None, max_nodes=300,
                      version=None, include_record_ids=True):
        """Cytoscape payload for the Module 13 command centre (reuses the WP4 deterministic serializer).

        ``include_record_ids=False`` (M16) omits the per-edge record id lists (up to 50 per edge); the counts stay
        in ``metadata.evidence_count`` and the records are read per edge from ``/graph/edges/{edge}``."""
        from dfap.wp4.network import NetworkService

        user, v, graph = self._authorized(credential, case_id, version)
        if not 1 <= max_nodes <= 2000:
            raise ValidationFailed("max_nodes must be 1..2000")
        view = self._view(graph, statuses or ("OBSERVED", "VERIFIED", "INFERRED", "CANDIDATE", "DISPUTED"))
        if node_id:
            part = A.neighborhood(view, node_id, depth, max_nodes)
            nodes, edges, truncated = part["nodes"], part["edges"], part["truncated"]
        else:
            degree = Counter()
            for e in view.edges.values():
                degree[e["source"]] += 1
                degree[e["target"]] += 1
            keep = {n for n, _ in sorted(degree.items(), key=lambda kv: (-kv[1], kv[0]))[:max_nodes]}
            nodes = [graph["nodes"][n] for n in sorted(keep)]
            edges = [e for e in view.edges.values() if e["source"] in keep and e["target"] in keep]
            truncated = len(degree) > max_nodes
        payload = NetworkService.to_cytoscape_payload({
            "nodes": [{"id": n["node_id"], "label": n["label"], "node_type": n["node_type"],
                       "hop_distance": n.get("hop", 0),
                       "metadata": {"verification_status": n["verification_status"], "contested": bool(n["contested"]),
                                    "shared_identifier": n["shared_identifier"]}} for n in nodes],
            "edges": [{"id": e["edge_id"], "source": e["source"], "target": e["target"],
                       "relationship_type": e["edge_type"], "relationship_status": e["status"],
                       "evidence_event_ids": [r["record_id"] for r in e["evidence_refs"][:50]] if include_record_ids
                       else [],
                       "timestamp": e["first_seen"],
                       "metadata": {"evidence_count": e["evidence_count"], "last_seen": e["last_seen"],
                                    "is_fact": e["status"] in A.FACT_STATUSES,
                                    "contradicted": bool(e["contradicting_evidence"])}} for e in edges]}).to_dict()
        self._audit(user, case_id, v, "VISUALIZATION", {"node_id": node_id, "max_nodes": max_nodes},
                    len(payload["nodes"]))
        return {"version": v, "format": "cytoscape", "truncated": truncated, **payload,
                "legend": {"OBSERVED": "solid", "VERIFIED": "solid-bold", "INFERRED": "dashed", "CANDIDATE": "dotted",
                           "DISPUTED": "red-dashed"}, "interpretation": A.INTERPRETATION}

    def query_audit(self, *, credential, case_id, limit=100):
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_graph_query_audit WHERE case_id=? ORDER BY at DESC "
                                      "LIMIT ?", (case_id, max(1, min(limit, 1000)))).fetchall()
        return [{**dict(r), "parameters": json.loads(r["parameters"])} for r in rows]
