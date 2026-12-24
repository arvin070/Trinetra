"""Module 12 Forensic Reporting Agent: findings aggregation, citation accuracy, unsupported claims, document
generation, redaction, model-assisted summaries, templates, the human review workflow, orchestration and API.

All evidence is synthetic (dfap.trinetra.timeline.synthetic: reserved 555 numbers, RFC 5737 addresses,
fabricated names). Tampering is simulated by dropping the protective triggers first.
"""
from __future__ import annotations

import io
import json
import re
import time
import zipfile
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.api import create_app
from dfap.trinetra.errors import (AuthenticationRequired, AuthorizationDenied, EvidenceIntegrityError, NotFound,
                                  SourceConflict, ValidationFailed)
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.fusion.service import FusionService
from dfap.trinetra.orchestration import build_orchestration
from dfap.trinetra.orchestration.contracts import EvidenceRefModel, Finding, FindingStatus
from dfap.trinetra.orchestration.models import ModelGateway, ModelProvider, ProviderInfo
from dfap.trinetra.orchestration.workflows import StepDefinition, WorkflowDefinition
from dfap.trinetra.reporting import render
from dfap.trinetra.reporting.model import SECTIONS
from dfap.trinetra.reporting.citations import identifier_tokens, record_tokens
from dfap.trinetra.reporting.narrative import HEDGES
from dfap.trinetra.reporting.redaction import leak_check, sensitive_values
from dfap.trinetra.resolution.service import EntityResolutionService
from dfap.trinetra.timeline.synthetic import generate, ingest
from tests.test_trinetra_orchestration import StubAgent
from tests.trinetra_fixtures import CASE, OTHER_CASE, SECOND, TOKEN, Harness

LEGAL, SUP, ADMIN = "legal-token", "sup-token", "admin-token"
SETTLED = {"COMPLETED", "FAILED", "BLOCKED", "CANCELLED", "WAITING_FOR_APPROVAL"}


def wait(engine, workflow_id, timeout=120, states=SETTLED):
    end = time.time() + timeout
    while time.time() < end:
        wf = engine.get_workflow(credential=TOKEN, workflow_id=workflow_id)
        if wf["status"] in states:
            return wf
        time.sleep(0.05)
    raise AssertionError("workflow did not settle")


def make(tmp_path, extra_agents=(), run_standard=True, models=None):
    h = Harness(tmp_path)
    h.auth._tokens.update({SUP: "sup-001", ADMIN: "admin-001"})
    files, _ = generate()
    ingest(h, files)
    fusion = FusionService(h.engine)
    er = EntityResolutionService(h.engine, registry=fusion.registry, fusion=fusion)
    orc = build_orchestration(ingestion=h.engine, fusion=fusion, resolution=er, settings=h.settings,
                              extra_agents=extra_agents, models=models)
    wf = None
    if run_standard:
        wf = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
            "case_id": CASE, "workflow": "STANDARD_INVESTIGATION", "objective": "synthetic M12 investigation"})[
            "workflow_id"])
    return h, orc, wf


@pytest.fixture
def world(tmp_path):
    h, orc, wf = make(tmp_path)
    yield h, orc, wf
    orc.close()
    h.close()


def _report_id(orc, wf):
    return orc.engine.get_results(credential=TOKEN, workflow_id=wf["workflow_id"])["results"][
        "forensic_reporting"]["artifacts"]["report_id"]


def _statements(content):
    return [s for sec in content["sections"] for s in sec["statements"]]


def _record(h, record_id):
    row = h.repo.connection.execute("SELECT * FROM trinetra_records WHERE record_id=?", (record_id,)).fetchone()
    return None if row is None else {**dict(row), "record": json.loads(row["record"])}


def _approve_path(orc, rid, approver=LEGAL):
    """Investigator review, submit, designated approval: the M12.09 path."""
    R = orc.reporting
    v = R.describe_internal(rid)["current_version"]
    R.investigator_review(credential=TOKEN, report_id=rid, expected_version=v,
                          observations=["Reviewed every cited record against the source files."], note="review")
    R.submit(credential=TOKEN, report_id=rid, expected_version=v + 1)
    return R.review(credential=approver, report_id=rid, expected_version=v + 1, decision="APPROVE",
                    comment="Approved after review of the cited records.")


def _claims_workflow(orc, name, steps):
    orc.library.add(WorkflowDefinition(name=name, version="1", description="test-only workflow", steps=[
        StepDefinition(step_id=s, capability=c, depends_on=d) for s, c, d in steps]))


# --------------------------------------------------------------------------- M12.02 aggregation
def test_findings_aggregation_duplicates_conflicts_and_separation(tmp_path):
    def rec(n):
        return h.repo.connection.execute("SELECT record_id, evidence_id, row_sha256, record FROM trinetra_records "
                                         "ORDER BY record_id LIMIT 1 OFFSET ?", (n,)).fetchone()

    def ref(r):
        return EvidenceRefModel(case_id=CASE, evidence_id=r["evidence_id"], record_id=r["record_id"],
                                row_sha256=r["row_sha256"])

    def claims_a(context):
        r0, r1 = rec(0), rec(1)
        return [Finding(finding_id="A-REL", kind="TEST_LINK", statement="Record 0 links two parties.",
                        status=FindingStatus.OBSERVED, evidence_refs=[ref(r0)]),
                Finding(finding_id="A-DUP", kind="TEST_LINK", statement="Shared statement about record 1.",
                        status=FindingStatus.OBSERVED, evidence_refs=[ref(r1)]),
                Finding(finding_id="A-HYP", kind="TEST_PATTERN", statement="A pattern is inferred from record 1.",
                        status=FindingStatus.INFERRED, evidence_refs=[ref(r1)])]

    def claims_b(context):
        r0, r1 = rec(0), rec(1)
        return [Finding(finding_id="B-DUP", kind="TEST_LINK", statement="Shared statement about record 1.",
                        status=FindingStatus.OBSERVED, evidence_refs=[ref(r1)]),
                Finding(finding_id="B-CONTRA", kind="TEST_LINK", statement="Another source disputes record 0.",
                        status=FindingStatus.CONTRADICTED, evidence_refs=[ref(r0)])]

    a, b = StubAgent("TEST_CLAIMS_A", findings=claims_a), StubAgent("TEST_CLAIMS_B", findings=claims_b)
    h, orc, _ = make(tmp_path, extra_agents=[a, b], run_standard=False)
    try:
        _claims_workflow(orc, "TEST_REPORT", [("a", "TEST_CLAIMS_A", []), ("b", "TEST_CLAIMS_B", ["a"]),
                                              ("verify", "FINDINGS_VERIFICATION", ["b"])])
        wf = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
            "case_id": CASE, "workflow": "TEST_REPORT", "objective": "aggregate synthetic claims"})["workflow_id"])
        assert wf["status"] == "COMPLETED"
        rep = orc.reporting.generate(credential=TOKEN, case_id=CASE, workflow_id=wf["workflow_id"])
        c = orc.reporting._version(rep["report_id"])["content"]
        agg = c["aggregation"]
        assert agg["findings_reported"] == 5 and agg["findings_kept"] == 4
        assert agg["duplicates"] == [{"kept": "A-DUP", "duplicate": "B-DUP", "duplicate_agent": b.spec.agent_id,
                                      "basis": "SAME_STATEMENT",
                                      "kept_statement": "Shared statement about record 1.",
                                      "duplicate_statement": "Shared statement about record 1."}]
        bases = {(x["basis"], tuple(x["finding_ids"])) for x in agg["conflicts"]}
        assert ("CONTRADICTED_FINDING", ("B-CONTRA",)) in bases
        assert ("OPPOSING_STATUS_SAME_RECORD", ("A-REL", "B-CONTRA")) in bases
        assert agg["verification_annotations_folded"] >= 1   # FVC-B-CONTRA folded into B-CONTRA, not repeated
        by = {s.get("finding_id"): s for s in _statements(c)}
        assert by["A-REL"]["classification"] == "FACT" and by["A-HYP"]["classification"] == "HYPOTHESIS"
        assert by["B-CONTRA"]["classification"] == "CONFLICT" and by["B-CONTRA"]["verification_notes"]
        assert "B-DUP" not in by and not any(k and k.startswith(("FV-", "FVC-")) for k in by)
        gap = [s for s in c["sections"][12]["statements"] if s["classification"] == "CONFLICT"]
        assert any(s.get("conflict_finding_ids") == ["A-REL", "B-CONTRA"] and s["citations"] for s in gap)
        # verified facts and hypotheses are separated in the summary too
        summary = c["sections"][2]["statements"]
        assert any("algorithmic inferences" in s["text"] and by["A-HYP"]["statement_id"] in s["derived_from"]
                   for s in summary)
    finally:
        orc.close()
        h.close()


# --------------------------------------------------------------------------- M12.04 citations / unsupported claims
def test_citation_accuracy_and_unsupported_claim_detection(tmp_path):
    def claims(context):
        db = h.repo.connection
        row = db.execute("SELECT record_id, evidence_id, row_sha256, record FROM trinetra_records WHERE "
                         "domain='CDR' ORDER BY record_id LIMIT 1").fetchone()
        idents = json.loads(row["record"])["identifiers"]
        caller = next(i["value"] for i in idents if i["field"] == "caller")
        callee = next(i["value"] for i in idents if i["field"] == "callee")
        ok = EvidenceRefModel(case_id=CASE, evidence_id=row["evidence_id"], record_id=row["record_id"],
                              row_sha256=row["row_sha256"])
        ghost = EvidenceRefModel(case_id=CASE, evidence_id=row["evidence_id"], record_id="REC-DOES-NOT-EXIST")
        wrong = EvidenceRefModel(case_id=CASE, evidence_id=row["evidence_id"], record_id=row["record_id"],
                                 row_sha256="e" * 64)
        return [Finding(finding_id="C-OK", kind="TEST_CALL", statement=f"{caller} called {callee}.",
                        status=FindingStatus.OBSERVED, evidence_refs=[ok]),
                Finding(finding_id="C-WRONG-PARTY", kind="TEST_CALL", statement=f"{caller} called +15550009999.",
                        status=FindingStatus.OBSERVED, evidence_refs=[ok]),
                Finding(finding_id="C-GHOST", kind="TEST_CALL", statement="A call record that does not exist.",
                        status=FindingStatus.OBSERVED, evidence_refs=[ghost]),
                Finding(finding_id="C-HASH", kind="TEST_CALL", statement="A record cited with the wrong hash.",
                        status=FindingStatus.INFERRED, evidence_refs=[wrong]),
                Finding(finding_id="C-NONE", kind="TEST_CALL", statement="A claim with no evidence at all.",
                        status=FindingStatus.OBSERVED)]

    stub = StubAgent("TEST_CLAIMS", findings=claims)
    h, orc, _ = make(tmp_path, extra_agents=[stub], run_standard=False)
    try:
        _claims_workflow(orc, "TEST_CITE", [("claims", "TEST_CLAIMS", [])])
        wf = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
            "case_id": CASE, "workflow": "TEST_CITE", "objective": "cite synthetic claims"})["workflow_id"])
        rep = orc.reporting.generate(credential=TOKEN, case_id=CASE, workflow_id=wf["workflow_id"])
        c = orc.reporting._version(rep["report_id"])["content"]
        kept = {s.get("finding_id"): s for s in _statements(c) if not s.get("excluded_statement_id")}
        excluded = {e.get("finding_id"): e for e in c["excluded_statements"]}
        assert kept["C-OK"]["classification"] == "FACT" and kept["C-OK"]["token_check"] == "CONSISTENT"
        assert excluded["C-WRONG-PARTY"]["flags"] == ["IDENTIFIER_NOT_IN_CITED_RECORDS"]
        assert excluded["C-WRONG-PARTY"]["missing_identifiers"] == ["15550009999"]
        assert excluded["C-GHOST"]["flags"] == ["CITATION_RECORD_NOT_FOUND"]
        assert excluded["C-HASH"]["flags"] == ["CITATION_ROW_HASH_MISMATCH"]
        assert kept["C-NONE"]["classification"] == "LIMITATION"   # M04 downgraded it to ABSTAINED: not a fact
        assert not {"C-WRONG-PARTY", "C-GHOST", "C-HASH"} & set(kept)
        # excluded statements are listed (with reasons) in the gaps and limitations section, never as findings
        gaps = [s["text"] for s in c["sections"][12]["statements"]]
        assert sum("Excluded from" in t for t in gaps) == 3
        assert c["validation"]["excluded"] == 3 and c["validation"]["all_facts_verified"]
        # every citation is traceable to the original record: id, source, row number and row hash match the store
        for s in [s for s in _statements(c) if s["classification"] == "FACT"]:
            for cid in s["citations"]:
                cit = c["citations"][cid]
                assert cit["status"] == "VERIFIED" and cit["integrity"] == "VERIFIED"
                if cit["record_id"]:
                    r = _record(h, cit["record_id"])
                    assert (r["evidence_id"], r["row_sha256"], r["record_index"]) == \
                        (cit["evidence_id"], cit["row_sha256"], cit["record_index"])
                    assert cit["source_pointer"] == r["record"]["pointer"]
        cid = kept["C-OK"]["citations"][0]
        out = orc.reporting.verify_citation(credential=TOKEN, report_id=rep["report_id"], citation_id=cid)
        assert out["valid"] and out["record_id"] == c["citations"][cid]["record_id"]
        with pytest.raises(NotFound):
            orc.reporting.verify_citation(credential=TOKEN, report_id=rep["report_id"], citation_id="C-99999")
    finally:
        orc.close()
        h.close()


# --------------------------------------------------------------------------- M12.14 end-to-end report
def test_standard_workflow_report_every_fact_verified_against_source(world):
    h, orc, wf = world
    assert wf["status"] == "WAITING_FOR_APPROVAL"
    out = orc.engine.get_results(credential=TOKEN, workflow_id=wf["workflow_id"])["results"]["forensic_reporting"]
    assert out["agent_id"] == "A23-FORENSIC-REPORTING" and out["summary"]["all_facts_verified"]
    rid = out["artifacts"]["report_id"]
    c = orc.reporting._version(rid)["content"]
    assert [s["section_id"] for s in c["sections"]] == list(SECTIONS)
    assert all(s["statements"] for s in c["sections"])
    assert {f["kind"] for f in c["figures"]} == {"KNOWLEDGE_GRAPH", "TIMELINE", "ACTIVITY_ANOMALY"}
    assert set(c["inputs"]) >= {"EVIDENCE_INTEGRITY_VERIFICATION", "DIGITAL_FOOTPRINT_FUSION", "ENTITY_RESOLUTION",
                                "LINK_ANALYSIS", "BEHAVIOUR_ANALYSIS", "ANOMALY_DETECTION",
                                "TIMELINE_RECONSTRUCTION", "FINDINGS_VERIFICATION"}
    v = c["validation"]
    assert v["facts"] > 50 and v["hypotheses"] > 5 and v["all_facts_verified"]
    assert v["citations_verified"] == v["citations"] and v["factual_accuracy"] == "NOT_VERIFIED"
    # independent re-verification of every factual statement against its source records
    names = sorted({n["value"] for (r,) in h.repo.connection.execute("SELECT record FROM trinetra_records")
                    for n in json.loads(r).get("names", [])}, key=len, reverse=True)
    checked = 0
    for s in _statements(c):
        if s["classification"] not in {"FACT", "HYPOTHESIS", "CONFLICT"}:
            continue
        assert s["citations"], s["text"]
        tokens = set()
        for cid in s["citations"]:
            cit = c["citations"][cid]
            ev = h.repo.connection.execute("SELECT source_sha256 FROM trinetra_evidence WHERE evidence_id=?",
                                           (cit["evidence_id"],)).fetchone()
            assert ev["source_sha256"] == cit["source_sha256"]
            if cit["record_id"]:
                r = _record(h, cit["record_id"])
                assert r["row_sha256"] == cit["row_sha256"] and r["evidence_id"] == cit["evidence_id"]
                tokens |= record_tokens(r["record"])
        if any(c["citations"][x]["record_id"] for x in s["citations"]):
            assert identifier_tokens(s["text"], names) <= tokens, s["text"]
        checked += 1
    assert checked == v["claims"]
    assert c["narrative"]["mode"] == "DETERMINISTIC"
    # case, LDRA, integrity and methodology sections carry their own content
    texts = {sec["section_id"]: " ".join(s["text"] for s in sec["statements"]) for sec in c["sections"]}
    assert "FIR-402/2026" in texts["case_information"] and "synthetic M12 investigation" in texts["objectives"]
    assert "Chain of custody" in texts["integrity"] and "A08-EVIDENCE-VERIFICATION" in texts["methodology"]
    assert "No legal data request" in texts["ldra"] or "Legal data request" in texts["ldra"]
    assert "not evidence of wrongdoing" in texts["anomalies"]


# --------------------------------------------------------------------------- M12.09 review workflow
def test_review_approval_and_finalization_workflow(world):
    h, orc, wf = world
    R = orc.reporting
    rid = _report_id(orc, wf)
    d = R.describe_internal(rid)
    assert d["status"] == "DRAFT" and d["checkpoint"]["status"] == "PENDING"
    with pytest.raises(SourceConflict):          # no investigator review of this version yet
        R.submit(credential=TOKEN, report_id=rid, expected_version=1)
    with pytest.raises(SourceConflict):          # the workflow checkpoint cannot approve an unreviewed draft
        orc.engine.decide_approval(credential=LEGAL, approval_id=d["checkpoint"]["approval_id"], decision="APPROVED",
                                   comment="trying to approve a draft")
    assert R.describe_internal(rid)["checkpoint"]["status"] == "PENDING"
    with pytest.raises(AuthorizationDenied):     # a legal officer cannot act as the investigator reviewer
        R.investigator_review(credential=LEGAL, report_id=rid, expected_version=1, observations=["x x x"])
    fid = next(s["finding_id"] for s in _statements(R._version(rid)["content"])
               if s.get("finding_id") and s["classification"] == "HYPOTHESIS")
    ev = h.repo.connection.execute("SELECT evidence_id FROM trinetra_evidence LIMIT 1").fetchone()[0]
    with pytest.raises(ValidationFailed):        # observation evidence references are validated
        R.investigator_review(credential=TOKEN, report_id=rid, expected_version=1,
                              observations=[{"text": "bad ref", "evidence_refs": [{"evidence_id": "EVD-NOPE"}]}])
    R.investigator_review(credential=TOKEN, report_id=rid, expected_version=1,
                          observations=[{"text": "The handset file matches the seizure log.",
                                         "evidence_refs": [{"evidence_id": ev}]}],
                          dispositions={fid: {"disposition": "DISPUTED", "reason": "Needs subscriber records."}})
    c2 = R._version(rid, 2)["content"]
    disputed = next(s for s in _statements(c2) if s.get("finding_id") == fid)
    assert disputed["classification"] == "CONFLICT" and disputed["investigator_disposition"] == "DISPUTED"
    obs = c2["sections"][13]["statements"][0]
    assert obs["classification"] == "OBSERVATION" and obs["citations"] and "not verified" in obs["note"]
    with pytest.raises(SourceConflict):          # stale version
        R.submit(credential=TOKEN, report_id=rid, expected_version=1)
    R.submit(credential=TOKEN, report_id=rid, expected_version=2)
    with pytest.raises(AuthorizationDenied):     # investigators are not designated approvers
        R.review(credential=TOKEN, report_id=rid, expected_version=2, decision="APPROVE", comment="self approval")
    R.review(credential=LEGAL, report_id=rid, expected_version=2, decision="REQUEST_REVISION",
             comment="Add the seizure context.")
    assert R.describe_internal(rid)["status"] == "REVISION_REQUESTED"
    R.investigator_review(credential=TOKEN, report_id=rid, expected_version=2, observations=["Seizure context added."])
    R.submit(credential=TOKEN, report_id=rid, expected_version=3)
    d = R.review(credential=LEGAL, report_id=rid, expected_version=3, decision="APPROVE",
                 comment="Approved after review.")
    v3 = R._version(rid, 3)
    assert d["status"] == "APPROVED" and d["approval"]["content_sha256"] == v3["content_sha256"]
    assert d["approval"]["via"].startswith("CHECKPOINT") and d["checkpoint"] is None
    assert orc.engine.get_workflow(credential=TOKEN, workflow_id=wf["workflow_id"])["status"] == "COMPLETED"
    with pytest.raises(AuthorizationDenied):     # the approver must be designated and not an author
        R.finalize(credential=TOKEN, report_id=rid, expected_version=3, comment="final")
    d = R.finalize(credential=SUP, report_id=rid, expected_version=3, comment="Finalized for the case file.")
    assert d["status"] == "FINALIZED"
    hist = R.history(credential=TOKEN, report_id=rid)
    assert hist["integrity"]["valid"] and [e["action"] for e in hist["entries"]] == [
        "GENERATED", "INVESTIGATOR_REVIEWED", "SUBMITTED", "REVISION_REQUESTED", "INVESTIGATOR_REVIEWED",
        "SUBMITTED", "APPROVED", "FINALIZED"]
    assert [v["version"] for v in R.versions(credential=TOKEN, report_id=rid)] == [1, 2, 3]
    with pytest.raises(SourceConflict):          # finalized reports are immutable ...
        R.investigator_review(credential=TOKEN, report_id=rid, expected_version=3, observations=["late note"])
    import sqlite3
    with pytest.raises(sqlite3.DatabaseError):   # ... in the database too
        h.repo.connection.execute("UPDATE trinetra_reports SET status='DRAFT' WHERE report_id=?", (rid,))
    with pytest.raises(sqlite3.DatabaseError):
        h.repo.connection.execute("UPDATE trinetra_report_versions SET content='{}' WHERE report_id=?", (rid,))
    actions = [r[0] for r in h.repo.connection.execute(
        "SELECT action FROM trinetra_custody_events WHERE case_id=? AND action LIKE 'REPORT_%'", (CASE,))]
    assert actions == ["REPORT_GENERATED", "REPORT_FINALIZED"]
    events = [r[0] for r in h.repo.connection.execute("SELECT event_type FROM trinetra_events WHERE case_id=?",
                                                      (CASE,))]
    assert "REPORT_GENERATED" in events and events.count("REPORT_STATUS_CHANGED") >= 7


def test_separation_of_duties_rejection_and_finalization_blocked_by_tampering(world):
    h, orc, wf = world
    R = orc.reporting
    rid = _report_id(orc, wf)
    # a supervisor who submits a report cannot then approve it
    R.investigator_review(credential=SUP, report_id=rid, expected_version=1, observations=["Supervisor review."])
    R.submit(credential=SUP, report_id=rid, expected_version=2)
    with pytest.raises(AuthorizationDenied):
        R.review(credential=SUP, report_id=rid, expected_version=2, decision="APPROVE", comment="my own report")
    # rejecting the workflow checkpoint sends the report back and blocks the workflow step
    cp = R.describe_internal(rid)["checkpoint"]["approval_id"]
    orc.engine.decide_approval(credential=LEGAL, approval_id=cp, decision="REJECTED", comment="Not ready yet.")
    assert R.describe_internal(rid)["status"] == "REVISION_REQUESTED"
    assert orc.engine.get_workflow(credential=TOKEN, workflow_id=wf["workflow_id"])["status"] == "BLOCKED"
    # a standalone report (no checkpoint) is approved directly; an approval binds the exact version
    rep = R.generate(credential=TOKEN, case_id=CASE, objectives=["Second report for the same case."])
    d = _approve_path(orc, rep["report_id"])
    assert d["approval"]["via"] == "REPORT_REVIEW" and d["approval"]["version"] == 2
    R.review(credential=LEGAL, report_id=rep["report_id"], expected_version=2, decision="REQUEST_REVISION",
             comment="Revoke: new evidence expected.")
    assert R.describe_internal(rep["report_id"])["approval"] is None
    d = _approve_path(orc, rep["report_id"])
    # tamper a cited record after approval: finalization re-verifies and refuses
    c = R._version(rep["report_id"])["content"]
    cit = next(x for x in c["citations"].values() if x["record_id"])
    db = h.repo.connection
    db.execute("DROP TRIGGER trg_trinetra_records_immutable")
    db.execute("UPDATE trinetra_records SET row_sha256=? WHERE record_id=?", ("0" * 64, cit["record_id"]))
    with pytest.raises(EvidenceIntegrityError):
        R.finalize(credential=SUP, report_id=rep["report_id"], expected_version=d["current_version"],
                   comment="final attempt")
    assert R.describe_internal(rep["report_id"])["status"] == "APPROVED"
    status = db.execute("SELECT status FROM trinetra_evidence WHERE evidence_id=?", (cit["evidence_id"],)).fetchone()[0]
    assert status == "INTEGRITY_QUARANTINED"
    # a new report built now excludes statements citing the quarantined evidence
    rep3 = R.generate(credential=TOKEN, case_id=CASE)
    c3 = R._version(rep3["report_id"])["content"]
    assert any("CITATION_EVIDENCE_INTEGRITY_QUARANTINED" in e["flags"] or "CITATION_CITED_EVIDENCE_INTEGRITY_FAILED"
               in e["flags"] for e in c3["excluded_statements"])
    assert all(c3["citations"][x]["status"] == "VERIFIED" for s in _statements(c3)
               if s["classification"] == "FACT" for x in s["citations"])


# --------------------------------------------------------------------------- M12.08 documents
def test_document_generation_pdf_docx_json(world):
    h, orc, wf = world
    R = orc.reporting
    rid = _report_id(orc, wf)
    pdf = R.export(credential=TOKEN, report_id=rid, fmt="pdf")
    docx = R.export(credential=TOKEN, report_id=rid, fmt="docx")
    js = R.export(credential=TOKEN, report_id=rid, fmt="json")
    assert pdf["state"] == "DRAFT" and pdf["filename"].endswith("-draft-none.pdf")
    data = pdf["content"]
    assert data.startswith(b"%PDF-1.4") and data.rstrip().endswith(b"%%EOF")
    xref = int(data[data.rindex(b"startxref") + 9:].split()[0])
    assert data[xref:xref + 4] == b"xref"
    count = int(re.search(rb"/Type /Pages /Kids \[[^\]]*\] /Count (\d+)", data).group(1))
    assert count > 5 and data.count(b"/Type /Page ") == count
    offsets = [int(x) for x in re.findall(rb"(\d{10}) 00000 n", data)]
    assert all(data[o:].startswith(f"{i} 0 obj".encode()) for i, o in enumerate(offsets, 1))
    assert b"DRAFT - NOT APPROVED" in data and b" re " in data and b" c " in data   # vector figures drawn
    assert b"Knowledge graph" in data and b"/Metadata" not in data
    z = zipfile.ZipFile(io.BytesIO(docx["content"]))
    assert z.testzip() is None and set(z.namelist()) == {"[Content_Types].xml", "_rels/.rels", "word/document.xml"}
    root = ElementTree.fromstring(z.read("word/document.xml"))
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    assert len(root.findall(".//w:tbl", ns)) >= 5
    assert "Supporting evidence references" in "".join(t.text or "" for t in root.iter(f"{{{ns['w']}}}t"))
    doc = json.loads(js["content"])
    body = {k: v for k, v in doc.items() if k != "document_sha256"}
    assert sha256_text(canonical_json(body)) == doc["document_sha256"] == js["document_sha256"]
    assert doc["evidence_manifest"]["manifest_sha256"] and doc["evidence_manifest"]["mac"]["algorithm"] == \
        "HMAC-SHA256"
    for svg in doc["figures_svg"].values():
        ElementTree.fromstring(svg)
        assert "stroke-dasharray" in svg or "No anomalies" in svg or "rect" in svg
    graph = next(f for f in doc["content"]["figures"] if f["kind"] == "KNOWLEDGE_GRAPH")
    assert "CANDIDATE" in graph["legend"] and "inferred" in graph["caption"]
    assert 'stroke-dasharray="2 3"' in doc["figures_svg"]["FIG-GRAPH"]   # candidate edges drawn dotted
    # the activity / anomaly chart with anomalies present (the synthetic case has none)
    from collections import Counter
    from dfap.trinetra.reporting import charts
    fig = charts.activity_figure(Counter({"ENT-A": 9, "ENT-B": 3}), {"ENT-A": "Subject A"},
                                 [{"anomaly_id": "ANM-1", "entity_label": "Subject B", "severity_ratio": 2.5,
                                   "level": "HIGH", "detector": "DAILY_FREQUENCY"}], {"anomalies": 1})
    svg = charts.to_svg(charts.primitives(fig))
    ElementTree.fromstring(svg)
    assert "Subject A" in svg and "2.5 HIGH" in svg and "not wrongdoing" in svg and "No anomalies" not in fig["caption"]
    assert ["Anomaly subject", "Score / level"] in charts.data_table(fig)
    # identical documents render identical bytes
    v = R._version(rid)
    d1 = render.document(content=v["content"], report=R._row(rid), version_row=v, history=[], approval=None,
                         manifest=None, redaction={"policy": "NONE"})
    assert render.export_pdf(d1) == render.export_pdf(d1) and render.export_docx(d1) == render.export_docx(d1)
    # every export is recorded and enters the chain of custody
    n = h.repo.connection.execute("SELECT COUNT(*) FROM trinetra_report_exports WHERE report_id=?", (rid,)).fetchone()[0]
    assert n == 3
    assert orc.verification.custody.verify(CASE)["valid"]
    # the executive template renders fewer sections and never weaker than PARTIAL redaction
    ex = R.generate(credential=TOKEN, case_id=CASE, template_id="EXECUTIVE-SUMMARY", workflow_id=wf["workflow_id"])
    with pytest.raises(AuthorizationDenied):
        R.export(credential=TOKEN, report_id=ex["report_id"], fmt="pdf", redaction="NONE")
    out = R.export(credential=TOKEN, report_id=ex["report_id"], fmt="pdf")
    assert out["redaction"] == "PARTIAL" and len(out["content"]) < len(data)
    with pytest.raises(ValidationFailed):
        R.export(credential=TOKEN, report_id=rid, fmt="html")


# --------------------------------------------------------------------------- M12.10 redaction
def test_redaction_effectiveness_and_role_policies(world):
    h, orc, wf = world
    R = orc.reporting
    rid = _report_id(orc, wf)
    sens = sensitive_values(h.repo, CASE)
    rows = [r[0] for r in h.repo.connection.execute("SELECT row_sha256 FROM trinetra_records")]
    ents = [r[0] for r in h.repo.connection.execute("SELECT node_id FROM trinetra_graph_nodes")]
    people = {v for v, c in sens.items() if c == "PERSON"}
    parts = {p for v in people for p in v.split() if len(p) >= 4}
    digits = {re.sub(r"\D", "", v) for v, c in sens.items() if c == "PHONE"}
    surname = sorted(people)[0].split()[-1]   # a name part on its own, in free text written by an investigator
    R.investigator_review(credential=TOKEN, report_id=rid, expected_version=1,
                          observations=[f"Witness {surname} confirmed the handset belongs to the subscriber."])

    def blob(out):
        if out["format"] == "docx":
            z = zipfile.ZipFile(io.BytesIO(out["content"]))
            return b"".join(z.read(n) for n in z.namelist())
        return out["content"]
    for fmt in ("json", "pdf", "docx"):
        full = blob(R.export(credential=TOKEN, report_id=rid, fmt=fmt, redaction="FULL"))
        assert leak_check(full, sens, rows) == [], fmt
        text = full.decode("latin-1")
        assert not [p for p in parts if re.search(rf"\b{re.escape(p)}\b", text)], fmt
        assert not [d for d in digits if d in re.sub(r"\D", "", text) and d in text], fmt
        assert not [e for e in ents if e in text], fmt                 # content-derived ids aliased
        assert "[PERSON-01]" in text and "[PHONE-01]" in text and "confirmed the handset" in text
        partial = blob(R.export(credential=TOKEN, report_id=rid, fmt=fmt, redaction="PARTIAL"))
        assert set(leak_check(partial, sens, rows)) <= people, fmt    # PARTIAL keeps names only, by design
        assert "******" in partial.decode("latin-1")
        none = blob(R.export(credential=TOKEN, report_id=rid, fmt=fmt, redaction="NONE"))
        assert leak_check(none, sens, rows)                            # the internal copy is complete
    doc = json.loads(R.export(credential=TOKEN, report_id=rid, fmt="json", redaction="FULL")["content"])
    assert doc["redaction"]["policy"] == "FULL" and doc["redaction"]["values_redacted"] > 50
    token = next(c["citation_token"] for c in doc["content"]["citations"].values() if c.get("citation_token"))
    assert "row_sha256" not in json.dumps(doc["content"]["citations"])
    ok = R.verify_citation(credential=TOKEN, report_id=rid, citation_token=token)   # authorized users can trace it
    assert ok["valid"] and ok["record_id"]
    assert "pseudonym" not in json.dumps(doc).lower().replace("pseudonyms", "")    # no mapping travels with it
    # role-based policies: legal officers see PARTIAL by default and cannot ask for NONE
    view = R.get(credential=LEGAL, report_id=rid)
    assert view["redaction"]["policy"] == "PARTIAL"
    assert not leak_check(json.dumps(view["content"]).encode(), {k: v for k, v in sens.items() if v != "PERSON"}, rows)
    with pytest.raises(AuthorizationDenied):
        R.get(credential=LEGAL, report_id=rid, redaction="NONE")
    with pytest.raises(AuthorizationDenied):
        R.export(credential=ADMIN, report_id=rid, fmt="json", redaction="NONE")
    assert R.get(credential=TOKEN, report_id=rid)["redaction"]["policy"] == "NONE"
    assert R.get(credential=SUP, report_id=rid, redaction="FULL")["redaction"]["policy"] == "FULL"
    with pytest.raises(ValidationFailed):
        R.get(credential=TOKEN, report_id=rid, redaction="SOME")
    # secrets are dropped under every policy, ordinary fields that merely contain the word are kept
    from dfap.trinetra.reporting.redaction import Redactor
    for policy in ("NONE", "FULL"):
        out = Redactor(policy, {}, token_key=b"k").apply({"password": "p", "api_key": "k", "token_check": "OK"})
        assert out == {"token_check": "OK"}
    assert all("token_check" in s for sec in doc["content"]["sections"] for s in sec["statements"])


# --------------------------------------------------------------------------- M12.05 model-assisted summary
class _FakeProvider(ModelProvider):
    def __init__(self, behaviour, locality="LOCAL"):
        self.behaviour = behaviour
        self.prompts = []
        self.info = ProviderInfo(name="fake", kind="LOCAL_LLM", locality=locality, model="fake-1")

    def generate(self, system, prompt, *, max_output_tokens, timeout):
        self.prompts.append(prompt)
        items = re.findall(r"evidence_id=(S-\d{4})>>\n\[(FACT|HYPOTHESIS)\] ([^\n]*)", prompt)
        if self.behaviour == "down":
            from dfap.trinetra.orchestration.models import ModelUnavailable
            raise ModelUnavailable()
        facts = [(i, t) for i, c, t in items if c == "FACT"]
        hyps = [(i, t) for i, c, t in items if c == "HYPOTHESIS" and not HEDGES.search(t)]
        if self.behaviour == "good":
            out = [{"text": f"The cited records state: {facts[0][1]}", "statement_ids": [facts[0][0]]},
                   {"text": f"An algorithmic inference suggests that {hyps[0][1]}", "statement_ids": [hyps[0][0]]}]
        else:
            out = [{"text": "A record that was never supplied shows a meeting.", "statement_ids": ["S-9999"]},
                   {"text": f"There were 987654 calls. {facts[0][1]}", "statement_ids": [facts[0][0]]},
                   {"text": f"{facts[0][1]} Also +15550001234 was involved.", "statement_ids": [facts[0][0]]},
                   {"text": f"The account holder is guilty of fraud. {facts[0][1]}", "statement_ids": [facts[0][0]]},
                   {"text": f"It is established that {hyps[0][1]}", "statement_ids": [hyps[0][0]]}]
        return {"text": json.dumps({"sentences": out}), "input_tokens": 10, "output_tokens": 10, "model": "fake-1"}


@pytest.mark.parametrize("behaviour", ["good", "hallucinating", "down", "external"])
def test_model_summary_is_validated_or_falls_back(tmp_path, behaviour):
    provider = _FakeProvider(behaviour, locality="EXTERNAL" if behaviour == "external" else "LOCAL")
    gateway = ModelGateway({"fake": provider}, default="fake", timeout=10)
    h, orc, wf = make(tmp_path, models=gateway)
    gateway.audit = h.audit
    try:
        rep = orc.reporting.generate(credential=TOKEN, case_id=CASE, workflow_id=wf["workflow_id"], use_model=True)
        c = orc.reporting._version(rep["report_id"])["content"]
        n = c["narrative"]
        summary = c["sections"][2]["statements"]
        if behaviour == "good":
            assert n["mode"] == "MODEL_VALIDATED" and n["provider"] == "fake" and not n["rejected"]
            assert [s["text"].split(":")[0].split(" suggests")[0] for s in summary] == [
                "The cited records state", "An algorithmic inference"]
            assert all(s["derived_from"] and s["citations"] for s in summary)
        elif behaviour == "hallucinating":
            assert n["mode"] == "DETERMINISTIC" and n["fallback_used"]
            assert [r["problems"] for r in n["rejected"]] == [
                ["UNKNOWN_STATEMENT_ID"], ["NUMBER_NOT_IN_CITED_STATEMENTS"],
                ["NUMBER_NOT_IN_CITED_STATEMENTS", "IDENTIFIER_NOT_IN_CITED_STATEMENTS"],
                ["CONCLUSIVE_OR_ACCUSATORY_WORDING"], ["HYPOTHESIS_STATED_AS_FACT"]]
            assert not any("guilty" in s["text"] or "987654" in s["text"] for s in summary)
        elif behaviour == "down":
            assert n["mode"] == "DETERMINISTIC" and n["fallback_used"] and n["provider"] == "deterministic-fallback"
        else:   # evidence never goes to an unapproved external provider
            assert n["fallback_used"] and "not approved" in n["reason"] and provider.prompts == []
            v = h.repo.connection.execute("SELECT COUNT(*) FROM audit WHERE payload LIKE "
                                          "'%EXTERNAL_MODEL_TRANSMISSION_BLOCKED%'").fetchone()[0]
            assert v >= 1
        if provider.prompts:   # only verified statements are sent, as delimited data, never raw records
            assert "raw_fields" not in provider.prompts[0] and "<<DATA" in provider.prompts[0]
        assert summary and all(s["classification"] == "SUMMARY" for s in summary)
    finally:
        orc.close()
        h.close()


# --------------------------------------------------------------------------- M12.07 templates
def test_template_management_and_version_history(world):
    h, orc, wf = world
    T = orc.reporting.templates
    names = {(t["template_id"], t["version"]) for t in T.list(credential=TOKEN)}
    assert {("TECHNICAL-DETAILED", 1), ("EXECUTIVE-SUMMARY", 1)} <= names
    content = {"title": "Court bundle summary", "report_type": "EXECUTIVE",
               "sections": ["case_information", "executive_summary", "evidence_inventory", "integrity",
                            "gaps_limitations", "references"],
               "options": {"max_statements_per_section": 3, "minimum_redaction": "FULL"}}
    with pytest.raises(AuthorizationDenied):
        T.save(credential=TOKEN, template_id="COURT-BUNDLE", content=content)
    with pytest.raises(ValidationFailed):   # integrity, limitations and references cannot be dropped
        T.save(credential=ADMIN, template_id="COURT-BUNDLE", content={**content, "sections": ["case_information"]})
    with pytest.raises(ValidationFailed):
        T.save(credential=ADMIN, template_id="COURT-BUNDLE", content={**content, "options": {"bogus": 1}})
    v1 = T.save(credential=ADMIN, template_id="COURT-BUNDLE", content=content)
    v2 = T.save(credential=ADMIN, template_id="COURT-BUNDLE", content={**content, "title": "Court bundle v2"})
    assert (v1["version"], v2["version"]) == (1, 2) and v1["content_sha256"] != v2["content_sha256"]
    rep = orc.reporting.generate(credential=TOKEN, case_id=CASE, template_id="COURT-BUNDLE",
                                 workflow_id=wf["workflow_id"])
    c = orc.reporting._version(rep["report_id"])["content"]
    assert (c["template"]["template_id"], c["template"]["version"]) == ("COURT-BUNDLE", 2)
    assert c["template"]["content_sha256"] == v2["content_sha256"] and c["report_type"] == "EXECUTIVE"
    out = orc.reporting.export(credential=TOKEN, report_id=rep["report_id"], fmt="pdf")
    assert out["redaction"] == "FULL"
    text = out["content"]
    assert b"Behavioural observations" not in text and b"Evidence integrity results" in text
    T.save(credential=ADMIN, template_id="COURT-BUNDLE", content={**content, "retired": True})
    with pytest.raises(ValidationFailed):
        orc.reporting.generate(credential=TOKEN, case_id=CASE, template_id="COURT-BUNDLE")
    assert [t["version"] for t in T.history(credential=TOKEN, template_id="COURT-BUNDLE")] == [1, 2, 3]
    import sqlite3
    with pytest.raises(sqlite3.DatabaseError):
        h.repo.connection.execute("UPDATE trinetra_report_templates SET content='{}'")


# --------------------------------------------------------------------------- M12.11 orchestration and isolation
def test_agent_registration_parameters_and_case_isolation(world):
    h, orc, wf = world
    spec = orc.catalog.describe("A23-FORENSIC-REPORTING")
    assert spec["status"]["state"] == "AVAILABLE" and spec["depends_on"] == ["FINDINGS_VERIFICATION"]
    assert spec["resources"]["uses_model"] and spec["version"] == "trinetra.report.v1"
    from dfap.trinetra.orchestration.adapters import PENDING_AGENTS
    assert PENDING_AGENTS == []
    with pytest.raises(ValidationFailed):
        orc.engine.create_workflow(credential=TOKEN, request={"case_id": CASE, "workflow": "STANDARD_INVESTIGATION",
                                                              "objective": "bad", "parameters": {"report_use_model": 1}})
    wf2 = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
        "case_id": CASE, "workflow": "STANDARD_INVESTIGATION", "objective": "executive run",
        "parameters": {"report_template": "EXECUTIVE-SUMMARY"}})["workflow_id"])
    rid = _report_id(orc, wf2)
    assert orc.reporting.describe_internal(rid)["report_type"] == "EXECUTIVE"
    # case isolation: inv-001 is not a member of the other case
    rep = orc.reporting.generate(credential=SECOND, case_id=OTHER_CASE)
    with pytest.raises(AuthorizationDenied):
        orc.reporting.get(credential=TOKEN, report_id=rep["report_id"])
    with pytest.raises(AuthorizationDenied):
        orc.reporting.export(credential=TOKEN, report_id=rep["report_id"], fmt="json")
    with pytest.raises(AuthorizationDenied):
        orc.reporting.list(credential=TOKEN, case_id=OTHER_CASE)
    with pytest.raises(AuthenticationRequired):
        orc.reporting.list(credential="nope", case_id=CASE)
    assert orc.reporting.list(credential=SECOND, case_id=OTHER_CASE)[0]["report_id"] == rep["report_id"]
    with pytest.raises(NotFound):
        orc.reporting.get(credential=TOKEN, report_id="RPT-UNKNOWN")


def test_api_routes(world):
    h, orc, wf = world
    client = TestClient(create_app(engine=h.engine, orchestration=orc))
    auth = lambda t: {"Authorization": f"Bearer {t}"}   # noqa: E731
    base = f"/api/trinetra/v1/cases/{CASE}/reports"
    assert client.get(base).status_code == 401
    created = client.post(base, headers=auth(TOKEN), json={"objectives": ["API generated report"]})
    assert created.status_code == 201
    rid = created.json()["report_id"]
    assert rid in [r["report_id"] for r in client.get(base, headers=auth(TOKEN)).json()]
    one = f"{base}/{rid}"
    got = client.get(one, headers=auth(LEGAL)).json()
    assert got["redaction"]["policy"] == "PARTIAL" and got["status"] == "DRAFT"
    assert client.get(f"{one}?redaction=NONE", headers=auth(LEGAL)).status_code == 403
    assert client.get(f"/api/trinetra/v1/cases/{OTHER_CASE}/reports/{rid}", headers=auth(SECOND)).status_code == 404
    r = client.post(f"{one}/investigator-review", headers=auth(TOKEN),
                    json={"expected_version": 1, "observations": ["Checked by API."]})
    assert r.status_code == 200 and r.json()["current_version"] == 2
    assert client.post(f"{one}/submit", headers=auth(TOKEN), json={"expected_version": 1}).status_code == 409
    assert client.post(f"{one}/submit", headers=auth(TOKEN), json={"expected_version": 2}).json()["status"] == \
        "UNDER_REVIEW"
    assert client.post(f"{one}/review", headers=auth(TOKEN), json={
        "expected_version": 2, "decision": "APPROVE", "comment": "self"}).status_code == 403
    ok = client.post(f"{one}/review", headers=auth(LEGAL), json={
        "expected_version": 2, "decision": "APPROVE", "comment": "Approved through the API."})
    assert ok.json()["status"] == "APPROVED"
    fin = client.post(f"{one}/finalize", headers=auth(SUP), json={"expected_version": 2, "comment": "Final copy."})
    assert fin.json()["status"] == "FINALIZED"
    ex = client.get(f"{one}/export?format=pdf&redaction=FULL", headers=auth(TOKEN))
    assert ex.status_code == 200 and ex.headers["x-trinetra-report-state"] == "FINALIZED"
    assert ex.headers["x-trinetra-redaction"] == "FULL" and ex.content.startswith(b"%PDF")
    assert b"FINAL REPORT" in ex.content
    js = client.get(f"{one}/export?format=json&redaction=FULL", headers=auth(TOKEN)).json()
    token = next(c["citation_token"] for c in js["content"]["citations"].values() if c.get("citation_token"))
    assert client.post(f"{one}/citations/verify", headers=auth(TOKEN), json={"citation_token": token}).json()["valid"]
    assert client.get(f"{one}/history", headers=auth(TOKEN)).json()["integrity"]["valid"]
    assert len(client.get(f"{one}/versions", headers=auth(TOKEN)).json()) == 2
    assert client.get("/api/trinetra/v1/report-templates", headers=auth(LEGAL)).status_code == 200
    assert client.post("/api/trinetra/v1/report-templates/API-TEMPLATE", headers=auth(TOKEN), json={
        "content": {"title": "x"}}).status_code == 403
    saved = client.post("/api/trinetra/v1/report-templates/API-TEMPLATE", headers=auth(ADMIN), json={
        "content": {"title": "API template", "report_type": "TECHNICAL", "sections": [
            "case_information", "integrity", "gaps_limitations", "references"]}})
    assert saved.status_code == 201 and saved.json()["version"] == 1
    assert len(client.get("/api/trinetra/v1/report-templates/API-TEMPLATE/history", headers=auth(TOKEN)).json()) == 1


def test_identifier_extraction_ignores_digits_inside_ids_and_decimals():
    """Digit runs inside TRINETRA ids or decimals are not phone numbers (found through the M13 GUI)."""
    assert identifier_tokens("Uncertain: ENT-BB4521915C3B5078908D ~ ENT-D1DA7DF7799453909DB0") == set()
    assert identifier_tokens("betweenness 0.191534, degree 19") == set()
    assert identifier_tokens("+15556100004 called 5556100003") == {("NUMBER", "15556100004"), ("NUMBER", "5556100003")}
