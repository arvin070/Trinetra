"""Module 11 Evidence Verification and Chain of Custody: streaming hashes, modified and corrupted evidence,
quarantine, custody chain and keyed checkpoints, audit tampering, lineage and reproducibility, findings
verification, manifests and bundles, retention / legal hold / disposition, authorization, orchestration, API.

All data is synthetic (dfap.trinetra.timeline.synthetic). Tampering is simulated by dropping the protective
triggers first, as an attacker with direct access to the database file could.
"""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.api import create_app
from dfap.trinetra.custody.hashing import sha256_file, sha256_stored_original, sha256_stream
from dfap.trinetra.errors import (AuthenticationRequired, AuthorizationDenied, EvidenceIntegrityError, NotFound,
                                  SourceConflict, ValidationFailed)
from dfap.trinetra.fusion.service import FusionService
from dfap.trinetra.orchestration import build_orchestration
from dfap.trinetra.orchestration.contracts import EvidenceRefModel, Finding, FindingStatus
from dfap.trinetra.orchestration.workflows import StepDefinition, WorkflowDefinition
from dfap.trinetra.resolution.service import EntityResolutionService
from dfap.trinetra.timeline.synthetic import generate, ingest
from tests.test_trinetra_orchestration import StubAgent
from tests.trinetra_fixtures import CASE, OTHER_CASE, SECOND, TOKEN, Harness

LEGAL, SUP, ADMIN = "legal-token", "sup-token", "admin-token"
TERMINAL = {"COMPLETED", "FAILED", "BLOCKED", "CANCELLED",
            "WAITING_FOR_APPROVAL"}   # Module 12: STANDARD_INVESTIGATION ends at the FINAL_REPORT checkpoint


def wait(engine, workflow_id, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        wf = engine.get_workflow(credential=TOKEN, workflow_id=workflow_id)
        if wf["status"] in TERMINAL:
            return wf
        time.sleep(0.05)
    raise AssertionError("workflow did not finish")


def make(tmp_path, extra_agents=(), run_standard=True):
    h = Harness(tmp_path)
    h.auth._tokens.update({SUP: "sup-001", ADMIN: "admin-001"})
    files, _ = generate()
    ingest(h, files)
    fusion = FusionService(h.engine)
    er = EntityResolutionService(h.engine, registry=fusion.registry, fusion=fusion)
    orc = build_orchestration(ingestion=h.engine, fusion=fusion, resolution=er, settings=h.settings,
                              extra_agents=extra_agents)
    wf = None
    if run_standard:
        wf = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
            "case_id": CASE, "workflow": "STANDARD_INVESTIGATION", "objective": "synthetic M11 run"})["workflow_id"])
    return h, orc, wf


@pytest.fixture
def world(tmp_path):
    h, orc, wf = make(tmp_path)
    yield h, orc, wf
    orc.close()
    h.close()


def _evidence(h, name="tl_operator_a.csv"):
    return h.repo.connection.execute("SELECT evidence_id FROM trinetra_evidence WHERE source_name=?",
                                     (name,)).fetchone()[0]


# --------------------------------------------------------------------------- M11.02 hashing
def test_streaming_hashes_and_file_acquisition(tmp_path):
    h = Harness(tmp_path / "db")
    big = (b"timestamp,caller_num,receiver_num,duration_sec\n"
           + b"".join(b"2026-10-12T08:%02d:%02dZ,+15556100001,+15556100002,%d\n" % (i // 60 % 60, i % 60, i)
                      for i in range(60000)))
    path = tmp_path / "acquired_cdr.csv"
    path.write_bytes(big)
    assert len(big) > 3 * 1024 * 1024
    assert sha256_file(path, chunk=4096) == (hashlib.sha256(big).hexdigest(), len(big))
    assert sha256_stream(io.BytesIO(b"")) == (hashlib.sha256(b"").hexdigest(), 0)
    orc = None
    try:
        fusion = FusionService(h.engine)
        orc = build_orchestration(ingestion=h.engine, fusion=fusion,
                                  resolution=EntityResolutionService(h.engine, registry=fusion.registry),
                                  settings=h.settings, start=False)
        v = orc.verification
        grant = h.grant(path.name, big)
        got = v.acquire_file(credential=TOKEN, case_id=CASE, path=path, grant_id=grant)
        assert got["stored_matches_source"] and got["integrity"] == "VERIFIED"
        assert sha256_stored_original(h.repo.connection, got["evidence_id"])[0] == got["sha256_before_read"]
        acq = v.custody_events(credential=TOKEN, case_id=CASE, category="ACQUISITION")["events"]
        assert acq[-1]["action"] == "FILE_ACQUIRED" and acq[-1]["detail"]["file"] == "acquired_cdr.csv"
        # a file that changes between hashing and reading is rejected and recorded
        other = tmp_path / "moving.csv"
        other.write_bytes(big[:5000])
        original = Path.read_bytes
        Path.read_bytes = lambda self: original(self) + b"appended-later\n"
        try:
            with pytest.raises(EvidenceIntegrityError):
                v.acquire_file(credential=TOKEN, case_id=CASE, path=other, grant_id=h.grant(other.name, big[:5000]))
        finally:
            Path.read_bytes = original
        assert v.custody_events(credential=TOKEN, case_id=CASE, category="ACQUISITION")["events"][-1]["action"] == \
            "ACQUISITION_REJECTED"
    finally:
        if orc:
            orc.close()
        h.close()


# --------------------------------------------------------------------------- M11.02-M11.03 modified evidence
def test_modified_and_corrupted_evidence_is_detected_and_quarantined(world):
    h, orc, _ = world
    v, db = orc.verification, h.repo.connection
    ok = v.verify(credential=TOKEN, case_id=CASE)
    assert ok["checked"] == 5 and ok["failed"] == 0 and "does not establish" in ok["meaning"]
    raw_id, rec_id = _evidence(h), _evidence(h, "tl_bank.csv")
    for sql, args in (("UPDATE trinetra_evidence SET raw=? WHERE evidence_id=?", (b"x", raw_id)),
                      ("DELETE FROM trinetra_evidence WHERE evidence_id=?", (raw_id,)),
                      ("UPDATE trinetra_records SET row_sha256='0' WHERE evidence_id=?", (rec_id,)),
                      ("DELETE FROM trinetra_records WHERE evidence_id=?", (rec_id,)),
                      ("DELETE FROM trinetra_processing_history WHERE evidence_id=?", (raw_id,))):
        with pytest.raises(sqlite3.DatabaseError):   # original evidence protection
            db.execute(sql, args)
    db.execute("DROP TRIGGER trg_trinetra_evidence_immutable")
    corrupted = bytearray(db.execute("SELECT raw FROM trinetra_evidence WHERE evidence_id=?", (raw_id,)).fetchone()[0])
    corrupted[10] ^= 0xFF
    db.execute("UPDATE trinetra_evidence SET raw=? WHERE evidence_id=?", (bytes(corrupted), raw_id))
    db.execute("DROP TRIGGER trg_trinetra_records_immutable")
    row = db.execute("SELECT record_id, record FROM trinetra_records WHERE evidence_id=? LIMIT 1", (rec_id,)).fetchone()
    rec = json.loads(row["record"])
    rec["raw_fields"] = {k: "edited" for k in rec["raw_fields"]}
    db.execute("UPDATE trinetra_records SET record=? WHERE record_id=?", (json.dumps(rec), row["record_id"]))
    before = len(h.engine.case_records(CASE, True))
    bad = v.verify(credential=TOKEN, case_id=CASE)
    by = {r["evidence_id"]: r for r in bad["results"]}
    assert bad["failed"] == 2 and set(bad["quarantined"]) == {raw_id, rec_id}
    assert [p["code"] for p in by[raw_id]["problems"]] == ["ORIGINAL_HASH_MISMATCH"]
    assert by[raw_id]["sha256_recomputed"] != by[raw_id]["sha256_recorded"]
    assert [p["code"] for p in by[rec_id]["problems"]] == ["RECORD_HASH_MISMATCH"]
    assert by[rec_id]["problems"][0]["record_ids"] == [row["record_id"]]
    statuses = dict(db.execute("SELECT evidence_id, status FROM trinetra_evidence"))
    assert statuses[raw_id] == statuses[rec_id] == "INTEGRITY_QUARANTINED"
    assert len(h.engine.case_records(CASE, True)) < before   # quarantined evidence leaves every analysis input
    with pytest.raises(EvidenceIntegrityError):
        h.engine.get_original(credential=TOKEN, case_id=CASE, evidence_id=raw_id)
    status = {e["evidence_id"]: e["integrity"] for e in v.integrity_status(credential=TOKEN, case_id=CASE)["evidence"]}
    assert status[raw_id] == "FAILED" and list(status.values()).count("VERIFIED") == 3
    kinds = [r[0] for r in db.execute("SELECT event_type FROM trinetra_events WHERE case_id=?", (CASE,))]
    assert "EVIDENCE_INTEGRITY_FAILED" in kinds
    quarantine = v.custody_events(credential=TOKEN, case_id=CASE, evidence_id=raw_id, category="VERIFICATION")
    assert [e["action"] for e in quarantine["events"] if e["evidence_id"] == raw_id][-2:] == \
        ["INTEGRITY_FAILED", "INTEGRITY_QUARANTINE"]


# --------------------------------------------------------------------------- M11.04 custody
def test_custody_chain_records_the_evidence_lifecycle(world):
    h, orc, _ = world
    v = orc.verification
    ev = _evidence(h)
    h.engine.get_original(credential=TOKEN, case_id=CASE, evidence_id=ev)
    orc.timeline.export(credential=TOKEN, case_id=CASE, fmt="csv")
    v.verify(credential=TOKEN, case_id=CASE, evidence_ids=[ev])
    v.export_bundle(credential=SUP, case_id=CASE, include_originals=True)
    hold = v.retention.place_hold(credential=LEGAL, case_id=CASE, reason="Preserve evidence for the hearing.",
                                  authority_reference="SYN-HOLD-1", evidence_ids=[ev])
    v.retention.release_hold(credential=LEGAL, case_id=CASE, hold_id=hold["hold_id"], reason="Hearing concluded.")
    d = v.retention.request_disposition(credential=TOKEN, case_id=CASE, evidence_id=ev, method="RETURN_TO_OWNER",
                                        reason="Returned to the synthetic owner.", early=True)
    v.retention.decide_disposition(credential=SUP, case_id=CASE, disposition_id=d["disposition_id"], decision="APPROVE",
                                   note="Approved return to the owner.")
    events = v.custody_events(credential=TOKEN, case_id=CASE)["events"]
    cats = {e["category"] for e in events}
    assert cats >= {"UPLOAD", "ACCESS", "PROCESSING", "TRANSFORMATION", "TRANSFER", "EXPORT", "VERIFICATION",
                    "LEGAL_HOLD", "RETENTION", "DISPOSITION"}
    for e in events:
        assert e["actor"] and e["case_id"] == CASE and e["occurred_at"] and e["action"]
    mine = [e for e in events if e["evidence_id"] == ev]
    assert [e["action"] for e in mine][:2] == ["RECEIVED", "NORMALIZED"]
    assert {"ORIGINAL_READ", "AGENT_EVIDENCE_ACCESS", "ORIGINAL_EXPORTED_IN_BUNDLE", "LEGAL_HOLD_PLACED",
            "DISPOSITION_REQUESTED", "DISPOSITION_APPROVED"} <= {e["action"] for e in events}
    agents = {e["detail"].get("agent_id") for e in events if e["action"] == "AGENT_EVIDENCE_ACCESS"}
    assert "A08-EVIDENCE-VERIFICATION" in agents
    runs = {e["action"] for e in events if e["category"] == "TRANSFORMATION"}
    assert {"FUSION_RUN", "ENTITY_RESOLUTION_RUN", "TIMELINE_RUN"} <= runs
    text = json.dumps([e["detail"] for e in events])
    assert "+15556100000" not in text and "raw_fields" not in text   # no evidence content in custody details
    again = v.custody_events(credential=TOKEN, case_id=CASE)["events"]
    assert len(again) == len(events)   # imports are idempotent
    assert v.custody_verify(credential=TOKEN, case_id=CASE)["valid"]


# --------------------------------------------------------------------------- M11.05 tamper evidence
def test_tamper_evident_custody_and_audit(world):
    h, orc, _ = world
    v, db = orc.verification, h.repo.connection
    v.verify(credential=TOKEN, case_id=CASE)
    cp = v.checkpoint(credential=TOKEN, case_id=CASE)
    assert cp["algorithm"] == "HMAC-SHA256" and cp["key_id"] and len(cp["signature"]) == 64
    ok = v.custody_verify(credential=TOKEN, case_id=CASE)
    assert ok["valid"] and ok["checkpoints_verified"] == 1 and ok["audit_journal_valid"]
    for sql in ("UPDATE trinetra_custody_events SET actor='x'", "DELETE FROM trinetra_custody_events",
                "DELETE FROM trinetra_custody_checkpoints", "UPDATE trinetra_integrity_checks SET result='VERIFIED'"):
        with pytest.raises(sqlite3.DatabaseError):
            db.execute(sql)
    # 1) rewrite an entry
    db.execute("DROP TRIGGER trg_trinetra_custody_events_immutable")
    db.execute("UPDATE trinetra_custody_events SET actor='intruder' WHERE case_id=? AND case_seq=3", (CASE,))
    broken = v.custody.verify(CASE)
    assert not broken["valid"] and broken["problems"][0] == {"code": "CHAIN_BROKEN", "case_seq": 3}
    db.execute("UPDATE trinetra_custody_events SET actor=(SELECT actor FROM trinetra_custody_events WHERE case_id=? "
               "AND case_seq=4) WHERE case_id=? AND case_seq=3", (CASE, CASE))
    # 2) truncate the tail behind the checkpoint, re-chaining is impossible without the key
    db.execute("DROP TRIGGER trg_trinetra_custody_events_no_delete")
    db.execute("DELETE FROM trinetra_custody_events WHERE case_id=? AND case_seq>=?", (CASE, cp["case_seq"]))
    codes = {p["code"] for p in v.custody.verify(CASE)["problems"]}
    assert "CHECKPOINT_MISMATCH" in codes
    # 3) a forged checkpoint (no key) is rejected
    db.execute("INSERT INTO trinetra_custody_checkpoints VALUES ('CKP-FORGED',?,1,'0',?,?,?,?,?)",
               (CASE, cp["created_at"], "intruder", cp["key_id"], "HMAC-SHA256", "f" * 64))
    assert "CHECKPOINT_SIGNATURE_INVALID" in {p["code"] for p in v.custody.verify(CASE)["problems"]}
    # 4) the audit journal (HMAC chain) detects modification as well
    seq = db.execute("SELECT MAX(sequence) FROM audit").fetchone()[0]
    payload = json.loads(db.execute("SELECT payload FROM audit WHERE sequence=?", (seq,)).fetchone()[0])
    payload["actor_id"] = "intruder"
    with pytest.raises(sqlite3.DatabaseError):   # the journal is append-only too
        db.execute("UPDATE audit SET payload=? WHERE sequence=?", (json.dumps(payload), seq))
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit'").fetchall():
        db.execute(f"DROP TRIGGER {name}")
    db.execute("UPDATE audit SET payload=? WHERE sequence=?", (json.dumps(payload), seq))
    assert v.custody.verify(CASE)["audit_journal_valid"] is False


# --------------------------------------------------------------------------- M11.06 lineage
def test_evidence_lineage_and_reproducibility(world):
    h, orc, wf = world
    v, db = orc.verification, h.repo.connection
    ev = _evidence(h)
    lin = v.lineage_evidence(credential=TOKEN, case_id=CASE, evidence_id=ev)
    assert lin["evidence"]["source_sha256"] and lin["records"] > 0 and lin["ingestion_jobs"][0]["status"] == "COMPLETED"
    kinds = {r["kind"]: r for r in lin["derived_runs"]}
    assert set(kinds) >= {"FUSION_RUN", "ENTITY_RESOLUTION_RUN", "GRAPH_VERSION", "BEHAVIOUR_RUN", "ANOMALY_RUN",
                          "TIMELINE_RUN"}
    for r in lin["derived_runs"]:
        assert r["stored_output_intact"] and r["algorithm_version"] and r["input_digest"] and r["output_sha256"]
    assert kinds["TIMELINE_RUN"]["parameters"]["duplicate_tolerance_seconds"] == 120   # parameters recorded
    assert kinds["TIMELINE_RUN"]["upstream"]["er_run_version"] == 1
    assert lin["findings"] and all(f["agent_id"] and f["agent_version"] for f in lin["findings"])
    rel = {x["@type"] for x in lin["prov"]["relations"]}
    assert rel >= {"prov:used", "prov:wasGeneratedBy", "prov:wasAssociatedWith", "prov:wasDerivedFrom"}
    fid = next(f["finding_id"] for f in lin["findings"] if f["records_cited"])
    fl = v.lineage_finding(credential=TOKEN, case_id=CASE, finding_id=fid)
    assert fl["produced_by"]["workflow_id"] == wf["workflow_id"] and fl["references"]
    assert all(r["integrity"] == "VERIFIED" and not r["issues"] for r in fl["references"])
    with pytest.raises(NotFound):
        v.lineage_finding(credential=TOKEN, case_id=CASE, finding_id="NOPE")
    rep = v.reproduce(credential=TOKEN, case_id=CASE, kind="TIMELINE_RUN", version=1)
    assert rep["status"] == "REPRODUCED" and rep["inputs_match"] and rep["reexecuted_output_sha256"] == \
        rep["recorded_output_sha256"]
    # later evidence does not change the reconstruction of a past run
    h.ingest("late.csv", b"timestamp,caller_num,receiver_num,duration_sec\n2026-11-02T10:00:00Z,+15556100001,"
                         b"+15556100002,60\n")
    assert v.reproduce(credential=TOKEN, case_id=CASE, kind="TIMELINE_RUN", version=1)["status"] == "REPRODUCED"
    assert v.reproduce(credential=TOKEN, case_id=CASE, kind="FUSION_RUN", version=1)["status"] == "INTEGRITY_ONLY"
    db.execute("DROP TRIGGER trg_trinetra_timeline_runs_immutable")
    db.execute("UPDATE trinetra_timeline_runs SET output=replace(output, 'trinetra.timeline.v1', 'edited') "
               "WHERE case_id=? AND version=1", (CASE,))
    assert v.reproduce(credential=TOKEN, case_id=CASE, kind="TIMELINE_RUN", version=1)["stored_output_intact"] is False
    with pytest.raises(ValidationFailed):
        v.reproduce(credential=TOKEN, case_id=CASE, kind="NOPE", version=1)


# --------------------------------------------------------------------------- M11.07 findings verification
def test_findings_verification_flags_invalid_unsupported_and_contradicted(tmp_path):
    def claims(context):
        db = h.repo.connection
        rec = db.execute("SELECT record_id, evidence_id, row_sha256 FROM trinetra_records LIMIT 1").fetchone()
        ok = EvidenceRefModel(case_id=CASE, evidence_id=rec["evidence_id"], record_id=rec["record_id"],
                              row_sha256=rec["row_sha256"])
        ghost = EvidenceRefModel(case_id=CASE, evidence_id=rec["evidence_id"], record_id="REC-DOES-NOT-EXIST")
        wrong = EvidenceRefModel(case_id=CASE, evidence_id=rec["evidence_id"], record_id=rec["record_id"],
                                 row_sha256="f" * 64)
        return [Finding(finding_id="T-OK", kind="TEST_CLAIM", statement="supported", status=FindingStatus.OBSERVED,
                        evidence_refs=[ok]),
                Finding(finding_id="T-GHOST", kind="TEST_CLAIM", statement="cites a record that does not exist",
                        status=FindingStatus.OBSERVED, evidence_refs=[ghost]),
                Finding(finding_id="T-WRONG", kind="TEST_CLAIM", statement="cites a wrong row hash",
                        status=FindingStatus.INFERRED, evidence_refs=[wrong]),
                Finding(finding_id="T-CONTRA", kind="TEST_CLAIM", statement="sources disagree",
                        status=FindingStatus.CONTRADICTED, evidence_refs=[ok]),
                Finding(finding_id="T-NONE", kind="TEST_CLAIM", statement="no evidence", status=FindingStatus.OBSERVED)]
    stub = StubAgent("TEST_CLAIMS", findings=claims)
    h, orc, _ = make(tmp_path, extra_agents=[stub], run_standard=False)
    try:
        orc.library.add(WorkflowDefinition(name="TEST_FINDINGS", version="1", description="test-only workflow",
                                           steps=[StepDefinition(step_id="claims", capability="TEST_CLAIMS"),
                                                  StepDefinition(step_id="verify", capability="FINDINGS_VERIFICATION",
                                                                 depends_on=["claims"])]))
        wf = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
            "case_id": CASE, "workflow": "TEST_FINDINGS", "objective": "verify synthetic claims"})["workflow_id"])
        assert wf["status"] == "COMPLETED"
        out = orc.engine.get_results(credential=TOKEN, workflow_id=wf["workflow_id"])["results"]["verify"]
        report = orc.verification.findings_report(credential=TOKEN, case_id=CASE)
        by = {r["finding_id"]: r for r in report["results"]}
        assert by["T-OK"]["verification"] == "REFERENCES_VERIFIED"
        assert by["T-GHOST"]["verification"] == "INVALID_REFERENCES" and by["T-GHOST"]["issues"] == ["RECORD_NOT_FOUND"]
        assert by["T-WRONG"]["issues"] == ["ROW_HASH_MISMATCH"]
        assert by["T-NONE"]["finding_status"] == "ABSTAINED"   # M04 already downgrades evidence-free findings
        assert by["T-NONE"]["verification"] == "NO_EVIDENCE_CITED"
        assert [c["finding_id"] for c in report["contradictions"]] == ["T-CONTRA"]
        assert {r["factual_accuracy"] for r in report["results"]} == {"NOT_VERIFIED"}
        assert "does not mean the finding is correct" in report["meaning"]
        assert out["summary"]["invalid_references"] == 2 and out["artifacts"]["factual_accuracy"] == "NOT_VERIFIED"
        assert {f["kind"] for f in out["findings"]} == {"FINDING_INVALID_REFERENCES", "CONTRADICTORY_EVIDENCE_FLAGGED"}
        # standalone run over the latest results, with an UNSUPPORTED finding (no references, not abstained)
        report2 = orc.verification.verify_findings(credential=TOKEN, case_id=CASE)
        assert report2["report_version"] == 2 and report2["by_verification"]["INVALID_REFERENCES"] == 2
        rows = h.repo.connection.execute("SELECT event_type FROM trinetra_events WHERE case_id=?", (CASE,)).fetchall()
        assert "FINDINGS_VERIFIED" in [r[0] for r in rows]
        # an evidence-free factual finding that did not pass through M04 validation is UNSUPPORTED
        v = orc.verification
        real = v._task_findings
        v._task_findings = lambda case_id, workflow_id=None: real(case_id, workflow_id) + [{
            "finding": {"finding_id": "T-RAW", "kind": "TEST_CLAIM", "status": "OBSERVED", "statement": "x",
                        "evidence_refs": []}, "agent_id": "TEST", "agent_version": "1", "capability": "TEST_RAW",
            "step_id": "raw", "task_id": "T", "workflow_id": None, "result_id": "R", "at": "9999", "result_sha256": ""}]
        report3 = v.verify_findings(credential=TOKEN, case_id=CASE)
        assert {r["finding_id"]: r["verification"] for r in report3["results"]}["T-RAW"] == "UNSUPPORTED"
    finally:
        orc.close()
        h.close()


# --------------------------------------------------------------------------- M11.08 manifests and bundles
def test_manifest_and_bundle_verification(world):
    h, orc, _ = world
    v = orc.verification
    m = v.manifest(credential=TOKEN, case_id=CASE)
    assert len(m["evidence"]) == 5 and all(e["source_sha256"] and e["records_digest"] for e in m["evidence"])
    assert m["mac"]["algorithm"] == "HMAC-SHA256" and m["derived_runs"] and m["custody_head"]["case_seq"] > 0
    assert v.verify_manifest(credential=TOKEN, case_id=CASE, manifest=m)["valid"]
    forged = {**m, "evidence": [{**m["evidence"][0], "source_sha256": "0" * 64}] + m["evidence"][1:]}
    codes = {p["code"] for p in v.verify_manifest(credential=TOKEN, case_id=CASE, manifest=forged)["problems"]}
    assert codes == {"MANIFEST_DIGEST_MISMATCH", "MANIFEST_MAC_INVALID", "EVIDENCE_HASH_MISMATCH"}
    with pytest.raises(AuthorizationDenied):   # originals leave TRINETRA only with a designated approver
        v.export_bundle(credential=TOKEN, case_id=CASE, include_originals=True)
    meta_only, meta = v.export_bundle(credential=TOKEN, case_id=CASE)
    assert not meta["includes_originals"] and v.verify_bundle(credential=TOKEN, case_id=CASE, raw=meta_only)["valid"]
    data, meta = v.export_bundle(credential=SUP, case_id=CASE, include_originals=True)
    report = v.verify_bundle(credential=TOKEN, case_id=CASE, raw=data)
    assert report["valid"] and report["originals_checked"] == 5 and report["index_mac_verified"]
    assert report["manifest_mac_verified"] and report["store_checked"] == 5

    def rewrite(transform):
        src, out = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            for name in src.namelist():
                z.writestr(name, transform(name, src.read(name)))
        return out.getvalue()
    original = next(n for n in zipfile.ZipFile(io.BytesIO(data)).namelist() if n.startswith("originals/"))
    tampered = rewrite(lambda n, b: b + b"x" if n == original else b)
    codes = {p["code"] for p in v.verify_bundle(credential=TOKEN, case_id=CASE, raw=tampered)["problems"]}
    assert codes == {"FILE_HASH_MISMATCH", "ORIGINAL_HASH_MISMATCH"}
    reindexed = rewrite(lambda n, b: b.replace(b'"case_id"', b'"case_id" ') if n == "index.json" else b)
    assert "INDEX_MAC_INVALID" in {p["code"] for p in v.verify_bundle(credential=TOKEN, case_id=CASE,
                                                                       raw=reindexed)["problems"]}
    evil = io.BytesIO()
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("../escape.txt", b"x")
    with pytest.raises(ValidationFailed):
        v.verify_bundle(credential=TOKEN, case_id=CASE, raw=evil.getvalue())
    with pytest.raises(ValidationFailed):
        v.verify_bundle(credential=TOKEN, case_id=CASE, raw=b"not a zip")


# --------------------------------------------------------------------------- M11.09 retention and legal hold
def test_retention_legal_hold_and_disposition(world):
    h, orc, _ = world
    r, db = orc.verification.retention, h.repo.connection
    ev, other = _evidence(h), _evidence(h, "tl_bank.csv")
    status = r.status(credential=TOKEN, case_id=CASE)
    assert status["policy"]["version"] == 0 and status["policy"]["content"]["default_days"] == 3650
    assert not any(e["eligible_for_disposition"] for e in status["evidence"])
    with pytest.raises(AuthorizationDenied):
        r.set_policy(credential=TOKEN, content={"default_days": 1})
    assert r.set_policy(credential=ADMIN, content={"default_days": 3650, "by_domain": {"FINANCIAL": 2555}})[
        "version"] == 1
    with pytest.raises(AuthorizationDenied):   # investigators cannot place holds
        r.place_hold(credential=TOKEN, case_id=CASE, reason="Preserve for trial.", authority_reference="X")
    hold = r.place_hold(credential=LEGAL, case_id=CASE, reason="Preserve the whole case for trial.",
                        authority_reference="SYN-HOLD-9")
    assert hold["active"] and hold["scope"] == "CASE"
    with pytest.raises(SourceConflict, match="legal hold"):
        r.request_disposition(credential=TOKEN, case_id=CASE, evidence_id=ev, method="RETURN_TO_OWNER",
                              reason="Owner asked for it back.", early=True)
    r.release_hold(credential=LEGAL, case_id=CASE, hold_id=hold["hold_id"], reason="The trial has concluded.")
    with pytest.raises(SourceConflict):
        r.release_hold(credential=LEGAL, case_id=CASE, hold_id=hold["hold_id"], reason="Released twice by mistake.")
    with pytest.raises(ValidationFailed, match="early"):   # retention period still running
        r.request_disposition(credential=TOKEN, case_id=CASE, evidence_id=ev, method="RETURN_TO_OWNER",
                              reason="Owner asked for it back.")
    d = r.request_disposition(credential=TOKEN, case_id=CASE, evidence_id=ev, method="RETURN_TO_OWNER",
                              reason="Owner asked for it back.", early=True)
    assert d["status"] == "REQUESTED" and d["events"][0]["detail"]["early"]
    with pytest.raises(AuthorizationDenied):   # the requester cannot approve; investigators are not approvers
        r.decide_disposition(credential=TOKEN, case_id=CASE, disposition_id=d["disposition_id"], decision="APPROVE",
                             note="Approving my own request.")
    late_hold = r.place_hold(credential=LEGAL, case_id=CASE, reason="New preservation order received.",
                             authority_reference="SYN-HOLD-10", evidence_ids=[ev])
    with pytest.raises(SourceConflict, match="legal hold"):   # a hold placed after the request still blocks it
        r.decide_disposition(credential=SUP, case_id=CASE, disposition_id=d["disposition_id"], decision="APPROVE",
                             note="Approved for return to the owner.")
    r.release_hold(credential=LEGAL, case_id=CASE, hold_id=late_hold["hold_id"], reason="Order withdrawn by court.")
    done = r.decide_disposition(credential=SUP, case_id=CASE, disposition_id=d["disposition_id"], decision="APPROVE",
                                note="Approved for return to the owner.")
    assert done["status"] == "APPROVED"
    assert db.execute("SELECT status FROM trinetra_evidence WHERE evidence_id=?", (ev,)).fetchone()[0] == "DISPOSED"
    with pytest.raises(SourceConflict):
        h.engine.get_original(credential=TOKEN, case_id=CASE, evidence_id=ev)
    assert all(rec["evidence_id"] != ev for rec in h.engine.case_records(CASE, True))
    with pytest.raises(sqlite3.DatabaseError):   # disposition never deletes the evidence record or its hash
        db.execute("DELETE FROM trinetra_evidence WHERE evidence_id=?", (ev,))
    for sql in ("DELETE FROM trinetra_legal_hold_events", "UPDATE trinetra_disposition_events SET actor='x'"):
        with pytest.raises(sqlite3.DatabaseError):
            db.execute(sql)
    d2 = r.request_disposition(credential=TOKEN, case_id=CASE, evidence_id=other, method="TRANSFER_TO_ARCHIVE",
                               reason="Archive the bank statement.", early=True)
    assert r.decide_disposition(credential=LEGAL, case_id=CASE, disposition_id=d2["disposition_id"], decision="REFUSE",
                                note="Still needed for the financial analysis.")["status"] == "REFUSED"
    st = {e["evidence_id"]: e for e in r.status(credential=TOKEN, case_id=CASE)["evidence"]}
    assert st[other]["retention_days"] == 2555 and st[ev]["disposition"]["status"] == "APPROVED"


# --------------------------------------------------------------------------- M11.12 authorization and isolation
def test_authorization_and_case_isolation(world):
    h, orc, _ = world
    v = orc.verification
    ev = _evidence(h)
    with pytest.raises(AuthenticationRequired):
        v.custody_events(credential="", case_id=CASE)
    for call in (lambda: v.custody_events(credential=TOKEN, case_id=OTHER_CASE),
                 lambda: v.manifest(credential=TOKEN, case_id=OTHER_CASE),
                 lambda: v.verify(credential=TOKEN, case_id=OTHER_CASE)):
        with pytest.raises(AuthorizationDenied):   # inv-001 is not a member of the other case
            call()
    with pytest.raises(NotFound):   # evidence of one case is not visible from another
        v.lineage_evidence(credential=SECOND, case_id=OTHER_CASE, evidence_id=ev)
    with pytest.raises(ValidationFailed):
        v.verify(credential=SECOND, case_id=OTHER_CASE, evidence_ids=[ev])
    assert v.custody_events(credential=SECOND, case_id=OTHER_CASE)["events"] == []
    with pytest.raises(AuthorizationDenied):   # legal officers have no evidence-read permission
        v.lineage_evidence(credential=LEGAL, case_id=CASE, evidence_id=ev)
    assert v.custody.key_id and v.custody._key not in json.dumps(v.custody_verify(credential=TOKEN, case_id=CASE)).encode()


# --------------------------------------------------------------------------- M11.10 orchestration and M11.15
def test_orchestration_integration_and_end_to_end_traceability(world):
    h, orc, wf = world
    steps = {t["step_id"]: t["state"] for t in orc.engine.list_tasks(credential=TOKEN, workflow_id=wf["workflow_id"])}
    assert steps["integrity_validation"] == steps["findings_verification"] == "COMPLETED"
    assert steps["forensic_reporting"] == "WAITING_FOR_APPROVAL"   # Module 12: draft report awaits approval
    results = orc.engine.get_results(credential=TOKEN, workflow_id=wf["workflow_id"])["results"]
    fv = results["findings_verification"]
    assert fv["agent_id"] == "A08-EVIDENCE-VERIFICATION" and fv["summary"]["findings_checked"] > 50
    assert fv["summary"]["invalid_references"] == fv["summary"]["integrity_failed"] == 0
    ctx = orc.context.get(credential=TOKEN, case_id=CASE)["context"]
    assert ctx["verification"]["findings_checked"] == fv["summary"]["findings_checked"]
    kinds = [r[0] for r in h.repo.connection.execute("SELECT event_type FROM trinetra_events WHERE workflow_id=?",
                                                     (wf["workflow_id"],))]
    assert "EVIDENCE_VERIFIED" in kinds and "FINDINGS_VERIFIED" in kinds
    # traceability: original -> records -> runs -> findings -> export -> verified bundle
    v = orc.verification
    ev = _evidence(h)
    lin = v.lineage_evidence(credential=TOKEN, case_id=CASE, evidence_id=ev)
    timeline_finding = next(f for f in lin["findings"] if f["agent_id"] == "A11-TIMELINE-RECONSTRUCTION")
    chain = v.lineage_finding(credential=TOKEN, case_id=CASE, finding_id=timeline_finding["finding_id"])
    assert any(r["evidence_id"] == ev for r in chain["references"])
    exported = orc.timeline.export(credential=TOKEN, case_id=CASE, fmt="json")
    data, meta = v.export_bundle(credential=SUP, case_id=CASE, include_originals=True)
    events = v.custody_events(credential=TOKEN, case_id=CASE)["events"]
    exports = [e for e in events if e["category"] == "EXPORT"]
    assert {e["action"] for e in exports} >= {"TIMELINE_EXPORT", "CASE_BUNDLE_EXPORTED"}
    assert any(e["detail"].get("sha256") == exported["sha256"] for e in exports)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next(n for n in z.namelist() if n.startswith(f"originals/{ev}/"))
        assert hashlib.sha256(z.read(name)).hexdigest() == lin["evidence"]["source_sha256"]
    assert v.verify_bundle(credential=TOKEN, case_id=CASE, raw=data)["valid"]
    assert v.custody_verify(credential=TOKEN, case_id=CASE)["valid"]


# --------------------------------------------------------------------------- M11.11 API
def test_api_routes(world):
    h, orc, _ = world
    client = TestClient(create_app(engine=h.engine, orchestration=orc))
    auth = lambda t: {"Authorization": f"Bearer {t}"}   # noqa: E731
    base = f"/api/trinetra/v1/cases/{CASE}/verification"
    ev = _evidence(h)
    assert client.get(f"{base}/integrity").status_code == 401
    assert client.post(f"{base}/integrity", headers=auth(TOKEN), json={}).json()["failed"] == 0
    assert {e["integrity"] for e in client.get(f"{base}/integrity", headers=auth(TOKEN)).json()["evidence"]} == \
        {"VERIFIED"}
    assert client.get(f"{base}/custody?evidence_id={ev}", headers=auth(TOKEN)).json()["events"]
    assert client.post(f"{base}/custody/checkpoints", headers=auth(TOKEN)).status_code == 201
    assert client.get(f"{base}/custody/verify", headers=auth(TOKEN)).json()["valid"]
    assert client.get(f"{base}/lineage/evidence/{ev}", headers=auth(TOKEN)).json()["derived_runs"]
    assert client.post(f"{base}/reproducibility", headers=auth(TOKEN),
                       json={"kind": "TIMELINE_RUN", "version": 1}).json()["status"] == "REPRODUCED"
    made = client.post(f"{base}/findings", headers=auth(TOKEN), json={})
    assert made.status_code == 201
    assert client.get(f"{base}/findings", headers=auth(TOKEN)).json()["report_version"] == made.json()["report_version"]
    manifest = client.get(f"{base}/manifest", headers=auth(TOKEN)).json()
    assert client.post(f"{base}/manifest/verify", headers=auth(TOKEN), json={"manifest": manifest}).json()["valid"]
    assert client.get(f"{base}/bundle?include_originals=true", headers=auth(TOKEN)).status_code == 403
    bundle = client.get(f"{base}/bundle?include_originals=true", headers=auth(SUP))
    assert bundle.status_code == 200 and bundle.headers["content-type"] == "application/zip"
    assert bundle.headers["X-Includes-Originals"] == "true"
    assert client.post(f"{base}/bundle/verify", headers=auth(TOKEN), content=bundle.content).json()["valid"]
    hold = client.post(f"{base}/legal-holds", headers=auth(LEGAL), json={
        "reason": "Preserve for the synthetic hearing.", "authority_reference": "SYN-HOLD-API"})
    assert hold.status_code == 201
    assert client.post(f"{base}/dispositions", headers=auth(TOKEN), json={
        "evidence_id": ev, "method": "RETURN_TO_OWNER", "reason": "Owner asked for it.", "early": True}).status_code == 409
    assert client.post(f"{base}/legal-holds/{hold.json()['hold_id']}/release", headers=auth(LEGAL),
                       json={"reason": "Hearing finished today."}).json()["active"] is False
    d = client.post(f"{base}/dispositions", headers=auth(TOKEN), json={
        "evidence_id": ev, "method": "RETURN_TO_OWNER", "reason": "Owner asked for it.", "early": True}).json()
    assert client.post(f"{base}/dispositions/{d['disposition_id']}/decision", headers=auth(SUP), json={
        "decision": "APPROVE", "note": "Return approved by supervisor."}).json()["status"] == "APPROVED"
    assert client.get(f"{base}/retention", headers=auth(TOKEN)).json()["holds"]
    assert client.post("/api/trinetra/v1/retention-policy", headers=auth(TOKEN),
                       json={"content": {"default_days": 10}}).status_code == 403
    assert client.get(f"/api/trinetra/v1/cases/{OTHER_CASE}/verification/custody", headers=auth(TOKEN)).status_code == 403
