"""Module 16 quality tests: the end-to-end investigation lifecycle, the performance changes (incremental audit
verification, entity summaries, cached retrieval corpus, indexes, WAL) and resilience (database unavailable,
concurrent API use, defects found by static analysis). Synthetic data only.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
from dfap.trinetra.errors import AuthorizationDenied, ValidationFailed
from dfap.trinetra.ldra.synthetic import TEST_AUTHORIZATION, TEST_TEMPLATE
from dfap.trinetra.timeline.synthetic import generate
from tests.test_trinetra_security import World

API = "/api/trinetra/v1"
SETTLED = {"COMPLETED", "FAILED", "BLOCKED", "CANCELLED", "WAITING_FOR_APPROVAL"}


def wait_workflow(w, wf_id, states=SETTLED, timeout=120):
    eng = w.services.orchestration.engine
    end = time.time() + timeout
    while time.time() < end:
        wf = eng.get_workflow(credential=w.tok["inv1"], workflow_id=wf_id)
        if wf["status"] in states:
            return wf
        time.sleep(0.05)
    raise AssertionError("workflow did not settle")


# ============================================================================ M16.04 end-to-end lifecycle
def test_complete_investigation_lifecycle(tmp_path):
    """Case creation -> ingestion -> agents -> graph -> timeline -> verification -> LDRA -> report approval."""
    w = World(tmp_path, seed=False)
    try:
        S, tok = w.services, w.tok
        reg = S.command.cases
        sup = w.user("sup1")
        case = reg.create(sup, case_number="E2E-0001", title="Synthetic lifecycle", lead_user=w.users["inv1"])["case_id"]
        reg.assign(sup, case, user_id=w.users["legal1"], case_role="LEGAL_REVIEWER")
        # evidence ingestion through admission (designated approver bound to the bytes)
        files, _ = generate()
        for name, (raw, opts) in files.items():
            w.admit(case, "inv1", name, raw, opts)
        ev = S.engine.list_evidence(credential=tok["inv1"], case_id=case)
        assert len(ev) == len(files) and all(e["status"] in {"PROCESSED"} for e in ev)
        # agent execution through orchestration
        wf = S.orchestration.engine.create_workflow(credential=tok["inv1"], request={
            "case_id": case, "workflow": "STANDARD_INVESTIGATION", "objective": "M16 lifecycle"})
        wf = wait_workflow(w, wf["workflow_id"])
        assert wf["status"] == "WAITING_FOR_APPROVAL"   # the FINAL_REPORT checkpoint waits for a human
        results = S.orchestration.engine.get_results(credential=tok["inv1"], workflow_id=wf["workflow_id"])["results"]
        # knowledge graph and timeline
        g = S.orchestration.graph.summary(credential=tok["inv1"], case_id=case)
        assert g["nodes"] > 10 and g["edges"] > 10
        tl = S.orchestration.timeline.timeline(credential=tok["inv1"], case_id=case, limit=10)
        assert tl["total"] > 100
        # evidence verification and custody
        v = S.orchestration.verification.verify(credential=tok["inv1"], case_id=case)
        assert v and all(r["result"] == "VERIFIED" for r in v["results"])
        assert S.orchestration.verification.custody_verify(credential=tok["inv1"], case_id=case)["valid"]
        # LDRA: gaps -> draft -> submit -> designated approval (never sent by TRINETRA)
        ldra = S.orchestration.ldra
        ldra.templates.create(credential=tok["admin1"], template_id="E2E-TEMPLATE", content=TEST_TEMPLATE)
        ldra.templates.review(credential=tok["legal1"], template_id="E2E-TEMPLATE", version=1,
                              decision="LEGALLY_REVIEWED", reference="SYN-E2E-REVIEW")
        ldra.analyse(credential=tok["inv1"], case_id=case)
        rec = next(r for r in ldra.analysis_internal(case)["recommendations"]
                   if r["objective"] == "COMPLETE_SOURCE_COVERAGE" and r["status"] == "DRAFTABLE")
        q = ldra.create_request(credential=tok["inv1"], case_id=case, recommendation_ids=[rec["recommendation_id"]],
                                template_id="E2E-TEMPLATE")
        q = ldra.update_request(credential=tok["inv1"], case_id=case, request_id=q["request_id"], expected_version=1,
                                changes={"recipient": {"name": "Synthetic Operator (test)", "provider_id": "prov-syn",
                                                       "address": "compliance@operator.example.test", "contact": None}})
        ldra.submit(credential=tok["inv1"], case_id=case, request_id=q["request_id"])
        with pytest.raises(AuthorizationDenied):   # the drafter cannot approve
            ldra.review(credential=tok["inv1"], case_id=case, request_id=q["request_id"], decision="APPROVE",
                        comment="self approval attempt", authorization=TEST_AUTHORIZATION)
        a = ldra.review(credential=tok["legal1"], case_id=case, request_id=q["request_id"], decision="APPROVE",
                        comment="Proportionate synthetic request.", authorization=TEST_AUTHORIZATION)
        assert a["status"] == "APPROVED"
        # forensic report: investigator review -> submit -> designated approval -> finalization
        R = S.orchestration.reporting
        rid = results["forensic_reporting"]["artifacts"]["report_id"]
        v1 = R.describe_internal(rid)["current_version"]
        R.investigator_review(credential=tok["inv1"], report_id=rid, expected_version=v1,
                              observations=["Reviewed the cited records."], note="review")
        R.submit(credential=tok["inv1"], report_id=rid, expected_version=v1 + 1)
        R.review(credential=tok["legal1"], report_id=rid, expected_version=v1 + 1, decision="APPROVE",
                 comment="Approved after review of the cited records.")
        assert wait_workflow(w, wf["workflow_id"], {"COMPLETED"})["status"] == "COMPLETED"
        done = R.finalize(credential=tok["sup1"], report_id=rid, expected_version=v1 + 1,
                          comment="Finalized for the synthetic case file.")
        assert done["status"] == "FINALIZED"
        assert S.audit.verify_integrity()
    finally:
        w.close()


# ============================================================================ M16.06 database and audit
def test_incremental_audit_verification_detects_tampering(tmp_path):
    repo = SQLiteRepository(tmp_path / "a.sqlite")
    audit = JournalAuditAdapter(repo, key=b"synthetic-audit-key-for-m16-tests!!")
    for i in range(30):
        audit.log_event("E", "T", f"X{i}", "u", {"i": i})
    db = repo.connection
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit'").fetchall():
        db.execute(f"DROP TRIGGER {name}")
    # tampering with the newest (verified head) row is caught by the very next append
    last = db.execute("SELECT sequence, payload FROM audit ORDER BY sequence DESC LIMIT 1").fetchone()
    p = json.loads(last[1])
    p["actor_id"] = "intruder"
    db.execute("UPDATE audit SET payload=? WHERE sequence=?", (json.dumps(p), last[0]))
    with pytest.raises(ValueError):
        audit.log_event("E", "T", "Y", "u", {})
    # tampering deeper in the chain is caught by the periodic full verification and by any explicit check
    repo2 = SQLiteRepository(tmp_path / "b.sqlite")
    audit2 = JournalAuditAdapter(repo2, key=b"synthetic-audit-key-for-m16-tests!!")
    audit2.FULL_VERIFY_EVERY = 10
    for i in range(12):
        audit2.log_event("E", "T", f"X{i}", "u", {"i": i})
    db2 = repo2.connection
    for (name,) in db2.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit'").fetchall():
        db2.execute(f"DROP TRIGGER {name}")
    p = json.loads(db2.execute("SELECT payload FROM audit WHERE sequence=3").fetchone()[0])
    p["actor_id"] = "intruder"
    db2.execute("UPDATE audit SET payload=? WHERE sequence=3", (json.dumps(p),))
    assert audit2.verify_integrity() is False
    with pytest.raises(ValueError):
        for i in range(audit2.FULL_VERIFY_EVERY + 1):
            audit2.log_event("E", "T", "Z", "u", {"i": i})


def test_audit_append_cost_does_not_grow_with_the_journal(tmp_path):
    repo = SQLiteRepository(tmp_path / "c.sqlite")
    audit = JournalAuditAdapter(repo, key=b"synthetic-audit-key-for-m16-tests!!")

    def batch(n):
        t = time.perf_counter()
        for i in range(n):
            audit.log_event("E", "T", "X", "u", {"i": i})
        return (time.perf_counter() - t) / n
    small = batch(200)
    for _ in range(4):
        batch(500)   # grow the journal to ~2,200 rows
    large = batch(200)
    assert large < small * 4 + 0.002   # before M16 this grew linearly (about 9x at this size)


def test_indexes_wal_and_query_plans(tmp_path):
    from dfap.trinetra.db import apply_migrations
    repo = SQLiteRepository(tmp_path / "p.sqlite")
    apply_migrations(repo)
    db = repo.connection
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    plan = " ".join(r[3] for r in db.execute(
        "EXPLAIN QUERY PLAN SELECT * FROM trinetra_task_results WHERE case_id=? AND status='COMPLETED' ORDER BY created_at",
        ("C",)))
    assert "ix_trinetra_task_results_case_status" in plan and "SCAN" not in plan
    plan = " ".join(r[3] for r in db.execute(
        "EXPLAIN QUERY PLAN SELECT record FROM trinetra_records WHERE case_id=? ORDER BY occurred_at, record_id LIMIT 100",
        ("C",)))
    assert "TEMP B-TREE" not in plan


# ============================================================================ M16.08/10 payload and retrieval
@pytest.fixture(scope="module")
def w(tmp_path_factory):
    world = World(tmp_path_factory.mktemp("m16"))
    eng = world.services.orchestration.engine
    for case in (world.case_a,):
        wf = eng.create_workflow(credential=world.tok["inv1"], request={
            "case_id": case, "workflow": "STANDARD_INVESTIGATION", "objective": "m16"})
        wait_workflow(world, wf["workflow_id"])
    yield world
    world.close()


def test_entity_summary_projection_is_small_and_complete_for_lists(w):
    H, base = w.H("inv1"), f"{API}/cases/{w.case_a}/entities"
    full = w.client.get(base, headers=H)
    summ = w.client.get(base, headers=H, params={"fields": "summary"})
    assert full.status_code == summ.status_code == 200
    f, s = full.json(), summ.json()
    assert len(f) == len(s) > 0 and summ.headers["X-Total-Count"] == full.headers["X-Total-Count"]
    assert len(summ.content) * 3 < len(full.content)
    for a, b in zip(f, s, strict=True):
        assert b["entity_id"] == a["entity_id"] and b["entity_type"] == a["entity_type"]
        assert "source_refs" not in b and b["source_ref_count"] == len(a.get("source_refs") or [])
        assert b.get("canonical_name") == a.get("canonical_name") and b.get("evidence_ids") == a.get("evidence_ids")
    assert w.client.get(base, headers=H, params={"fields": "everything"}).status_code == 422
    with pytest.raises(ValidationFailed):
        w.services.resolution.list_entities(credential=w.tok["inv1"], case_id=w.case_a, fields="x")


def test_retrieval_corpus_is_decoded_once_and_answers_are_unchanged(w):
    a = w.services.assistant
    a.index.ensure(w.case_a)
    q1 = a.ask(credential=w.tok["inv1"], case_id=w.case_a, question="Summarize the case", mode="deterministic")
    corpus = a.index._corpus(w.case_a)
    assert corpus["docs"] and all("hit" in d for d in corpus["docs"])
    assert a.index._corpus(w.case_a) is corpus   # cached per index version
    q2 = a.ask(credential=w.tok["inv1"], case_id=w.case_a, question="Summarize the case", mode="deterministic")
    assert [c["text"] for c in q1["claims"]] == [c["text"] for c in q2["claims"]]
    assert all(c["status"] == "VERIFIED" for c in q2["citations"].values())
    names = a.query_names(w.case_a)
    assert a.query_names(w.case_a) is names


# ============================================================================ M16.11/12 load and resilience
def test_concurrent_api_clients_get_consistent_answers(w):
    paths = [f"{API}/cases/{w.case_a}/records?limit=50", f"{API}/cases/{w.case_a}/graph/visualization",
             f"{API}/cases/{w.case_a}/timeline?limit=50", f"{API}/command-centre/overview", f"{API}/me"]
    errors, statuses = [], []

    def worker(i):
        try:
            for _ in range(5):
                r = w.client.get(paths[i % len(paths)], headers=w.H("inv1" if i % 2 else "inv2"))
                statuses.append(r.status_code)
        except Exception as exc:   # noqa: BLE001 - recorded and asserted below
            errors.append(repr(exc))
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors
    # inv2 is not a member of case A: refused, never an error or data
    assert set(statuses) <= {200, 403} and statuses.count(200) >= 25


def test_database_unavailable_is_a_503_not_a_crash(tmp_path):
    x = World(tmp_path, seed=False)
    try:
        client = TestClient(x.services.app(), raise_server_exceptions=False)
        assert client.get(f"{API}/me", headers=x.H("inv1")).status_code == 200
        x.services.repository.connection.close()
        r = client.get(f"{API}/cases", headers=x.H("inv1"))
        assert r.status_code == 503 and r.json()["error"] == "DATABASE_UNAVAILABLE" and r.headers["Retry-After"]
    finally:
        try:
            x.services.engine.shutdown()
            x.services.orchestration.close()
        except Exception:   # noqa: BLE001 - the connection was closed on purpose
            pass


def test_static_analysis_defect_fixed_in_temporal_sequence():
    from dfap.investigation.temporal_sequence import TemporalSequenceEngine
    assert TemporalSequenceEngine._is_canonical_entity_token("ENT_ABC123") is True
    assert TemporalSequenceEngine._is_canonical_entity_token("not a token") is False


def test_benchmark_harness_runs_and_reports_measurements(tmp_path):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("bench", Path(__file__).resolve().parents[1] / "scripts" /
                                                  "benchmarks" / "trinetra_benchmark.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = mod.run(["small"])
    s = out["sizes"]["small"]
    assert s["ingestion"]["records"] > 200 and s["ingestion"]["records_per_second"] > 0
    assert s["workflow"]["status"] == "WAITING_FOR_APPROVAL" and s["graph"]["graph"]["nodes"] > 0
    assert all(v["status"] == 200 for k, v in s["api"].items() if k != "assistant_query")
    assert out["hardware"]["cpus"] and datetime.fromisoformat(out["finished_at"]) <= datetime.now(timezone.utc)


def test_compression_and_compact_graph_payload(w):
    H, base = w.H("inv1"), f"{API}/cases/{w.case_a}"
    r = w.client.get(f"{base}/records?limit=200", headers={**H, "Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers.get("content-encoding") == "gzip" and r.json()["records"]
    login = w.client.post(f"{API}/auth/login", headers={"Accept-Encoding": "gzip"},
                          json={"username": "inv1", "password": "wrong-password-x"})
    assert "content-encoding" not in login.headers   # sign-in responses are never compressed (BREACH)
    full = w.client.get(f"{base}/graph/visualization", headers=H)
    compact = w.client.get(f"{base}/graph/visualization", headers=H, params={"include_record_ids": "false"})
    f, c = full.json(), compact.json()
    assert [e["data"]["id"] for e in f["edges"]] == [e["data"]["id"] for e in c["edges"]]
    assert all(e["data"]["evidence_event_ids"] == [] for e in c["edges"])
    assert all(a["data"]["metadata"]["evidence_count"] == b["data"]["metadata"]["evidence_count"]
               for a, b in zip(f["edges"], c["edges"], strict=True))
    assert len(compact.content) < len(full.content)


def test_incremental_audit_survives_rolled_back_appends(tmp_path):
    repo = SQLiteRepository(tmp_path / "r.sqlite")
    audit = JournalAuditAdapter(repo, key=b"synthetic-audit-key-for-m16-tests!!")
    audit.log_event("E", "T", "A", "u", {})
    with pytest.raises(RuntimeError):
        with repo.transaction():
            audit.log_event("E", "T", "B", "u", {})   # appended inside a transaction that then rolls back
            raise RuntimeError("business step failed")
    audit.log_event("E", "T", "C", "u", {})           # must not report a false integrity failure
    assert audit.verify_integrity() and repo.connection.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 2
