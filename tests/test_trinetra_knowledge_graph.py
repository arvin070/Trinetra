"""Module 06 Link Analysis Agent and Knowledge Graph: construction, statuses, contradictions, versions,
analytics, temporal analysis, bounded queries, traceability, orchestration, API, security.

All data is synthetic.
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.api import create_app
from dfap.trinetra.errors import AuthenticationRequired, AuthorizationDenied, NotFound, ValidationFailed
from dfap.trinetra.fusion.service import FusionService
from dfap.trinetra.graph import analysis as A
from dfap.trinetra.graph.service import GraphService
from dfap.trinetra.orchestration import build_orchestration
from dfap.trinetra.resolution.benchmark import generate_extended
from dfap.trinetra.resolution.service import EntityResolutionService
from tests.trinetra_fixtures import CASE, OTHER_CASE, SECOND, TOKEN, Harness


def _world(tmp_path, people=40):
    h = Harness(tmp_path)
    for name, raw in generate_extended(7, people).items():
        h.ingest(name, raw)
    fusion = FusionService(h.engine)
    er = EntityResolutionService(h.engine, registry=fusion.registry, fusion=fusion)
    fusion.run(credential=TOKEN, case_id=CASE)
    er.resolve(credential=TOKEN, case_id=CASE)
    return h, fusion, er, GraphService(h.engine)


@pytest.fixture
def world(tmp_path):
    h, fusion, er, g = _world(tmp_path)
    yield h, fusion, er, g
    h.close()


def _node(i, kind="PERSON"):
    return {"node_id": f"N{i}", "node_type": kind, "label": f"n{i}", "contested": [], "verification_status": "UNVERIFIED",
            "shared_identifier": False}


def _edge(a, b, status="OBSERVED", kind="CALLED", first="2026-03-01T10:00:00+00:00", last=None, occ=None):
    return {"edge_id": f"E{a}-{b}-{kind}", "edge_type": kind, "source": f"N{a}", "target": f"N{b}", "directed": True,
            "status": status, "evidence_refs": [{"case_id": CASE, "evidence_id": "EVD-1", "record_id": f"R{a}{b}"}],
            "evidence_count": 1, "first_seen": first, "last_seen": last or first,
            "occurrences": occ or ({first[:10]: 1} if first else {}), "contradicting_evidence": []}


# --------------------------------------------------------------------------- construction
def test_graph_construction_is_evidence_backed_typed_and_deduplicated(world):
    h, _, er, g = world
    v = g.build(credential=TOKEN, case_id=CASE)
    assert v["version"] == 1 and not v["unchanged"] and v["nodes"] > 0 and v["edges"] > 0
    graph = g._load(CASE, 1)
    run = er._latest(TOKEN, CASE)
    assert set(graph["nodes"]) == {e["entity_id"] for e in run["entities"]}  # nodes are resolved entities
    stored = {r["record_id"]: r["provenance"]["row_sha256"] for r in h.engine.case_records(CASE, True)}
    for e in graph["edges"].values():
        assert e["evidence_refs"] and e["evidence_count"] >= len(e["evidence_refs"])
        assert all(stored[r["record_id"]] == r["row_sha256"] and r["case_id"] == CASE for r in e["evidence_refs"])
        assert e["status"] in {"OBSERVED", "VERIFIED", "INFERRED", "CANDIDATE", "DISPUTED", "REJECTED"}
        assert e["source"] in graph["nodes"] and e["target"] in graph["nodes"] and e["source"] != e["target"]
    keys = [(e["edge_type"], e["source"], e["target"]) for e in graph["edges"].values()]
    assert len(keys) == len(set(keys))  # one edge per (type, source, target)
    types = v["stats"]["edge_types"]
    assert {"USES_IDENTIFIER", "CALLED", "TRANSFERRED_TO", "POSSIBLE_SAME_ENTITY"} <= set(types)
    assert all(e["status"] == "CANDIDATE" for e in graph["edges"].values() if e["edge_type"] == "POSSIBLE_SAME_ENTITY")
    assert all(e["status"] == "OBSERVED" for e in graph["edges"].values() if e["edge_type"] == "USES_IDENTIFIER")


def test_deterministic_and_idempotent(world):
    _, _, _, g = world
    first = g.build(credential=TOKEN, case_id=CASE)
    again = g.build(credential=TOKEN, case_id=CASE)
    assert again["unchanged"] and again["version"] == 1 and again["content_sha256"] == first["content_sha256"]


def test_contradictory_relationships_are_preserved(world):
    _, _, er, g = world
    g.build(credential=TOKEN, case_id=CASE)
    graph = g._load(CASE, 1)
    contested = [n for n in graph["nodes"].values() if n["contested"]]
    assert contested
    flagged = [e for e in graph["edges"].values() if e["contradicting_evidence"]]
    assert flagged and all(any(c["node_id"] in (e["source"], e["target"]) for c in e["contradicting_evidence"])
                           for e in flagged)
    # an investigator dispute on an entity is carried onto its factual relationships
    run = er._latest(TOKEN, CASE)
    person = next(e for e in run["entities"] if e["entity_type"] == "PERSON" and e["identifiers"])
    er.review(credential=TOKEN, case_id=CASE, action="DISPUTE", entity_ids=[person["entity_id"]],
              reason="Statement contradicts the attribution")
    er.resolve(credential=TOKEN, case_id=CASE)
    v2 = g.build(credential=TOKEN, case_id=CASE)
    edges = g._load(CASE, v2["version"])["edges"].values()
    touching = [e for e in edges if person["entity_id"] in (e["source"], e["target"]) and e["status"] == "OBSERVED"]
    assert touching and all(any(c.get("kind") == "ENTITY_DISPUTED" for c in e["contradicting_evidence"])
                            for e in touching)
    assert g._load(CASE, v2["version"])["nodes"][person["entity_id"]]["disputed"]


def test_incremental_versions_history_and_diff(world):
    h, fusion, er, g = world
    g.build(credential=TOKEN, case_id=CASE)
    h.ingest("more.csv", b"timestamp,caller_num,receiver_num,duration_sec,caller_name\n"
                         b"2026-04-02T10:00:00Z,+15559990001,+15559990002,30,Tomas Hale\n")
    fusion.run(credential=TOKEN, case_id=CASE)
    er.resolve(credential=TOKEN, case_id=CASE)
    v2 = g.build(credential=TOKEN, case_id=CASE)
    assert v2["version"] == 2 and v2["delta_counts"]["added_edges"] >= 1 and v2["delta_counts"]["added_nodes"] >= 1
    diff = g.diff(credential=TOKEN, case_id=CASE, from_version=1, to_version=2)
    added = diff["added_edges"][0]
    assert g.edge(credential=TOKEN, case_id=CASE, edge_id=added)["history"][0] == {"version": 2, "change": "ADDED",
                                                                                   "status": "OBSERVED"}
    with pytest.raises(NotFound):  # the new relationship did not exist in version 1
        g.edge(credential=TOKEN, case_id=CASE, edge_id=added, version=1)
    assert g.summary(credential=TOKEN, case_id=CASE, version=1)["version"] == 1  # history stays queryable
    assert [x["version"] for x in g.versions(credential=TOKEN, case_id=CASE)] == [1, 2]
    for sql in ("UPDATE trinetra_graph_versions SET nodes=0", "DELETE FROM trinetra_graph_edge_history",
                "UPDATE trinetra_graph_edges SET status='X'"):
        with pytest.raises(sqlite3.DatabaseError):
            h.repo.connection.execute(sql)


def test_stale_entity_input_is_refused(world):
    h, _, _, g = world
    user = h.auth.authenticate(TOKEN)
    with pytest.raises(ValidationFailed, match="no longer the latest"):
        g.build_for(user, CASE, expected_er_version=99)


def test_graph_requires_entity_resolution(tmp_path):
    h = Harness(tmp_path)
    with pytest.raises(NotFound, match="resolve entities first"):
        GraphService(h.engine).build(credential=TOKEN, case_id=CASE)
    h.close()


# --------------------------------------------------------------------------- analytics
def test_centrality_components_and_communities_on_known_graphs():
    nodes = {f"N{i}": _node(i) for i in range(10)}
    star = {e["edge_id"]: e for e in [_edge(0, i) for i in range(1, 5)]}           # star around N0
    clique_a = [_edge(a, b) for a in (5, 6, 7) for b in (5, 6, 7) if a < b]
    clique_b = [_edge(a, b) for a in (8, 9) for b in (8, 9) if a < b]
    edges = {**star, **{e["edge_id"]: e for e in clique_a + clique_b}}
    view = A.GraphView(nodes, edges)
    cent = A.centrality(view, top=10)
    assert cent["nodes"][0]["node_id"] == "N0" and cent["nodes"][0]["degree"] == 4
    assert cent["nodes"][0]["betweenness"] > 0 and all(r["betweenness"] == 0 for r in cent["nodes"] if r["node_id"] != "N0")
    assert sum(r["pagerank"] for r in cent["nodes"]) == pytest.approx(1.0, abs=1e-5)  # 6-decimal rounding
    comps = A.components(view)
    assert sorted(c["size"] for c in comps["components"]) == [2, 3, 5] and comps["isolated_nodes"] == 0
    c1, c2 = A.communities(view), A.communities(view)
    assert c1["communities"] == c2["communities"] and c1["total_communities"] == 3  # deterministic
    assert "not evidence of involvement" in cent["basis"]["interpretation"]


def test_analytics_exclude_hypotheses_by_default():
    nodes = {f"N{i}": _node(i) for i in range(3)}
    edges = {e["edge_id"]: e for e in [_edge(0, 1), _edge(1, 2, status="CANDIDATE", kind="POSSIBLE_SAME_ENTITY")]}
    assert A.GraphView(nodes, edges).g.ecount() == 1
    assert A.GraphView(nodes, edges, statuses=("OBSERVED", "CANDIDATE")).g.ecount() == 2
    assert not A.shortest_path(A.GraphView(nodes, edges), "N0", "N2")["found"]
    with_candidates = A.shortest_path(A.GraphView(nodes, edges, ("OBSERVED", "CANDIDATE")), "N0", "N2")
    assert with_candidates["found"] and with_candidates["length"] == 2
    with pytest.raises(ValidationFailed):
        A.GraphView(nodes, edges, statuses=("GUILTY",))


def test_bounded_traversal_and_limits():
    nodes = {f"N{i}": _node(i) for i in range(30)}
    edges = {e["edge_id"]: e for e in [_edge(i, i + 1) for i in range(29)]}  # a chain
    view = A.GraphView(nodes, edges)
    hood = A.neighborhood(view, "N0", depth=2)
    assert {n["node_id"] for n in hood["nodes"]} == {"N0", "N1", "N2"} and not hood["truncated"]
    assert A.neighborhood(view, "N10", depth=4, max_nodes=3)["truncated"]
    with pytest.raises(ValidationFailed):
        A.neighborhood(view, "N0", depth=9)
    assert not A.shortest_path(view, "N0", "N20", max_depth=4)["found"]  # bounded, not unbounded search
    assert A.shortest_path(view, "N0", "N3")["length"] == 3
    with pytest.raises(NotFound):
        A.neighborhood(view, "NX")


# --------------------------------------------------------------------------- temporal
def test_time_filtered_graph_evolution_and_sequences():
    nodes = {f"N{i}": _node(i) for i in range(4)}
    edges = {e["edge_id"]: e for e in [
        _edge(0, 1, first="2026-03-01T10:00:00+00:00", occ={"2026-03-01": 2}),
        _edge(1, 2, first="2026-03-01T15:00:00+00:00", occ={"2026-03-01": 1}),
        _edge(2, 3, first="2026-04-20T10:00:00+00:00", occ={"2026-04-20": 1}),
        _edge(3, 0, first=None, occ={})]}  # undated
    march = A.GraphView(nodes, edges, start="2026-03-01T00:00:00+00:00", end="2026-03-31T23:59:59+00:00")
    assert march.g.ecount() == 2  # undated and April relationships are outside the window
    evo = A.evolution(A.GraphView(nodes, edges), bucket="month")
    assert [r["period"] for r in evo["series"]] == ["2026-03", "2026-04"] and evo["undated_edges"] == 1
    assert evo["series"][0]["occurrences"] == 3
    seq = A.temporal_sequences(A.GraphView(nodes, edges), window_hours=12)
    assert seq["sequences"] and all(s["interpretation"] == "TEMPORAL_ORDER_ONLY" for s in seq["sequences"])
    assert "does not show that one caused the other" in seq["limitations"][0]
    with pytest.raises(ValidationFailed):
        A.evolution(A.GraphView(nodes, edges), bucket="year")


# --------------------------------------------------------------------------- traceability and queries
def test_node_and_edge_evidence_details(world):
    _, _, _, g = world
    g.build(credential=TOKEN, case_id=CASE)
    edges = g.search_edges(credential=TOKEN, case_id=CASE, edge_type="POSSIBLE_SAME_ENTITY")["items"]
    candidate = g.edge(credential=TOKEN, case_id=CASE, edge_id=edges[0]["edge_id"])
    assert candidate["is_fact"] is False and "must not be treated as facts" in candidate["note"]
    observed = g.search_edges(credential=TOKEN, case_id=CASE, status="OBSERVED", limit=1)["items"][0]
    assert g.edge(credential=TOKEN, case_id=CASE, edge_id=observed["edge_id"])["is_fact"] is True
    person = g.search_nodes(credential=TOKEN, case_id=CASE, node_type="PERSON", limit=1)["items"][0]
    detail = g.node(credential=TOKEN, case_id=CASE, node_id=person["node_id"])
    assert detail["edges"] and detail["evidence_refs"]
    found = g.search_nodes(credential=TOKEN, case_id=CASE, q=person["label"][:4])
    assert any(n["node_id"] == person["node_id"] for n in found["items"])
    with pytest.raises(ValidationFailed):
        g.search_nodes(credential=TOKEN, case_id=CASE, limit=10_000)


def test_case_isolation_and_query_audit(world):
    h, _, _, g = world
    g.build(credential=TOKEN, case_id=CASE)
    with pytest.raises(AuthorizationDenied):
        g.summary(credential=TOKEN, case_id=OTHER_CASE)
    with pytest.raises(AuthenticationRequired):
        g.summary(credential="forged", case_id=CASE)
    with pytest.raises(NotFound):  # no graph exists for the other case; nothing leaks across
        g.summary(credential=SECOND, case_id=OTHER_CASE)
    node = g.search_nodes(credential=TOKEN, case_id=CASE, limit=1)["items"][0]
    g.neighborhood(credential=TOKEN, case_id=CASE, node_id=node["node_id"])
    audit = g.query_audit(credential=TOKEN, case_id=CASE)
    kinds = {a["kind"] for a in audit}
    assert {"SEARCH_NODES", "NEIGHBORHOOD"} <= kinds and all(a["actor"] == "inv-001" for a in audit)
    with pytest.raises(sqlite3.DatabaseError):
        h.repo.connection.execute("DELETE FROM trinetra_graph_query_audit")


# --------------------------------------------------------------------------- orchestration and API
def test_orchestration_integration(tmp_path):
    from tests.test_trinetra_orchestration import SETTLED, wait
    h = Harness(tmp_path)
    for name, raw in generate_extended(7, 40).items():
        h.ingest(name, raw)
    fusion = FusionService(h.engine)
    er = EntityResolutionService(h.engine, registry=fusion.registry)
    orc = build_orchestration(ingestion=h.engine, fusion=fusion, resolution=er, settings=h.settings)
    try:
        assert orc.catalog.describe("A04-LINK-ANALYSIS")["status"]["state"] == "AVAILABLE"
        wf = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
            "case_id": CASE, "workflow": "STANDARD_INVESTIGATION", "objective": "M06 integration"})["workflow_id"], states=SETTLED)
        tasks = {t["step_id"]: t for t in orc.engine.list_tasks(credential=TOKEN, workflow_id=wf["workflow_id"])}
        assert tasks["link_analysis"]["state"] == "COMPLETED"
        assert tasks["link_analysis"]["started_at"] >= tasks["entity_resolution"]["finished_at"]
        assert tasks["behaviour_analysis"]["state"] == "COMPLETED"  # implemented in Module 07
        assert tasks["anomaly_detection"]["state"] == "COMPLETED"  # implemented in Module 08
        assert tasks["timeline_reconstruction"]["state"] == "COMPLETED"  # implemented in Module 09
        assert tasks["findings_verification"]["state"] == "COMPLETED" and wf["status"] == "WAITING_FOR_APPROVAL"  # M12
        out = orc.engine.get_results(credential=TOKEN, workflow_id=wf["workflow_id"])["results"]["link_analysis"]
        assert out["artifacts"]["graph_version"] == 1 and out["artifacts"]["er_run_version"] == 1
        central = [f for f in out["findings"] if f["kind"] == "STRUCTURAL_CENTRALITY"]
        assert central and all(f["status"] == "INFERRED" and f["evidence_refs"] for f in central)
        assert any("not evidence of involvement" in x for x in out["limitations"])
        events = [e["event_type"] for e in orc.engine.list_events(credential=TOKEN, workflow_id=wf["workflow_id"],
                                                                   limit=500)]
        assert "GRAPH_UPDATED" in events
        assert orc.context.snapshot(CASE)["context"]["graph_refs"]["graph_version"] == 1
        again = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
            "case_id": CASE, "workflow": "STANDARD_INVESTIGATION", "objective": "rerun"})["workflow_id"], states=SETTLED)
        rerun = orc.engine.get_results(credential=TOKEN, workflow_id=again["workflow_id"])["results"]["link_analysis"]
        assert rerun["summary"]["unchanged"] is True  # incremental: nothing new, no new version
    finally:
        orc.close()
        h.close()


def test_api_routes(world):
    h, _, _, g = world
    client = TestClient(create_app(engine=h.engine, graph=g))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    base = f"/api/trinetra/v1/cases/{CASE}/graph"
    assert client.get(base, headers=auth).status_code == 404  # nothing built yet
    assert client.post(f"{base}/build").status_code == 401
    assert client.post(f"{base}/build", headers=auth).status_code == 201
    summary = client.get(base, headers=auth).json()
    assert summary["version"] == 1 and "interpretation" in summary
    node = client.get(f"{base}/nodes?node_type=PERSON&limit=1", headers=auth).json()["items"][0]["node_id"]
    assert client.get(f"{base}/nodes/{node}", headers=auth).json()["node"]["node_id"] == node
    assert client.get(f"{base}/edges?status=CANDIDATE", headers=auth).json()["total"] > 0
    assert client.get(f"{base}/neighborhood?node_id={node}&depth=2", headers=auth).json()["center"] == node
    assert client.get(f"{base}/neighborhood?node_id={node}&depth=9", headers=auth).status_code == 422
    other = client.get(f"{base}/nodes?node_type=PHONE&limit=1", headers=auth).json()["items"][0]["node_id"]
    assert "found" in client.get(f"{base}/path?source={node}&target={other}", headers=auth).json()
    for metric in ("centrality", "communities", "components"):
        assert client.get(f"{base}/analytics?metric={metric}", headers=auth).status_code == 200
    assert client.get(f"{base}/analytics?metric=guilt", headers=auth).status_code == 422
    assert client.get(f"{base}/analytics?statuses=OBSERVED,INFERRED", headers=auth).json()["basis"]["statuses"] == \
        ["OBSERVED", "INFERRED"]
    assert client.get(f"{base}/timeline?bucket=day", headers=auth).json()["series"]
    assert "sequences" in client.get(f"{base}/sequences?window_hours=6", headers=auth).json()
    viz = client.get(f"{base}/visualization?max_nodes=40", headers=auth).json()
    assert viz["format"] == "cytoscape" and len(viz["nodes"]) <= 40
    assert all({"id", "source", "target", "relationship_status"} <= set(e["data"]) for e in viz["edges"])
    assert client.get(f"{base}/versions", headers=auth).json()[0]["version"] == 1
    assert client.get(f"{base}/query-audit", headers=auth).json()
    assert client.get(f"/api/trinetra/v1/cases/{OTHER_CASE}/graph", headers=auth).status_code == 403
    assert "/api/trinetra/v1/cases/{case_id}/graph/neighborhood" in client.get("/openapi.json").json()["paths"]
