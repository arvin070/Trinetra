"""Module 06 knowledge graph benchmark (synthetic): analytics, queries and SQLite persistence by size.

Usage: python scripts/benchmark_trinetra_graph.py [--sizes 1000,10000,100000,1000000] [--memory-gb 6]
       [--timeout 1800] [--out docs/testing/M06_benchmark.json]

Each size runs in its own process with an address-space limit and a timeout; sizes that cannot be
completed are reported, not estimated.
"""
import argparse
import json
import os
import platform
import random
import resource
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def synthetic_graph(edges: int, seed: int = 11):
    """Power-law-ish case graph: ~edges/3 nodes, preferential attachment, dated observed relationships."""
    rng = random.Random(seed)
    n = max(10, edges // 3)
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    nodes = {f"ENT-{i:020d}": {"node_id": f"ENT-{i:020d}", "node_type": rng.choice(["PERSON", "PHONE", "FINANCIAL_ACCOUNT",
                                                                                   "DEVICE", "EMAIL"]),
                               "label": f"node {i}", "contested": [], "verification_status": "UNVERIFIED",
                               "shared_identifier": False} for i in range(n)}
    ids, targets, out = list(nodes), [], {}
    while len(out) < edges:
        a = ids[rng.randrange(n)]
        b = rng.choice(targets) if targets and rng.random() < 0.6 else ids[rng.randrange(n)]
        if a == b:
            continue
        when = (base + timedelta(hours=rng.randrange(0, 24 * 120))).isoformat()
        eid = f"EDG-{len(out):020d}"
        out[eid] = {"edge_id": eid, "edge_type": rng.choice(["CALLED", "TRANSFERRED_TO", "USES_IDENTIFIER"]),
                    "source": a, "target": b, "directed": True,
                    "status": "OBSERVED" if rng.random() < 0.9 else "CANDIDATE",
                    "evidence_refs": [{"case_id": "C", "evidence_id": "EVD", "record_id": f"R{len(out)}"}],
                    "evidence_count": 1 + rng.randrange(3), "first_seen": when, "last_seen": when,
                    "occurrences": {when[:10]: 1}, "contradicting_evidence": []}
        targets.append(b)
    return nodes, out


def _sampler(state):
    import psutil
    p = psutil.Process()
    while not state["stop"]:
        state["peak"] = max(state["peak"], p.memory_info().rss)
        time.sleep(0.05)


def one(edges: int) -> dict:
    from dfap.trinetra.evidence.schema import canonical_json
    from dfap.trinetra.graph import analysis as A

    state = {"stop": False, "peak": 0}
    threading.Thread(target=_sampler, args=(state,), daemon=True).start()
    timings = {}

    def timed(name, fn):
        t = time.perf_counter()
        result = fn()
        timings[name] = round(time.perf_counter() - t, 3)
        return result

    nodes, es = timed("generate", lambda: synthetic_graph(edges))
    view = timed("view_build", lambda: A.GraphView(nodes, es))
    timed("centrality", lambda: A.centrality(view, top=25))
    timed("communities", lambda: A.communities(view))
    timed("components", lambda: A.components(view))
    hub = max(view.adj, key=lambda k: len(view.adj[k]))
    timed("neighborhood_depth2", lambda: A.neighborhood(view, hub, depth=2, max_nodes=5000))
    some = sorted(nodes)[len(nodes) // 2]
    timed("shortest_path", lambda: A.shortest_path(view, hub, some, max_depth=6))
    timed("timeline_week", lambda: A.evolution(view, "week"))
    with tempfile.TemporaryDirectory() as tmp:
        db = sqlite3.connect(Path(tmp) / "g.sqlite")
        db.executescript("CREATE TABLE n(case_id, version, node_id, node, PRIMARY KEY(case_id, version, node_id));"
                         "CREATE TABLE e(case_id, version, edge_id, source, target, edge, PRIMARY KEY(case_id, version, "
                         "edge_id)); CREATE INDEX es ON e(case_id, version, source);")

        def persist():
            db.executemany("INSERT INTO n VALUES (?,?,?,?)", [("C", 1, k, canonical_json(v)) for k, v in nodes.items()])
            db.executemany("INSERT INTO e VALUES (?,?,?,?,?,?)", [("C", 1, k, v["source"], v["target"], canonical_json(v))
                                                                   for k, v in es.items()])
            db.commit()

        def load():
            return ({r[0]: json.loads(r[1]) for r in db.execute("SELECT node_id, node FROM n WHERE case_id='C' AND version=1")},
                    {r[0]: json.loads(r[1]) for r in db.execute("SELECT edge_id, edge FROM e WHERE case_id='C' AND version=1")})

        timed("sqlite_persist", persist)
        timed("sqlite_load", load)
        timed("sqlite_indexed_neighbors", lambda: db.execute("SELECT count(*) FROM e WHERE case_id='C' AND version=1 AND "
                                                             "source=?", (hub,)).fetchone())
        db.close()
    state["stop"] = True
    return {"edges": len(es), "nodes": len(nodes), "seconds": timings, "peak_rss_gib": round(state["peak"] / 2**30, 2),
            "betweenness": ("exact" if len(nodes) <= 20_000 else "cutoff=3 approximation" if len(nodes) <= 150_000
                            else "not computed (degree and PageRank only)")}


def end_to_end() -> dict:
    """Build a graph from a real resolver output on 10k synthetic records (no database)."""
    from dfap.trinetra.graph.build import build_graph
    from dfap.trinetra.resolution.benchmark import synthetic_records
    from dfap.trinetra.resolution.core import resolve

    records = synthetic_records(17, 1500, case_id="C")
    t = time.perf_counter()
    er = resolve("C", records, run_version=1)
    er_s = time.perf_counter() - t
    times = {r["record_id"]: r["occurred_at"] for r in records}
    t = time.perf_counter()
    graph = build_graph("C", er, None, times)
    return {"records": len(records), "entities": len(er["entities"]), "nodes": len(graph["nodes"]),
            "edges": len(graph["edges"]), "resolve_seconds": round(er_s, 2),
            "graph_build_seconds": round(time.perf_counter() - t, 2),
            "note": "no fusion run in this measurement: interaction edges come from fusion, so only entity-resolution "
                    "edges (attributions, candidates) are present"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--one", type=int)
    ap.add_argument("--sizes", default="1000,10000,100000,1000000")
    ap.add_argument("--memory-gb", type=float, default=6.0)
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--out", default=str(ROOT / "docs/testing/M06_benchmark.json"))
    args = ap.parse_args()
    if args.one:
        print(json.dumps(one(args.one)))
        return
    import psutil
    report = {"generated_at": datetime.now(timezone.utc).isoformat(),
              "environment": {"python": platform.python_version(), "platform": platform.platform(),
                              "cpus": os.cpu_count(), "memory_total_gib": round(psutil.virtual_memory().total / 2**30, 1)},
              "dataset": "synthetic graphs (preferential attachment); not case data", "scale": []}
    report["end_to_end_10k_records"] = end_to_end()
    print(json.dumps(report["end_to_end_10k_records"]), flush=True)
    for size in [int(x) for x in args.sizes.split(",")]:
        def limit():
            cap = int(args.memory_gb * 2**30)
            resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        try:
            p = subprocess.run([sys.executable, __file__, "--one", str(size)], capture_output=True, text=True,
                               timeout=args.timeout, preexec_fn=limit, env=dict(os.environ, PYTHONPATH=str(ROOT)))
            if p.returncode == 0:
                result = {"edges_target": size, "status": "COMPLETED", **json.loads(p.stdout.strip().splitlines()[-1])}
            else:
                why = "MemoryError (address-space limit)" if "MemoryError" in p.stderr else p.stderr.strip().splitlines()[-1]
                result = {"edges_target": size, "status": "NOT_COMPLETED", "reason": f"{why} [limit {args.memory_gb} GiB]"}
        except subprocess.TimeoutExpired:
            result = {"edges_target": size, "status": "NOT_COMPLETED", "reason": f"exceeded {args.timeout} s"}
        report["scale"].append(result)
        print(json.dumps(result), flush=True)
        Path(args.out).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
