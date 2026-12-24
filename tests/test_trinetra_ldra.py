"""Module 10 Legal Data Request Agent: evidence-gap analysis, recommendations, templates, documents, validation,
the human review lifecycle, exports, authorized response import through M02, orchestration and API.

All data is synthetic (dfap.trinetra.timeline.synthetic and dfap.trinetra.ldra.synthetic). The test template's
"legal basis" is marked as test text and cites no real law.
"""
from __future__ import annotations

import ast
import io
import json
import sqlite3
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.api import create_app
from dfap.trinetra.errors import AuthenticationRequired, AuthorizationDenied, NotFound, SourceConflict, ValidationFailed
from dfap.trinetra.fusion.service import FusionService
from dfap.trinetra.ldra import analysis as A
from dfap.trinetra.ldra.model import LEGAL_REFERENCE
from dfap.trinetra.ldra.synthetic import TEST_AUTHORIZATION, TEST_TEMPLATE, response_for
from dfap.trinetra.ldra.templates import BUILTIN_ID
from dfap.trinetra.orchestration import build_orchestration
from dfap.trinetra.resolution.service import EntityResolutionService
from dfap.trinetra.timeline.service import TimelineService
from dfap.trinetra.timeline.synthetic import generate, ingest
from tests.trinetra_fixtures import CASE, OTHER_CASE, SECOND, TOKEN, Harness

LEGAL, SUP, ADMIN = "legal-token", "sup-token", "admin-token"
RECIPIENT = {"name": "Synthetic Operator A (test)", "provider_id": "prov-synthetic-op-a",
             "address": "compliance@operator-a.example.test", "contact": None}


def make_case(tmp_path):
    h = Harness(tmp_path)
    h.auth._tokens.update({ADMIN: "admin-001", SUP: "sup-001"})
    files, meta = generate()
    ingest(h, files)
    fusion = FusionService(h.engine)
    fusion.run(credential=TOKEN, case_id=CASE)
    er = EntityResolutionService(h.engine, registry=fusion.registry, fusion=fusion)
    er.resolve(credential=TOKEN, case_id=CASE)
    TimelineService(h.engine).run(credential=TOKEN, case_id=CASE)
    orc = build_orchestration(ingestion=h.engine, fusion=fusion, resolution=er, settings=h.settings)
    orc.ldra.analyse(credential=TOKEN, case_id=CASE)
    return h, orc, meta


@pytest.fixture(scope="module")
def case(tmp_path_factory):
    h, orc, meta = make_case(tmp_path_factory.mktemp("ldra"))
    yield h, orc, meta
    orc.close()
    h.close()


@pytest.fixture
def world(tmp_path):
    h, orc, meta = make_case(tmp_path)
    yield h, orc, meta
    orc.close()
    h.close()


def _review_template(ldra):
    ldra.templates.create(credential=ADMIN, template_id="SYNTHETIC-TEST", content=TEST_TEMPLATE)
    return ldra.templates.review(credential=LEGAL, template_id="SYNTHETIC-TEST", version=1,
                                 decision="LEGALLY_REVIEWED", reference="SYN-LEGAL-REVIEW-1")


def _coverage_rec(ldra, target_type="PHONE_NUMBER"):
    out = ldra.analysis_internal(CASE)
    return next(r for r in out["recommendations"] if r["objective"] == "COMPLETE_SOURCE_COVERAGE"
                and r["target"]["target_type"] == target_type and r["status"] == "DRAFTABLE")


def _submitted(ldra, rec=None, template="SYNTHETIC-TEST"):
    rec = rec or _coverage_rec(ldra)
    q = ldra.create_request(credential=TOKEN, case_id=CASE, recommendation_ids=[rec["recommendation_id"]],
                            template_id=template)
    q = ldra.update_request(credential=TOKEN, case_id=CASE, request_id=q["request_id"], expected_version=1,
                            changes={"recipient": RECIPIENT})
    return ldra.submit(credential=TOKEN, case_id=CASE, request_id=q["request_id"])


def _approved(ldra):
    _review_template(ldra)
    q = _submitted(ldra)
    return ldra.review(credential=LEGAL, case_id=CASE, request_id=q["request_id"], decision="APPROVE",
                       comment="Proportionate: one number, three days, call records only.",
                       authorization=TEST_AUTHORIZATION)


def wait(engine, workflow_id, states=("COMPLETED", "FAILED", "CANCELLED"), timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        wf = engine.get_workflow(credential=TOKEN, workflow_id=workflow_id)
        if wf["status"] in states:
            return wf
        time.sleep(0.05)
    raise AssertionError(f"workflow did not reach {states}")


# --------------------------------------------------------------------------- M10.02-M10.03 gap analysis
def test_gap_analysis_identifies_missing_and_conflicting_evidence(case):
    h, orc, meta = case
    out = orc.ldra.analysis_internal(CASE)
    kinds = out["summary"]["gap_kinds"]
    assert kinds["TIMELINE_SOURCE_COVERAGE_GAP"] == 1 and kinds["CONFLICTING_TIMESTAMP"] == 8
    assert kinds["TIMELINE_MISSING_TIMESTAMP"] == 1 and kinds["TIMELINE_TIMEZONE_UNDECLARED"] == 1
    assert kinds["UNOBSERVED_COUNTERPART_ACCOUNT"] >= 1
    records = {r["record_id"]: r for r in h.engine.case_records(CASE, True)}
    for rec in out["recommendations"]:
        assert rec["objective"] and rec["question"] and rec["justification"] and rec["supporting_evidence"]
        assert len(rec["requested_categories"]) == 1 and rec["recipient"] is None   # minimum scope, no recipient
        for ref in rec["supporting_evidence"]:                                      # traceable to case records
            assert records[ref["record_id"]]["provenance"]["row_sha256"] == ref["row_sha256"]
        for text in (rec["question"], rec["justification"]):
            assert not LEGAL_REFERENCE.search(text)                                  # no fabricated legal text
    coverage = [r for r in out["recommendations"] if r["objective"] == "COMPLETE_SOURCE_COVERAGE"]
    assert {(r["start_time"], r["end_time"]) for r in coverage} == {("2026-10-21T00:00:00Z", "2026-10-24T00:00:00Z")}
    assert meta["gap_days"] == ["2026-10-21", "2026-10-22", "2026-10-23"]
    # the two unexplained conflicts get a narrow window around both recorded times; explained ones do not
    conflict = [r for r in out["recommendations"] if r["objective"] == "RESOLVE_TIMESTAMP_CONFLICT"]
    assert len(conflict) == 2
    assert all(A.parse(r["end_time"]) - A.parse(r["start_time"]) == timedelta(hours=5, minutes=10) for r in conflict)
    funds = [r for r in out["recommendations"] if r["objective"] == "TRACE_FUNDS_ONWARD"]
    assert funds and all(r["dataset_type"] == "BANK" and r["target"]["target_type"] == "BANK_ACCOUNT" for r in funds)
    paths = {q["kind"]: q["resolution_path"] for q in out["questions"]}
    assert paths["TIMELINE_MISSING_TIMESTAMP"] == paths["SOURCE_CLOCK_OFFSET"] == "SOURCE_CORRECTION"
    assert paths["CONFLICTING_TIMESTAMP"] == "LEGAL_REQUEST" and paths["ENTITY_IDENTITY"] == "INVESTIGATOR_REVIEW"
    assert all(q["why"] is not None for q in out["questions"])
    again = orc.ldra.analyse(credential=TOKEN, case_id=CASE)
    assert again["unchanged"] and again["version"] == out["version"]   # deterministic, no new version


def test_recommendations_flag_redundant_unsupported_and_excessive():
    rec = lambda rid, value, start, end, refs=True: {   # noqa: E731
        "recommendation_id": rid, "objective": "COMPLETE_SOURCE_COVERAGE", "dataset_type": "CDR",
        "target": {"target_type": "PHONE_NUMBER", "target_value": value}, "start_time": start, "end_time": end,
        "supporting_evidence": [{"record_id": "R1", "evidence_id": "E1"}] if refs else [], "source_findings": [],
        "gap_ids": [rid], "source_evidence_id": "E1"}
    record = {"record_id": "R1", "case_id": CASE, "evidence_id": "E1", "domain": "CDR",
              "occurred_at": "2026-10-01T10:00:00Z", "provenance": {"row_sha256": "0" * 64},
              "identifiers": [{"type": "PHONE", "value": "+15550000001", "role": "ACTOR"}]}
    held = {**record, "record_id": "R2", "evidence_id": "E2", "occurred_at": "2026-10-03T10:00:00Z"}
    index = A.RecordIndex([record, held], {"E1": {"source_name": "a.csv"}, "E2": {"source_name": "b.csv"}})
    p = {"max_window_days": 31}
    merged = A._merge([rec("X1", "+15550000001", "2026-10-02T00:00:00Z", "2026-10-05T00:00:00Z"),
                       rec("X2", "+15550000001", "2026-10-04T00:00:00Z", "2026-10-06T00:00:00Z")])
    assert len(merged) == 1 and merged[0]["end_time"] == "2026-10-06T00:00:00Z" and merged[0]["merged_from"] == ["X1", "X2"]
    ok = A._check(dict(merged[0]), index, [], p)
    assert ok["status"] == "DRAFTABLE" and [i["code"] for i in ok["issues"]] == ["PARTIALLY_COVERED_IN_CASE"]
    existing = [{"request_id": "Q1", "request_number": "TRN-1", "status": "UNDER_REVIEW", "dataset_type": "CDR",
                 "targets": [{"target_type": "PHONE_NUMBER", "target_value": "+15550000001",
                              "start_time": "2026-10-05T00:00:00Z", "end_time": "2026-10-09T00:00:00Z"}]}]
    assert A._check(dict(merged[0]), index, existing, p)["status"] == "REDUNDANT"
    assert A._check(dict(merged[0]), index, [{**existing[0], "status": "REJECTED"}], p)["status"] == "DRAFTABLE"
    assert A._check(rec("X3", "+15559999999", "2026-10-02T00:00:00Z", "2026-10-03T00:00:00Z"), index, [], p)[
        "status"] == "UNSUPPORTED"
    assert A._check(rec("X4", "+15550000001", "2026-10-02T00:00:00Z", "2026-10-03T00:00:00Z", refs=False), index, [],
                    p)["status"] == "UNSUPPORTED"
    assert A._check(rec("X5", "+15550000001", "2026-09-01T00:00:00Z", "2026-10-30T00:00:00Z"), index, [], p)[
        "status"] == "NEEDS_SCOPE_REVIEW"


def test_unsupported_recommendations_cannot_be_drafted(case):
    _, orc, _ = case
    with pytest.raises(NotFound):
        orc.ldra.create_request(credential=TOKEN, case_id=CASE, recommendation_ids=["LRC-NOT-THERE"])
    with pytest.raises(ValidationFailed):   # two datasets in one request
        out = orc.ldra.analysis_internal(CASE)
        cdr = next(r for r in out["recommendations"] if r["dataset_type"] == "CDR")
        bank = next(r for r in out["recommendations"] if r["dataset_type"] == "BANK")
        orc.ldra.create_request(credential=TOKEN, case_id=CASE,
                                recommendation_ids=[cdr["recommendation_id"], bank["recommendation_id"]])
    with pytest.raises(AuthorizationDenied):   # a legal officer cannot create requests
        orc.ldra.create_request(credential=LEGAL, case_id=CASE, recommendation_ids=[cdr["recommendation_id"]])


# --------------------------------------------------------------------------- M10.04 templates
def test_template_management_versions_and_legal_review(world):
    h, orc, _ = world
    t = orc.ldra.templates
    builtin = t.get(BUILTIN_ID)
    assert builtin["status"] == "DRAFT_UNREVIEWED" and builtin["content"]["legal_basis"] is None
    with pytest.raises(AuthorizationDenied):
        t.create(credential=TOKEN, template_id="SYNTHETIC-TEST", content=TEST_TEMPLATE)   # admin only
    for bad in ({**TEST_TEMPLATE, "sections": [{"key": "x", "heading": "H", "body": "{statute}"}]},   # unknown placeholder
                {**TEST_TEMPLATE, "signature": "x"},                                              # unknown field
                {**TEST_TEMPLATE, "dataset_types": ["EMAIL"]}):
        with pytest.raises(ValidationFailed):
            t.create(credential=ADMIN, template_id="SYNTHETIC-TEST", content=bad)
    v1 = t.create(credential=ADMIN, template_id="SYNTHETIC-TEST", content=TEST_TEMPLATE)
    v2 = t.create(credential=ADMIN, template_id="SYNTHETIC-TEST", content={**TEST_TEMPLATE, "notes": "second"})
    assert (v1["version"], v2["version"]) == (1, 2) and v1["status"] == v2["status"] == "DRAFT_UNREVIEWED"
    with pytest.raises(AuthorizationDenied):   # investigators cannot review
        t.review(credential=TOKEN, template_id="SYNTHETIC-TEST", version=1, decision="LEGALLY_REVIEWED", reference="r")
    h.auth._users["admin-001"].designated_approver = True
    with pytest.raises(AuthorizationDenied):   # the author cannot review their own template
        t.review(credential=ADMIN, template_id="SYNTHETIC-TEST", version=1, decision="LEGALLY_REVIEWED", reference="r")
    h.auth._users["admin-001"].designated_approver = False
    with pytest.raises(ValidationFailed):   # the built-in template has no legal basis
        t.review(credential=LEGAL, template_id=BUILTIN_ID, version=1, decision="LEGALLY_REVIEWED", reference="r")
    reviewed = t.review(credential=LEGAL, template_id="SYNTHETIC-TEST", version=1, decision="LEGALLY_REVIEWED",
                        reference="SYN-LEGAL-REVIEW-1")
    assert reviewed["status"] == "LEGALLY_REVIEWED" and t.get("SYNTHETIC-TEST", 2)["status"] == "DRAFT_UNREVIEWED"
    assert t.review(credential=LEGAL, template_id="SYNTHETIC-TEST", version=2, decision="RETIRED",
                    reference="superseded")["status"] == "RETIRED"
    with pytest.raises(sqlite3.DatabaseError):
        h.repo.connection.execute("UPDATE trinetra_ldra_templates SET content='{}' WHERE template_id='SYNTHETIC-TEST'")
    assert {x["template_id"] for x in t.list(credential=LEGAL)} == {BUILTIN_ID, "SYNTHETIC-TEST"}


# --------------------------------------------------------------------------- M10.05, M10.08 documents and exports
def test_document_generation_and_exports(world):
    _, orc, _ = world
    ldra = orc.ldra
    rec = _coverage_rec(ldra)
    q = ldra.create_request(credential=TOKEN, case_id=CASE, recommendation_ids=[rec["recommendation_id"]])
    doc = ldra.document(CASE, q["request_id"])
    assert doc["state"] == "DRAFT" and doc["marking"].startswith("DRAFT - NOT APPROVED")
    assert doc["case_reference"]["case_id"] == CASE and doc["request"]["request_number"] == q["request_number"]
    assert doc["purpose"]["objective"] == "COMPLETE_SOURCE_COVERAGE" and doc["investigative_justification"]
    assert doc["supporting_evidence"] == rec["supporting_evidence"]
    assert doc["requested_record_categories"][0]["category"] == "call_detail_records"
    assert doc["scope"]["targets"][0]["start_time"] == rec["start_time"] and doc["scope"]["time_zone"] == "UTC"
    assert doc["recipient"]["name"].startswith("[to be completed")
    auth = doc["authorization"]
    assert auth["legal_basis"] is None and auth["authority_reference"].startswith("[to be completed")
    assert "outside TRINETRA" in auth["signature"] and auth["issuing_officer"].startswith("[to be completed")
    assert doc["review_and_approval"]["approved_by"] is None and "not themselves legal authority" in \
        doc["review_and_approval"]["note"]
    exports = {f: ldra.export(credential=TOKEN, case_id=CASE, request_id=q["request_id"], fmt=f)
               for f in ("json", "pdf", "docx")}
    assert json.loads(exports["json"]["content"])["state"] == "DRAFT"
    pdf = exports["pdf"]["content"]
    assert pdf.startswith(b"%PDF-1.4") and pdf.rstrip().endswith(b"%%EOF") and b"DRAFT - NOT APPROVED" in pdf
    with zipfile.ZipFile(io.BytesIO(exports["docx"]["content"])) as z:
        assert set(z.namelist()) == {"[Content_Types].xml", "_rels/.rels", "word/document.xml"}
        xml = z.read("word/document.xml").decode()
    assert "DRAFT - NOT APPROVED" in xml and q["request_number"] in xml
    again = ldra.export(credential=TOKEN, case_id=CASE, request_id=q["request_id"], fmt="pdf")
    assert again["sha256"] == exports["pdf"]["sha256"]   # deterministic bytes
    assert all(e["filename"].endswith(f"-v1-draft.{f}") for f, e in exports.items())
    with pytest.raises(ValidationFailed):
        ldra.export(credential=TOKEN, case_id=CASE, request_id=q["request_id"], fmt="html")


# --------------------------------------------------------------------------- M10.06 validation
def test_request_validation(world):
    h, orc, _ = world
    ldra = orc.ldra
    rec = _coverage_rec(ldra)
    q = ldra.create_request(credential=TOKEN, case_id=CASE, recommendation_ids=[rec["recommendation_id"]])
    codes = lambda v: {i["code"] for i in v["issues"] if i["severity"] == "ERROR"}   # noqa: E731
    assert codes(q["validation"]) == {"MISSING_RECIPIENT"}
    with pytest.raises(ValidationFailed, match="MISSING_RECIPIENT"):
        ldra.submit(credential=TOKEN, case_id=CASE, request_id=q["request_id"])
    target = q["content"]["targets"][0]
    wide = {**target, "start_time": "2026-09-01T00:00:00Z", "end_time": "2026-11-10T00:00:00Z",
            "requested_categories": ["all"]}
    tampered = [{**q["content"]["supporting_evidence"][0], "row_sha256": "f" * 64}]
    q = ldra.update_request(credential=TOKEN, case_id=CASE, request_id=q["request_id"], expected_version=1,
                            changes={"targets": [wide], "supporting_evidence": tampered, "recipient": RECIPIENT,
                                     "justification": "Required under Section 91 of the Example Act, 1973 for this."})
    v = ldra.validate_request(credential=TOKEN, case_id=CASE, request_id=q["request_id"])
    assert codes(v) >= {"EXCESSIVE_CATEGORIES", "EXCESSIVE_WINDOW", "SCOPE_EXCEEDS_SUPPORT",
                        "INVALID_EVIDENCE_REFERENCE"}
    assert "LEGAL_REFERENCE_IN_FREE_TEXT" in {i["code"] for i in v["issues"]}
    original_refs = ldra.versions(credential=TOKEN, case_id=CASE, request_id=q["request_id"])[0]["content"][
        "supporting_evidence"]
    q = ldra.update_request(credential=TOKEN, case_id=CASE, request_id=q["request_id"], expected_version=2,
                            changes={"targets": [{**target, "target_value": "+15559999999"}],
                                     "supporting_evidence": original_refs})
    assert "UNSUPPORTED_TARGET" in codes(ldra.validate_request(credential=TOKEN, case_id=CASE,
                                                               request_id=q["request_id"]))
    with pytest.raises(SourceConflict):   # stale version
        ldra.update_request(credential=TOKEN, case_id=CASE, request_id=q["request_id"], expected_version=1,
                            changes={"purpose": "x" * 30})
    # approval stage: built-in template is not legally reviewed and authorization is missing
    q2 = ldra.create_request(credential=SECOND, case_id=CASE, recommendation_ids=[_coverage_rec(ldra, "IMEI")[
        "recommendation_id"]])
    q2 = ldra.update_request(credential=SECOND, case_id=CASE, request_id=q2["request_id"], expected_version=1,
                             changes={"recipient": RECIPIENT})
    q2 = ldra.submit(credential=SECOND, case_id=CASE, request_id=q2["request_id"])
    assert q2["status"] == "UNDER_REVIEW"
    v = ldra.validate_request(credential=LEGAL, case_id=CASE, request_id=q2["request_id"], stage="approve")
    assert codes(v) == {"TEMPLATE_NOT_LEGALLY_REVIEWED", "MISSING_AUTHORIZATION"}
    with pytest.raises(ValidationFailed, match="TEMPLATE_NOT_LEGALLY_REVIEWED"):
        ldra.review(credential=LEGAL, case_id=CASE, request_id=q2["request_id"], decision="APPROVE",
                    comment="Looks proportionate to me.", authorization=TEST_AUTHORIZATION)


# --------------------------------------------------------------------------- M10.07 lifecycle
def test_approval_rejection_and_revision_workflow(world):
    h, orc, _ = world
    ldra = orc.ldra
    _review_template(ldra)
    q = _submitted(ldra)
    rid = q["request_id"]
    with pytest.raises(SourceConflict):
        ldra.update_request(credential=TOKEN, case_id=CASE, request_id=rid, expected_version=2,
                            changes={"purpose": "x" * 40})   # not editable under review
    with pytest.raises(AuthorizationDenied):
        ldra.review(credential=TOKEN, case_id=CASE, request_id=rid, decision="APPROVE", comment="self approval",
                    authorization=TEST_AUTHORIZATION)
    with pytest.raises(ValidationFailed):
        ldra.review(credential=LEGAL, case_id=CASE, request_id=rid, decision="REQUEST_REVISION", comment="short")
    q = ldra.review(credential=LEGAL, case_id=CASE, request_id=rid, decision="REQUEST_REVISION",
                    comment="Narrow the justification to the three missing days.")
    assert q["status"] == "DRAFT"
    q = ldra.update_request(credential=TOKEN, case_id=CASE, request_id=rid, expected_version=2,
                            changes={"justification": q["content"]["justification"] + " Narrowed as requested."})
    q = ldra.submit(credential=TOKEN, case_id=CASE, request_id=rid)
    approved = ldra.review(credential=LEGAL, case_id=CASE, request_id=rid, decision="APPROVE",
                           comment="Proportionate after revision.", authorization=TEST_AUTHORIZATION,
                           expected_version=3)
    assert approved["status"] == "APPROVED" and approved["approval"]["request_version"] == 3
    assert approved["approval"]["content_sha256"] == approved["content_sha256"]
    assert ldra.document(CASE, rid)["state"] == "APPROVED"
    assert ldra.document(CASE, rid, version=2)["state"] == "DRAFT"   # earlier versions stay drafts
    approved_doc = ldra.document(CASE, rid)
    assert approved_doc["authorization"]["legal_basis"].startswith("SYNTHETIC TEST TEXT")
    assert approved_doc["authorization"]["authority_reference"] == "SYNTHETIC-ORDER-0001"
    assert b"APPROVED FOR MANUAL ISSUE" in ldra.export(credential=TOKEN, case_id=CASE, request_id=rid,
                                                         fmt="pdf")["content"]
    with pytest.raises(SourceConflict):
        ldra.submit(credential=TOKEN, case_id=CASE, request_id=rid)
    comments = ldra.comments(credential=TOKEN, case_id=CASE, request_id=rid)
    assert [c["kind"] for c in comments] == ["REVISION_REQUEST", "APPROVAL"]
    # rejection path, then close; separation of duties for a designated author
    q2 = _submitted(ldra, rec=_coverage_rec(ldra, "IMEI"))
    rejected = ldra.review(credential=LEGAL, case_id=CASE, request_id=q2["request_id"], decision="REJECT",
                           comment="The IMEI is already covered by the phone request.")
    assert rejected["status"] == "REJECTED"
    with pytest.raises(SourceConflict):
        ldra.review(credential=LEGAL, case_id=CASE, request_id=q2["request_id"], decision="APPROVE",
                    comment="changed my mind", authorization=TEST_AUTHORIZATION)
    assert ldra.close(credential=TOKEN, case_id=CASE, request_id=q2["request_id"],
                      reason="Rejected at legal review.")["status"] == "CLOSED"
    h.auth._users["admin-001"].designated_approver = True
    out = ldra.analysis_internal(CASE)
    other = next(r for r in out["recommendations"] if r["objective"] == "TRACE_FUNDS_ONWARD")
    q3 = ldra.create_request(credential=ADMIN, case_id=CASE, recommendation_ids=[other["recommendation_id"]],
                             template_id="SYNTHETIC-TEST")
    ldra.update_request(credential=ADMIN, case_id=CASE, request_id=q3["request_id"], expected_version=1,
                        changes={"recipient": {**RECIPIENT, "name": "Synthetic Bank (test)"}})
    ldra.submit(credential=ADMIN, case_id=CASE, request_id=q3["request_id"])
    with pytest.raises(AuthorizationDenied, match="Separation of duties"):
        ldra.review(credential=ADMIN, case_id=CASE, request_id=q3["request_id"], decision="APPROVE",
                    comment="approving my own request", authorization=TEST_AUTHORIZATION)
    h.auth._users["admin-001"].designated_approver = False


# --------------------------------------------------------------------------- M10.12 authorization and audit
def test_authorization_isolation_and_tamper_evident_history(world):
    h, orc, _ = world
    ldra = orc.ldra
    q = _approved(ldra)
    rid = q["request_id"]
    with pytest.raises(AuthenticationRequired):
        ldra.get(credential="", case_id=CASE, request_id=rid)
    with pytest.raises(NotFound):   # a request is only visible inside its own case
        ldra.get(credential=SECOND, case_id=OTHER_CASE, request_id=rid)
    with pytest.raises(AuthorizationDenied):   # inv-001 is not a member of the other case
        ldra.list(credential=TOKEN, case_id=OTHER_CASE)
    with pytest.raises(AuthorizationDenied):   # recording issue needs DISPATCH_REQUEST (supervisor)
        ldra.record_manual_issue(credential=TOKEN, case_id=CASE, request_id=rid, method="REGISTERED_POST",
                                 issued_at=datetime.now(timezone.utc).isoformat(), external_reference="X")
    hist = ldra.history(credential=TOKEN, case_id=CASE, request_id=rid)
    assert [e["action"] for e in hist["entries"]] == ["REQUEST_CREATED", "REQUEST_EDITED", "SUBMITTED_FOR_REVIEW",
                                                      "APPROVED"]
    assert hist["chain"]["valid"] and hist["chain"]["entries"] == 4
    db = h.repo.connection
    for sql in ("UPDATE trinetra_ldra_history SET actor='x'", "DELETE FROM trinetra_ldra_history",
                "UPDATE trinetra_ldra_request_versions SET content='{}'", "DELETE FROM trinetra_ldra_approvals",
                "UPDATE trinetra_ldra_requests SET created_by='x'", "DELETE FROM trinetra_ldra_requests"):
        with pytest.raises(sqlite3.DatabaseError):
            db.execute(sql)
    last = hist["entries"][-1]
    db.execute("INSERT INTO trinetra_ldra_history VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (rid, 5, CASE, last["at"], "intruder", "APPROVED", "APPROVED", "APPROVED", 2, "{}", "0" * 64, "0" * 64))
    broken = ldra.history(credential=TOKEN, case_id=CASE, request_id=rid)["chain"]
    assert broken == {"valid": False, "entries": 5, "broken_at_seq": 5}
    actions = {e.action for e in h.audit.get_events_for_entity(rid)}
    assert {"LDRA_REQUEST_CREATED", "LDRA_SUBMITTED_FOR_REVIEW", "LDRA_APPROVED"} <= actions


def test_no_transmission_capability_in_ldra():
    root = Path(__file__).resolve().parents[1] / "dfap" / "trinetra" / "ldra"
    banned = {"smtplib", "socket", "requests", "httpx", "urllib.request", "ftplib", "paramiko", "aiohttp",
              "dfap.ldrm_subsystem.services.dispatch_service", "dfap.ldrm_subsystem.providers"}
    for path in root.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            for n in names:
                assert not any(n == b or n.startswith(b + ".") for b in banned), f"{path.name} imports {n}"


# --------------------------------------------------------------------------- M10.09 responses and M10.15 flow
def test_complete_workflow_with_authorized_response(world):
    h, orc, _ = world
    ldra = orc.ldra
    q = _approved(ldra)
    rid = q["request_id"]
    name, raw = response_for(q["content"])
    with pytest.raises(SourceConflict):   # not yet issued: no response is accepted
        ldra.import_response(credential=TOKEN, case_id=CASE, request_id=rid, source_name=name, raw=raw)
    with pytest.raises(ValidationFailed):
        ldra.record_manual_issue(credential=SUP, case_id=CASE, request_id=rid, method="EMAIL_FROM_TRINETRA",
                                 issued_at=datetime.now(timezone.utc).isoformat(), external_reference="X")
    with pytest.raises(ValidationFailed):   # issue time in the future
        ldra.record_manual_issue(credential=SUP, case_id=CASE, request_id=rid, method="REGISTERED_POST",
                                 issued_at=(datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
                                 external_reference="SYN-DISPATCH-77")
    q = ldra.record_manual_issue(credential=SUP, case_id=CASE, request_id=rid, method="REGISTERED_POST",
                                 issued_at=datetime.now(timezone.utc).isoformat(), external_reference="SYN-DISPATCH-77")
    assert q["status"] == "ISSUED_MANUALLY" and "TRINETRA sent nothing" in q["manual_issue"]["statement"]
    assert ldra.document(CASE, rid)["manual_issue"]["external_reference"] == "SYN-DISPATCH-77"
    with pytest.raises(AuthorizationDenied):   # legal officers cannot ingest evidence
        ldra.import_response(credential=LEGAL, case_id=CASE, request_id=rid, source_name=name, raw=raw)
    before = len(h.engine.case_records(CASE, True))
    got = ldra.import_response(credential=TOKEN, case_id=CASE, request_id=rid, source_name=name, raw=raw,
                               received_at=datetime.now(timezone.utc).isoformat(), provider_reference="SYN-RESP-1")
    assert got["accepted"] and got["ingestion"]["status"].startswith("COMPLETED")
    assert got["request"]["status"] == "RESPONSE_RECEIVED" and not ldra._grants   # single-use grant removed
    ev = h.repo.connection.execute("SELECT evidence_basis, grant_id FROM trinetra_evidence WHERE evidence_id=?",
                                   (got["evidence_id"],)).fetchone()
    assert ev["evidence_basis"] == "AUTHORISED" and ev["grant_id"].startswith("LDRA-GRANT-")
    assert got["scope"]["out_of_scope"] == 1 and got["scope"]["outside_period"] == 1   # flagged, kept
    assert len(h.engine.case_records(CASE, True)) == before + got["scope"]["records"]
    wf = wait(orc.engine, got["incremental_workflow_id"])
    assert wf["status"] == "COMPLETED" and wf["name"] == "INCREMENTAL_EVIDENCE_ANALYSIS"
    rows = h.repo.connection.execute("SELECT event_type, payload FROM trinetra_events WHERE case_id=?",
                                     (CASE,)).fetchall()
    kinds = [r["event_type"] for r in rows]
    assert "ADDITIONAL_EVIDENCE_RECEIVED" in kinds and kinds.count("LEGAL_REQUEST_STATUS_CHANGED") >= 5
    again = ldra.analyse(credential=TOKEN, case_id=CASE)
    assert not again["unchanged"]
    after = [r for r in ldra.analysis_internal(CASE)["recommendations"]
             if r["target"]["target_value"] == q["content"]["targets"][0]["target_value"]
             and r["objective"] == "COMPLETE_SOURCE_COVERAGE"]
    assert after and after[0]["status"] == "REDUNDANT"   # the request now covers this gap
    responses = ldra.responses(credential=TOKEN, case_id=CASE, request_id=rid)
    assert len(responses) == 1 and responses[0]["detail"]["incremental_workflow_id"] == wf["workflow_id"]
    closed = ldra.close(credential=TOKEN, case_id=CASE, request_id=rid, reason="Response received and analysed.")
    assert closed["status"] == "CLOSED" and ldra.document(CASE, rid)["state"] == "APPROVED"
    with pytest.raises(SourceConflict):
        ldra.import_response(credential=TOKEN, case_id=CASE, request_id=rid, source_name="late.csv", raw=raw)
    assert ldra.history(credential=TOKEN, case_id=CASE, request_id=rid)["chain"]["valid"]


# --------------------------------------------------------------------------- M10.10 orchestration
def test_orchestration_gap_identification_and_drafting(world):
    h, orc, _ = world
    wf = orc.engine.create_workflow(credential=TOKEN, request={"case_id": CASE, "workflow": "EVIDENCE_GAP_RESOLUTION",
                                                               "objective": "synthetic gap resolution"})
    wf = wait(orc.engine, wf["workflow_id"], states=("WAITING_FOR_APPROVAL", "FAILED", "COMPLETED"))
    assert wf["status"] == "WAITING_FOR_APPROVAL"
    results = orc.engine.get_results(credential=TOKEN, workflow_id=wf["workflow_id"])["results"]
    gaps, drafts = results["gap_identification"], results["ldra_draft"]
    assert gaps["agent_id"] == "A24-EVIDENCE-GAP-IDENTIFICATION" and gaps["artifacts"]["recommendation_ids"]
    assert {f["kind"] for f in gaps["findings"]} >= {"EVIDENCE_GAP_TIMELINE_SOURCE_COVERAGE_GAP",
                                                     "LEGAL_REQUEST_RECOMMENDATION", "UNRESOLVED_ENTITY_IDENTITY"}
    made = drafts["artifacts"]["drafts"]
    assert len(made) == len(gaps["artifacts"]["recommendation_ids"]) and all(d["status"] == "DRAFT" for d in made)
    assert all(d["system"] == "TRINETRA_LDRA" for d in made)
    approval = next(a for a in orc.approvals.list(credential=TOKEN, case_id=CASE, status="PENDING")["items"]
                    if a["kind"] == "LEGAL_DATA_REQUEST")
    orc.engine.decide_approval(credential=LEGAL, approval_id=approval["approval_id"], decision="APPROVED",
                               comment="Drafts may proceed to individual legal review.")
    done = wait(orc.engine, wf["workflow_id"])
    assert done["status"] == "COMPLETED"
    # the workflow checkpoint does not approve the requests themselves
    assert {r["status"] for r in orc.ldra.list(credential=TOKEN, case_id=CASE)} == {"DRAFT"}
    ctx = orc.context.get(credential=TOKEN, case_id=CASE)["context"]
    assert ctx["evidence_gaps"] and len(ctx["legal_requests"]) == len(made)
    assert ctx["request_recommendations"] == gaps["artifacts"]["recommendation_ids"]
    kinds = [r["event_type"] for r in h.repo.connection.execute(
        "SELECT event_type FROM trinetra_events WHERE workflow_id=?", (wf["workflow_id"],))]
    assert "EVIDENCE_GAP_IDENTIFIED" in kinds and "LEGAL_REQUEST_DRAFTED" in kinds


# --------------------------------------------------------------------------- M10.11 API
def test_api_routes(world):
    h, orc, _ = world
    client = TestClient(create_app(engine=h.engine, orchestration=orc))
    auth = lambda t: {"Authorization": f"Bearer {t}"}   # noqa: E731
    base = f"/api/trinetra/v1/cases/{CASE}/ldra"
    assert client.get(f"{base}/gaps").status_code == 401
    assert client.post(f"{base}/gap-analysis", headers=auth(TOKEN)).status_code == 201
    recs = client.get(f"{base}/recommendations?status=DRAFTABLE", headers=auth(TOKEN)).json()
    assert recs["total"] > 0 and client.get(f"{base}/questions", headers=auth(LEGAL)).status_code == 200
    assert client.post("/api/trinetra/v1/ldra/templates", headers=auth(TOKEN),
                       json={"template_id": "SYNTHETIC-TEST", "content": TEST_TEMPLATE}).status_code == 403
    assert client.post("/api/trinetra/v1/ldra/templates", headers=auth(ADMIN),
                       json={"template_id": "SYNTHETIC-TEST", "content": TEST_TEMPLATE}).status_code == 201
    assert client.post("/api/trinetra/v1/ldra/templates/SYNTHETIC-TEST/versions/1/review", headers=auth(LEGAL),
                       json={"decision": "LEGALLY_REVIEWED", "reference": "SYN-1"}).status_code == 201
    rec = next(r for r in recs["items"] if r["objective"] == "COMPLETE_SOURCE_COVERAGE")
    made = client.post(f"{base}/requests", headers=auth(TOKEN),
                       json={"recommendation_ids": [rec["recommendation_id"]], "template_id": "SYNTHETIC-TEST"})
    assert made.status_code == 201
    rid = made.json()["request_id"]
    path = f"{base}/requests/{rid}"
    assert client.post(f"{path}/submit", headers=auth(TOKEN), json={}).status_code == 422   # no recipient
    assert client.patch(path, headers=auth(TOKEN), json={"changes": {"recipient": RECIPIENT},
                                                         "expected_version": 1}).status_code == 200
    assert client.post(f"{path}/validate", headers=auth(TOKEN), json={}).json()["valid"]
    assert client.post(f"{path}/submit", headers=auth(TOKEN), json={}).json()["status"] == "UNDER_REVIEW"
    assert client.post(f"{path}/comments", headers=auth(LEGAL), json={"text": "Checking scope."}).status_code == 201
    assert client.post(f"{path}/review", headers=auth(TOKEN), json={
        "decision": "APPROVE", "comment": "self approval", "authorization": TEST_AUTHORIZATION}).status_code == 403
    ok = client.post(f"{path}/review", headers=auth(LEGAL), json={
        "decision": "APPROVE", "comment": "Proportionate and specific.", "authorization": TEST_AUTHORIZATION})
    assert ok.status_code == 200 and ok.json()["status"] == "APPROVED"
    pdf = client.get(f"{path}/export?format=pdf", headers=auth(TOKEN))
    assert pdf.headers["X-Document-State"] == "APPROVED" and pdf.content.startswith(b"%PDF")
    assert pdf.headers["content-type"] == "application/pdf" and "approved.pdf" in pdf.headers["content-disposition"]
    assert client.post(f"{path}/issued-manually", headers=auth(SUP), json={
        "method": "IN_PERSON", "issued_at": datetime.now(timezone.utc).isoformat(),
        "external_reference": "SYN-HAND-DELIVERY-1"}).json()["status"] == "ISSUED_MANUALLY"
    name, raw = response_for(made.json()["content"], out_of_scope=False)
    resp = client.post(f"{path}/responses?source_name={name}&trigger_analysis=false", headers=auth(TOKEN),
                       content=raw)
    assert resp.status_code == 201 and resp.json()["scope"]["out_of_scope"] == 0
    assert resp.json()["incremental_workflow_id"] is None
    assert len(client.get(f"{path}/responses", headers=auth(TOKEN)).json()) == 1
    hist = client.get(f"{path}/history", headers=auth(LEGAL)).json()
    assert hist["chain"]["valid"] and hist["entries"][-1]["action"] == "RESPONSE_IMPORTED"
    assert client.post(f"{path}/close", headers=auth(TOKEN), json={"reason": "Done and analysed."}).json()[
        "status"] == "CLOSED"
    assert len(client.get(f"{path}/versions", headers=auth(TOKEN)).json()) == 2
    assert client.get(f"{base}/requests?status=CLOSED", headers=auth(TOKEN)).json()[0]["request_id"] == rid
    assert client.get(f"/api/trinetra/v1/cases/{OTHER_CASE}/ldra/requests", headers=auth(TOKEN)).status_code == 403
    assert not any("send" in r.path or "dispatch" in r.path for r in client.app.routes if "/ldra" in r.path)
