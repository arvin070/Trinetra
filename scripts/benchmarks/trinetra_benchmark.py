"""TRINETRA platform benchmark (program Module 16, M16.14). Synthetic data only; every number is measured.

Builds a deployment-like stack with ``build_services(local_identity=True, command_centre=True)`` in a temporary
directory (encrypted evidence, local accounts), then measures:

* evidence admission + ingestion throughput per dataset size (records/s), parse memory (tracemalloc peak);
* the STANDARD_INVESTIGATION workflow: end-to-end time and per-agent task latency;
* graph queries (search, neighbourhood depth 1/2, shortest path, visualization, centrality) - p50/p95;
* API latency through the real ASGI app (``TestClient``) for representative pages - p50/p95;
* audit-journal append latency as the journal grows;
* process CPU time and peak RSS.

    venv/bin/python scripts/benchmarks/trinetra_benchmark.py --sizes small,medium --out docs/testing/benchmarks/x.json
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import secrets
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

SIZES = {"small": dict(people=6, days=21), "medium": dict(people=12, days=42), "large": dict(people=24, days=84)}
PASSWORD = "Benchmark-Synthetic-2026!"


def pct(values, p):
    if not values:
        return None
    v = sorted(values)
    k = max(0, min(len(v) - 1, int(round(p / 100 * (len(v) - 1)))))
    return round(v[k] * 1000, 2)   # ms


def timed(fn, reps):
    out = []
    for _ in range(reps):
        t = time.perf_counter()
        fn()
        out.append(time.perf_counter() - t)
    return {"p50_ms": pct(out, 50), "p95_ms": pct(out, 95), "max_ms": pct(out, 100), "reps": reps}


def hardware():
    info = {"python": platform.python_version(), "platform": platform.platform(), "cpus": os.cpu_count()}
    try:
        for line in open("/proc/cpuinfo"):
            if line.startswith("model name"):
                info["cpu"] = line.split(":", 1)[1].strip()
                break
        for line in open("/proc/meminfo"):
            if line.startswith("MemTotal"):
                info["memory_gb"] = round(int(line.split()[1]) / 1024 / 1024, 1)
                break
    except OSError:
        pass
    import sqlite3
    info["sqlite"] = sqlite3.sqlite_version
    return info


class Stack:
    def __init__(self, root: Path, **overrides):
        from dfap.ldrm_subsystem.integration.case_adapter import MockCaseAdapter
        from dfap.trinetra.bootstrap import build_services
        from dfap.trinetra.config import TrinetraSettings
        from dfap.trinetra.security.crypto import generate_key
        opts = dict(data_dir=root, database_path=root / "trinetra.sqlite3", evidence_keys=f"k1:{generate_key()}",
                    mfa_required_roles=(), task_timeout_seconds=600.0, workflow_timeout_seconds=7200.0)
        opts.update(overrides)
        self.settings = TrinetraSettings(**opts)
        self.services = build_services(auth=None, cases=MockCaseAdapter(), grant_lookup=lambda g: None,
                                       settings=self.settings, audit_key=secrets.token_bytes(32),
                                       command_centre=True, local_identity=True)
        store = self.services.security.identity
        self.users = {}
        for name, role in (("inv", "INVESTIGATOR"), ("legal", "LEGAL_OFFICER"), ("sup", "SUPERVISOR")):
            self.users[name] = store.create_user("benchmark", username=f"bench.{name}", display_name=name, role=role,
                                                 password=PASSWORD, must_change_password=False)["user_id"]
        self.tok = {n: store.login(f"bench.{n}", PASSWORD, client="bench")["token"] for n in self.users}

    def case(self, number):
        reg = self.services.command.cases
        sup = self.services.engine.guard.authenticate(self.tok["sup"])
        cid = reg.create(sup, case_number=number, title=f"Benchmark {number}", lead_user=self.users["inv"])["case_id"]
        reg.assign(sup, cid, user_id=self.users["legal"], case_role="LEGAL_REVIEWER")
        return cid

    def admit(self, case_id, files) -> dict:
        adm, eng = self.services.command.admission, self.services.engine
        jobs, t0 = [], time.perf_counter()
        for name, (raw, opts) in files.items():
            opts = dict(opts)
            r = adm.request(credential=self.tok["inv"], case_id=case_id, source_name=name, raw=raw,
                            evidence_basis="SYNTHETIC", authority_reference="BENCHMARK",
                            declared_domain=opts.pop("declared_domain", None), options=opts)
            adm.decide(credential=self.tok["legal"], case_id=case_id, request_id=r["request_id"], decision="APPROVE",
                       note="Synthetic benchmark file.")
            jobs.append(adm.ingest(credential=self.tok["inv"], case_id=case_id, request_id=r["request_id"])["job"]["job_id"])
        while True:
            states = [eng.get_job(credential=self.tok["inv"], case_id=case_id, job_id=j)["status"] for j in jobs]
            if all(s not in {"QUEUED", "RUNNING"} for s in states):
                break
            time.sleep(0.02)
        elapsed = time.perf_counter() - t0
        with self.services.repository.lock:
            n = self.services.repository.connection.execute("SELECT COUNT(*) FROM trinetra_records WHERE case_id=?",
                                                            (case_id,)).fetchone()[0]
        return {"files": len(files), "bytes": sum(len(r) for r, _ in files.values()), "records": n,
                "seconds": round(elapsed, 3), "records_per_second": round(n / elapsed, 1) if elapsed else None,
                "job_states": sorted(set(states))}

    def workflow(self, case_id) -> dict:
        eng = self.services.orchestration.engine
        t0 = time.perf_counter()
        wf = eng.create_workflow(credential=self.tok["inv"], request={
            "case_id": case_id, "workflow": "STANDARD_INVESTIGATION", "objective": "benchmark"})
        while True:
            w = eng.get_workflow(credential=self.tok["inv"], workflow_id=wf["workflow_id"])
            if w["status"] in {"COMPLETED", "FAILED", "BLOCKED", "CANCELLED", "WAITING_FOR_APPROVAL"}:
                break
            time.sleep(0.02)
        total = time.perf_counter() - t0
        with self.services.repository.lock:
            rows = self.services.repository.connection.execute(
                "SELECT capability, state, started_at, finished_at FROM trinetra_tasks WHERE workflow_id=? ORDER BY "
                "started_at", (wf["workflow_id"],)).fetchall()
        tasks = {}
        for r in rows:
            if r["started_at"] and r["finished_at"]:
                d = (datetime.fromisoformat(r["finished_at"]) - datetime.fromisoformat(r["started_at"])).total_seconds()
                tasks[r["capability"]] = {"state": r["state"], "seconds": round(d, 3)}
            else:
                tasks[r["capability"]] = {"state": r["state"], "seconds": None}
        return {"status": w["status"], "seconds": round(total, 3), "tasks": tasks}

    def graph_queries(self, case_id, reps=20) -> dict:
        g = self.services.orchestration.graph
        c = self.tok["inv"]
        nodes = g.search_nodes(credential=c, case_id=case_id, node_type="PERSON", limit=10)["items"]
        a, b = nodes[0]["node_id"], nodes[-1]["node_id"]
        summary = g.summary(credential=c, case_id=case_id)
        return {"graph": {k: summary.get(k) for k in ("nodes", "edges", "version") if k in summary},
                "search": timed(lambda: g.search_nodes(credential=c, case_id=case_id, q="a", limit=100), reps),
                "neighbourhood_depth1": timed(lambda: g.neighborhood(credential=c, case_id=case_id, node_id=a, depth=1), reps),
                "neighbourhood_depth2": timed(lambda: g.neighborhood(credential=c, case_id=case_id, node_id=a, depth=2), reps),
                "shortest_path": timed(lambda: g.path(credential=c, case_id=case_id, source=a, target=b), reps),
                "visualization": timed(lambda: g.visualization(credential=c, case_id=case_id, max_nodes=300), reps),
                "centrality": timed(lambda: g.analytics(credential=c, case_id=case_id, metric="centrality"), reps)}

    def api(self, case_id, reps=20) -> dict:
        from fastapi.testclient import TestClient
        client = TestClient(self.services.app())
        H = {"Authorization": f"Bearer {self.tok['inv']}"}
        base = f"/api/trinetra/v1/cases/{case_id}"
        paths = {"me": "/api/trinetra/v1/me", "cases": "/api/trinetra/v1/cases",
                 "overview": "/api/trinetra/v1/command-centre/overview", "records_100": f"{base}/records?limit=100",
                 "entities": f"{base}/entities", "entities_summary": f"{base}/entities?fields=summary",
                 "graph_visualization": f"{base}/graph/visualization",
                 "timeline_200": f"{base}/timeline?limit=200", "anomalies": f"{base}/anomalies",
                 "agent_board": f"{base}/agent-board"}
        out = {}
        for name, p in paths.items():
            r = client.get(p, headers=H)
            out[name] = {"status": r.status_code, "bytes": len(r.content),
                         **timed(lambda p=p: client.get(p, headers=H), reps)}
        out["assistant_query"] = timed(lambda: client.post(f"{base}/assistant/query", headers=H, json={
            "question": "Summarize the case", "mode": "deterministic"}), max(5, reps // 4))
        return out

    def audit_append(self, n=200) -> dict:
        audit = self.services.audit
        with self.services.repository.lock:
            size = self.services.repository.connection.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
        lat = []
        for i in range(n):
            t = time.perf_counter()
            audit.log_event("BENCHMARK_EVENT", "Benchmark", "BENCH", "benchmark", {"i": i})
            lat.append(time.perf_counter() - t)
        return {"journal_rows_before": size, "appends": n, "p50_ms": pct(lat, 50), "p95_ms": pct(lat, 95)}

    def close(self):
        self.services.close()


def run(sizes, isolate=False):
    from dfap.trinetra.timeline.synthetic import generate
    results = {"started_at": datetime.now(timezone.utc).isoformat(), "hardware": hardware(), "isolate_parsing": isolate,
               "sizes": {}}
    for size in sizes:
        with tempfile.TemporaryDirectory(prefix=f"trn-bench-{size}-") as tmp:
            stack = Stack(Path(tmp), isolate_parsing=isolate)
            try:
                files, _ = generate(**SIZES[size])
                case = stack.case(f"BENCH-{size.upper()}")
                tracemalloc.start()
                ing = stack.admit(case, files)
                ing["tracemalloc_peak_mb"] = round(tracemalloc.get_traced_memory()[1] / 1024 / 1024, 1)
                tracemalloc.stop()
                entry = {"dataset": SIZES[size], "ingestion": ing}
                entry["workflow"] = stack.workflow(case)
                entry["graph"] = stack.graph_queries(case)
                entry["api"] = stack.api(case)
                entry["audit_append"] = stack.audit_append()
                with stack.services.repository.lock:
                    entry["database_bytes"] = os.path.getsize(stack.settings.database_path)
                results["sizes"][size] = entry
            finally:
                stack.close()
        print(f"[bench] {size}: {json.dumps(results['sizes'][size]['ingestion'])}", flush=True)
    ru = resource.getrusage(resource.RUSAGE_SELF)
    ch = resource.getrusage(resource.RUSAGE_CHILDREN)
    results["process"] = {"cpu_user_s": round(ru.ru_utime, 2), "cpu_system_s": round(ru.ru_stime, 2),
                          "children_cpu_s": round(ch.ru_utime + ch.ru_stime, 2),
                          "peak_rss_mb": round(ru.ru_maxrss / 1024, 1)}
    results["finished_at"] = datetime.now(timezone.utc).isoformat()
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description="TRINETRA benchmark (synthetic data)")
    ap.add_argument("--sizes", default="small,medium")
    ap.add_argument("--isolate-parsing", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    import logging
    logging.disable(logging.INFO)
    res = run([s for s in a.sizes.split(",") if s], isolate=a.isolate_parsing)
    text = json.dumps(res, indent=1)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text)
    print(text)


if __name__ == "__main__":
    main()
