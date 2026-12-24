"""Graph intelligence, temporal analysis and bounded queries over a stored case graph (python-igraph).

Analyses run on a *view*: the edges whose status is in ``statuses`` (default OBSERVED and VERIFIED,
i.e. facts stated by sources or confirmed by investigators), optionally limited to a time window.
Inferred, candidate, disputed and rejected relationships are excluded unless the caller asks for
them, and every result says which statuses it used.

Interpretation (attached to every result): centrality, PageRank, communities and paths describe the
position of an entity in the *recorded* relationships of this case. They are investigative leads
about structure and data coverage; they are not evidence of involvement, intent or guilt.
"""
from __future__ import annotations

import random
from collections import Counter, defaultdict, deque
from datetime import datetime

import igraph as ig

from dfap.trinetra.errors import NotFound, ValidationFailed
from dfap.trinetra.graph.build import FACT_STATUSES, STATUSES

INTERPRETATION = ("Graph measures describe positions in the recorded relationships of this case only. They are "
                  "investigative leads about structure and data coverage, not evidence of involvement, intent or "
                  "guilt; missing evidence changes them.")
MAX_DEPTH, MAX_NODES, MAX_RESULTS = 4, 5_000, 1_000


def _statuses(statuses):
    statuses = tuple(statuses or FACT_STATUSES)
    bad = set(statuses) - set(STATUSES)
    if bad:
        raise ValidationFailed(f"Unknown edge status: {sorted(bad)}")
    return statuses


def _in_window(edge, start, end):
    if start is None and end is None:
        return True
    first, last = edge.get("first_seen"), edge.get("last_seen")
    if first is None:
        return False  # undated relationships cannot be placed in a time window
    return (end is None or first <= end) and (start is None or last >= start)


class GraphView:
    """An igraph projection of selected nodes and edges, with id maps."""

    def __init__(self, nodes: dict, edges: dict, statuses=None, start=None, end=None, edge_types=None):
        self.statuses = _statuses(statuses)
        self.start, self.end = start, end
        self.nodes = nodes
        self.edges = {k: e for k, e in edges.items() if e["status"] in self.statuses and _in_window(e, start, end)
                      and (not edge_types or e["edge_type"] in edge_types)}
        self.ids = sorted(nodes)
        self.index = {n: i for i, n in enumerate(self.ids)}
        ordered = sorted(self.edges.values(), key=lambda e: e["edge_id"])
        self.edge_ids = [e["edge_id"] for e in ordered]
        self.g = ig.Graph(n=len(self.ids), edges=[(self.index[e["source"]], self.index[e["target"]]) for e in ordered],
                          directed=True)
        self.g.es["weight"] = [max(1, e["evidence_count"]) for e in ordered]
        self.adj = defaultdict(set)
        for e in ordered:
            self.adj[e["source"]].add((e["target"], e["edge_id"]))
            self.adj[e["target"]].add((e["source"], e["edge_id"]))

    def basis(self):
        return {"statuses": list(self.statuses), "time_window": [self.start, self.end],
                "nodes": len(self.ids), "edges": len(self.edge_ids), "interpretation": INTERPRETATION}


# ------------------------------------------------------------------ intelligence
def centrality(view: GraphView, top: int = 25, betweenness_cutoff: int | None = None) -> dict:
    g = view.g
    if g.vcount() == 0:
        return {"basis": view.basis(), "nodes": []}
    und = g.as_undirected(combine_edges="sum")
    deg = g.degree(mode="all")
    indeg, outdeg = g.indegree(), g.outdegree()
    n = g.vcount()
    if betweenness_cutoff is not None:
        cutoff = betweenness_cutoff
    else:  # exact on case-sized graphs; bounded path length on large ones; skipped on very large ones
        cutoff = None if n <= 20_000 else (3 if n <= 150_000 else 0)
    btw = und.betweenness(directed=False, cutoff=cutoff) if cutoff != 0 else [0.0] * n
    norm = 2 / ((n - 1) * (n - 2)) if n > 2 else 0
    pr = g.pagerank(directed=True, damping=0.85, weights="weight") if g.ecount() else [1 / n] * n
    rows = []
    for i, node in enumerate(view.ids):
        if deg[i] == 0:
            continue
        rows.append({"node_id": node, "label": view.nodes[node]["label"], "node_type": view.nodes[node]["node_type"],
                     "degree": deg[i], "in_degree": indeg[i], "out_degree": outdeg[i],
                     "betweenness": round(btw[i] * norm, 6), "pagerank": round(pr[i], 6)})
    rows.sort(key=lambda r: (-r["betweenness"], -r["degree"], r["node_id"]))
    limitations = ["PageRank follows edge direction and evidence counts; betweenness uses the undirected projection."]
    if cutoff == 0:
        limitations.append(f"Betweenness was not computed: the graph has {n} nodes (above 150,000); ranking uses "
                           "degree and PageRank. Analyse a neighbourhood or time window for betweenness.")
    elif cutoff is not None:
        limitations.append(f"Betweenness is approximated with path-length cutoff {cutoff} (graph has {n} nodes).")
    return {"basis": view.basis(), "method": {"degree": "all-direction degree", "betweenness":
                                              "Brandes, undirected, normalized", "pagerank": "damping 0.85, "
                                              "weights = evidence count"},
            "nodes": rows[:max(1, min(top, MAX_RESULTS))], "ranked_nodes": len(rows), "limitations": limitations}


def communities(view: GraphView, max_listed: int = 50) -> dict:
    g = view.g
    active = [i for i, d in enumerate(g.degree(mode="all")) if d > 0]
    if not active:
        return {"basis": view.basis(), "communities": [], "modularity": None}
    sub = g.induced_subgraph(active).as_undirected(combine_edges="sum")
    random.seed(0)  # igraph draws from Python's RNG; fixed for reproducible output
    parts = sub.community_multilevel(weights="weight")
    groups = defaultdict(list)
    for local, cid in enumerate(parts.membership):
        groups[cid].append(view.ids[active[local]])
    ordered = sorted((sorted(m) for m in groups.values()), key=lambda m: (-len(m), m[0]))
    out = []
    for i, members in enumerate(ordered[:max_listed]):
        types = Counter(view.nodes[m]["node_type"] for m in members)
        out.append({"community": i, "size": len(members), "members": members[:200],
                    "node_types": dict(sorted(types.items()))})
    return {"basis": view.basis(), "method": "Louvain multilevel (igraph), undirected, weights = evidence count, "
                                             "seeded", "modularity": round(parts.modularity, 6),
            "communities": out, "total_communities": len(ordered),
            "limitations": ["Communities are a partition of recorded relationships; membership does not imply "
                            "an organized group."]}


def components(view: GraphView, max_listed: int = 50) -> dict:
    comps = view.g.connected_components(mode="weak")
    groups = sorted((sorted(view.ids[i] for i in c) for c in comps), key=lambda m: (-len(m), m[0]))
    nontrivial = [m for m in groups if len(m) > 1]
    return {"basis": view.basis(), "components": [{"size": len(m), "members": m[:200]} for m in nontrivial[:max_listed]],
            "total_components": len(groups), "isolated_nodes": sum(1 for m in groups if len(m) == 1)}


# ------------------------------------------------------------------ queries
def neighborhood(view: GraphView, node_id: str, depth: int = 1, max_nodes: int = 500) -> dict:
    if node_id not in view.nodes:
        raise NotFound("Node not found in this graph")
    if not (1 <= depth <= MAX_DEPTH) or not (1 <= max_nodes <= MAX_NODES):
        raise ValidationFailed(f"depth must be 1..{MAX_DEPTH} and max_nodes 1..{MAX_NODES}")
    seen, edges, frontier, truncated = {node_id: 0}, set(), deque([node_id]), False
    while frontier:
        current = frontier.popleft()
        if seen[current] >= depth:
            continue
        for nxt, eid in sorted(view.adj.get(current, ())):
            edges.add(eid)
            if nxt not in seen:
                if len(seen) >= max_nodes:
                    truncated = True
                    continue
                seen[nxt] = seen[current] + 1
                frontier.append(nxt)
    edges = {e for e in edges if view.edges[e]["source"] in seen and view.edges[e]["target"] in seen}
    return {"basis": view.basis(), "center": node_id, "depth": depth, "truncated": truncated,
            "nodes": [{**view.nodes[n], "hop": h} for n, h in sorted(seen.items(), key=lambda kv: (kv[1], kv[0]))],
            "edges": [view.edges[e] for e in sorted(edges)]}


def shortest_path(view: GraphView, source: str, target: str, max_depth: int = MAX_DEPTH) -> dict:
    for n in (source, target):
        if n not in view.nodes:
            raise NotFound("Node not found in this graph")
    if not 1 <= max_depth <= 6:
        raise ValidationFailed("max_depth must be 1..6")
    parent, frontier, found = {source: None}, deque([(source, 0)]), source == target
    while frontier and not found:
        current, d = frontier.popleft()
        if d >= max_depth:
            continue
        for nxt, eid in sorted(view.adj.get(current, ())):
            if nxt not in parent:
                parent[nxt] = (current, eid)
                if nxt == target:
                    found = True
                    break
                frontier.append((nxt, d + 1))
    if not found:
        return {"basis": view.basis(), "found": False, "max_depth": max_depth,
                "explanation": f"No path of at most {max_depth} relationships with statuses {list(view.statuses)}."}
    path_nodes, path_edges, cur = [target], [], target
    while parent[cur] is not None:
        cur, eid = parent[cur]
        path_nodes.append(cur)
        path_edges.append(eid)
    path_nodes.reverse()
    path_edges.reverse()
    return {"basis": view.basis(), "found": True, "length": len(path_edges),
            "nodes": [view.nodes[n] for n in path_nodes], "edges": [view.edges[e] for e in path_edges],
            "explanation": "A chain of recorded relationships connects the two entities. Indirect association is "
                           "not evidence of a relationship between them, and none of it implies guilt."}


# ------------------------------------------------------------------ temporal
def _bucket(day: str, size: str) -> str:
    d = datetime.fromisoformat(day)
    if size == "day":
        return day
    if size == "week":
        iso = d.isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}"
    if size == "month":
        return day[:7]
    raise ValidationFailed("bucket must be day, week or month")


def evolution(view: GraphView, bucket: str = "week") -> dict:
    series = defaultdict(lambda: {"occurrences": 0, "active_edges": set(), "new_edges": 0, "active_nodes": set()})
    for eid, e in view.edges.items():
        firsts = sorted(e.get("occurrences", {}))
        if not firsts:
            continue
        series[_bucket(firsts[0], bucket)]["new_edges"] += 1
        for day, n in e["occurrences"].items():
            b = series[_bucket(day, bucket)]
            b["occurrences"] += n
            b["active_edges"].add(eid)
            b["active_nodes"].update((e["source"], e["target"]))
    rows = [{"period": k, "occurrences": v["occurrences"], "active_edges": len(v["active_edges"]),
             "new_edges": v["new_edges"], "active_nodes": len(v["active_nodes"])} for k, v in sorted(series.items())]
    undated = sum(1 for e in view.edges.values() if not e.get("occurrences"))
    return {"basis": view.basis(), "bucket": bucket, "series": rows, "undated_edges": undated,
            "validity": "Each relationship's validity period is first_seen..last_seen of its evidence records.",
            "limitations": ["Counts reflect collected evidence volume over time, not activity outside the evidence."]}


def temporal_sequences(view: GraphView, window_hours: float = 24, limit: int = 200) -> dict:
    """Directed relationship pairs A->B then B->C within a window: temporal order only, never causation."""
    if not 0 < window_hours <= 24 * 30:
        raise ValidationFailed("window_hours must be within (0, 720]")
    outgoing = defaultdict(list)
    for e in view.edges.values():
        if e["directed"] and e.get("first_seen"):
            outgoing[e["source"]].append(e)
    found = []
    for e1 in sorted(view.edges.values(), key=lambda e: e["edge_id"]):
        if not e1["directed"] or not e1.get("first_seen"):
            continue
        t1 = datetime.fromisoformat(e1["first_seen"].replace("Z", "+00:00"))
        for e2 in sorted(outgoing.get(e1["target"], []), key=lambda e: e["edge_id"]):
            if e2["target"] == e1["source"]:
                continue
            t2 = datetime.fromisoformat(e2["first_seen"].replace("Z", "+00:00"))
            gap = (t2 - t1).total_seconds() / 3600
            if 0 <= gap <= window_hours:
                found.append({"first": e1["edge_id"], "then": e2["edge_id"],
                              "chain": [e1["source"], e1["target"], e2["target"]], "gap_hours": round(gap, 3),
                              "interpretation": "TEMPORAL_ORDER_ONLY"})
                if len(found) >= limit:
                    break
        if len(found) >= limit:
            break
    return {"basis": view.basis(), "window_hours": window_hours, "sequences": found, "truncated": len(found) >= limit,
            "limitations": ["A relationship that follows another in time is a temporal coincidence in the evidence; "
                            "it does not show that one caused the other."]}
