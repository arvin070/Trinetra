"""Knowledge graph data model and deterministic construction (program Module 06).

Inputs are *validated* upstream outputs of one case:
* the Entity Resolution run (M05): entities, assignments, observed attributions, candidate matches,
  disputes, conflicts;
* the Digital Footprint Fusion run (M03): source-stated interactions and co-attributions,
  probabilistic identifier correlations, contested identifiers, investigator reviews;
* record timestamps from the evidence store (M02) for validity periods and timelines.

Nodes are resolved entities (``ENT-…``). Edges are typed, evidence-backed relationships with a
status that is never blurred:

| status     | meaning                                                                 |
|------------|-------------------------------------------------------------------------|
| OBSERVED   | stated by source records (a call, a transfer, an identifier attribution) |
| VERIFIED   | confirmed by an investigator (fusion review)                             |
| INFERRED   | proposed by an algorithm above its acceptance threshold; not a fact      |
| CANDIDATE  | plausible, awaiting review                                               |
| DISPUTED   | contradicted by evidence or by an investigator                           |
| REJECTED   | evaluated and rejected; kept for traceability, never analysed            |

The function is pure: the same inputs always yield byte-identical nodes and edges.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from decimal import Decimal

from dfap.trinetra.evidence.schema import NAMESPACE_TRINETRA, canonical_json, sha256_text

GRAPH_VERSION = "trinetra.graph.v1"
STATUSES = ("OBSERVED", "VERIFIED", "INFERRED", "CANDIDATE", "DISPUTED", "REJECTED")
FACT_STATUSES = ("OBSERVED", "VERIFIED")
INTERACTIONS = {"CALLED", "CONNECTED_TO", "TRANSFERRED_TO", "INTERACTED_WITH", "EMAILED", "ACCESSED",
                "ASSOCIATED_WITH"}
EDGE_TYPES = {
    "USES_IDENTIFIER": "A party is recorded as using an identifier (source attribution, not ownership).",
    "CO_ATTRIBUTED": "Two identifiers attributed to the acting party of the same record.",
    "POSSIBLE_SAME_IDENTIFIER": "Two identifier values that may denote one identifier (fusion inference).",
    "POSSIBLE_SAME_ENTITY": "Two entities that may be one (entity-resolution candidate awaiting review).",
    **{t: f"Source records observe {t.lower().replace('_', ' ')} between the identifiers." for t in INTERACTIONS},
}
MAX_REFS = 200
_FUSION_STATUS = {"CONFIRMED": "OBSERVED", "CONFIRMED_BY_REVIEW": "VERIFIED", "INFERRED": "INFERRED",
                  "CANDIDATE": "CANDIDATE", "REJECTED": "REJECTED", "REJECTED_BY_REVIEW": "REJECTED",
                  "CONTRADICTED": "DISPUTED"}


def edge_id(case_id, kind, source, target, directed):
    a, b = (source, target) if directed else tuple(sorted((source, target)))
    return f"EDG-{uuid.uuid5(NAMESPACE_TRINETRA, '|'.join((case_id, 'edge', kind, a, b, str(directed)))).hex[:20].upper()}"


def _min(a, b):
    return b if a is None else (a if b is None else min(a, b))


def _max(a, b):
    return b if a is None else (a if b is None else max(a, b))


def _ref(r):
    return {k: r[k] for k in ("case_id", "evidence_id", "record_id", "row_sha256") if r.get(k) is not None}


def build_graph(case_id: str, er: dict, fusion: dict | None, record_times: dict[str, str | None]) -> dict:
    """Return {"nodes": {...}, "edges": {...}, "contested": {...}, "input": {...}} for one case."""
    assignment = er["assignments"]
    nodes, edges = {}, {}
    for e in er["entities"]:
        if e.get("case_id", case_id) != case_id:
            raise ValueError("entity outside the case")
        label = e.get("canonical_name") or e.get("canonical_value") or e["entity_id"]
        nodes[e["entity_id"]] = {
            "node_id": e["entity_id"], "node_type": e["entity_type"], "label": label,
            "resolution_status": e.get("resolution_status") or e.get("status"),
            "verification_status": e.get("verification_status", "UNVERIFIED"),
            "evidence_ids": e.get("evidence_ids", []), "first_seen": e.get("first_seen"),
            "last_seen": e.get("last_seen"), "mentions": len(e.get("mention_ids") or e.get("units") or []),
            "shared_identifier": e.get("status") == "SHARED_IDENTIFIER", "contested": [], "disputed": bool(
                e.get("disputes")), "entity_version": e.get("entity_version")}

    def add_edge(kind, source, target, status, refs, *, directed, provenance, extra=None):
        if source not in nodes or target not in nodes or source == target:
            return None
        eid = edge_id(case_id, kind, source, target, directed)
        item = edges.get(eid)
        if item is None:
            a, b = (source, target) if directed else tuple(sorted((source, target)))
            item = edges[eid] = {"edge_id": eid, "edge_type": kind, "source": a, "target": b, "directed": directed,
                                 "status": status, "evidence_refs": [], "evidence_count": 0, "first_seen": None,
                                 "last_seen": None, "occurrences": defaultdict(int), "provenance": [],
                                 "amounts": defaultdict(Decimal), "contradicting_evidence": []}
        elif STATUSES.index(status) < STATUSES.index(item["status"]):
            item["status"] = status  # a stronger basis wins (e.g. VERIFIED over INFERRED); weaker ones stay in provenance
        seen = {r["record_id"] for r in item["evidence_refs"]}
        for r in refs:
            item["evidence_count"] += 1
            when = record_times.get(r.get("record_id"))
            if when:
                item["first_seen"], item["last_seen"] = _min(item["first_seen"], when), _max(item["last_seen"], when)
                item["occurrences"][when[:10]] += 1
            if r.get("record_id") not in seen and len(item["evidence_refs"]) < MAX_REFS:
                item["evidence_refs"].append(_ref(r))
                seen.add(r.get("record_id"))
        item["provenance"].append(provenance)
        if extra:
            for k, v in extra.items():
                if k == "amounts":
                    for cur, amt in v.items():
                        item["amounts"][cur] += Decimal(amt)
                else:
                    item[k] = v
        return item

    # 1. person/organization -> identifier attributions (observed in source records)
    by_id = {e["entity_id"]: e for e in er["entities"]}
    ident_refs = {}  # identifier entity -> record id -> actor refs (indexed once, not scanned per person)
    for e in er["entities"]:
        for r in e.get("source_refs", []):
            if r.get("role") == "ACTOR":
                ident_refs.setdefault(e["entity_id"], {}).setdefault(r["record_id"], []).append(r)
    for e in er["entities"]:
        if e["entity_type"] not in {"PERSON", "ORGANIZATION"}:
            continue
        records = {m["record_id"] for m in e.get("mentions", [])}
        for ident in e.get("identifiers", []):
            target = ident.get("entity_id")
            index = ident_refs.get(target, {})
            refs = [r for rid in sorted(records & index.keys()) for r in index[rid]]
            add_edge("USES_IDENTIFIER", e["entity_id"], target, "OBSERVED", refs, directed=True,
                     provenance={"source": f"er_run:{er.get('run_version')}", "basis": "SOURCE_ATTRIBUTION"},
                     extra={"identifier": ident["unit"], "shared_identifier": bool(ident.get("shared_with"))})

    # 2. fusion correlations between identifiers, attributed to the identifier entities
    contested = {}
    for c in (fusion or {}).get("correlations", []):
        status = _FUSION_STATUS.get(c["status"])
        src, dst = assignment.get(f"ID:{c['source']}"), assignment.get(f"ID:{c['target']}")
        prov = {"source": f"fusion_run:{fusion.get('run_version')}", "correlation_id": c["correlation_id"],
                "fusion_status": c["status"]}
        if c["type"] == "IDENTIFIER_ATTRIBUTION_CONFLICT":
            if src in nodes:
                contested[src] = {"correlation_id": c["correlation_id"], "status": c["status"],
                                  "name_groups": [g["representative"] for g in c.get("name_groups", [])][:10]}
                nodes[src]["contested"].append(c["correlation_id"])
            continue
        if c["type"] in INTERACTIONS:
            add_edge(c["type"], src, dst, status, c["source_refs"], directed=True, provenance=prov,
                     extra={"amounts": c.get("amounts") or {}})
        elif c["type"] == "CO_ATTRIBUTED":
            add_edge("CO_ATTRIBUTED", src, dst, status, c["source_refs"], directed=False, provenance=prov)
        elif c["type"] == "POSSIBLE_SAME_IDENTIFIER":
            add_edge("POSSIBLE_SAME_IDENTIFIER", src, dst, status, c["source_refs"], directed=False, provenance=prov,
                     extra={"belief": (c.get("confidence") or {}).get("belief")})

    # 3. entity-resolution candidates (never facts)
    for item in er.get("review_queue", []):
        if item["kind"] == "POSSIBLE_MATCH" and len(item.get("entity_ids", [])) == 2:
            a, b = item["entity_ids"]
            refs = [m for e in (a, b) for m in (by_id.get(e, {}).get("mentions") or
                                                by_id.get(e, {}).get("source_refs") or [])][:20]
            add_edge("POSSIBLE_SAME_ENTITY", a, b, "CANDIDATE", refs, directed=False,
                     provenance={"source": f"er_run:{er.get('run_version')}", "review_id": item["review_id"]},
                     extra={"model_posterior": item.get("model_posterior")})

    # 4. contradictions: edges touching a contested identifier keep their status but carry the conflict
    for edge in edges.values():
        for end in (edge["source"], edge["target"]):
            if end in contested:
                edge["contradicting_evidence"].append({"node_id": end, **contested[end]})
    disputed = {e["entity_id"] for e in er["entities"] if e.get("disputes")}
    if disputed:
        for edge in edges.values():
            for end in (edge["source"], edge["target"]):
                if end in disputed and edge["status"] in FACT_STATUSES:
                    edge["contradicting_evidence"].append({"node_id": end, "kind": "ENTITY_DISPUTED"})

    for edge in edges.values():
        edge["occurrences"] = dict(sorted(edge["occurrences"].items()))
        edge["amounts"] = {k: format(v.normalize(), "f") for k, v in sorted(edge["amounts"].items())}
        edge["evidence_refs"].sort(key=lambda r: r["record_id"])
        edge["provenance"].sort(key=canonical_json)
    for n in nodes.values():
        n["contested"] = sorted(set(n["contested"]))
    body = canonical_json({"nodes": nodes, "edges": edges})
    return {"graph_version": GRAPH_VERSION, "case_id": case_id, "nodes": nodes, "edges": edges,
            "contested": contested, "content_sha256": sha256_text(body),
            "input": {"er_run_version": er.get("run_version"), "er_output_digest": er.get("output_sha256"),
                      "fusion_run_version": (fusion or {}).get("run_version"),
                      "fusion_output_digest": (fusion or {}).get("output_sha256")}}


def _mentions(er, entity_id):
    for e in er["entities"]:
        if e["entity_id"] == entity_id:
            return e.get("mentions") or e.get("source_refs") or []
    return []


def graph_delta(previous: dict | None, current: dict) -> dict:
    old_n, new_n = (previous or {}).get("nodes", {}), current["nodes"]
    old_e, new_e = (previous or {}).get("edges", {}), current["edges"]

    def sig(e):
        return (e["status"], e["evidence_count"], e["first_seen"], e["last_seen"])

    return {"added_nodes": sorted(set(new_n) - set(old_n)), "removed_nodes": sorted(set(old_n) - set(new_n)),
            "added_edges": sorted(set(new_e) - set(old_e)), "removed_edges": sorted(set(old_e) - set(new_e)),
            "changed_edges": sorted(k for k in set(new_e) & set(old_e) if sig(new_e[k]) != sig(old_e[k])),
            "status_changes": [{"edge_id": k, "from": old_e[k]["status"], "to": new_e[k]["status"]}
                               for k in sorted(set(new_e) & set(old_e)) if old_e[k]["status"] != new_e[k]["status"]]}
