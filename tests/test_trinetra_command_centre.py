"""Module 13 Investigation Command Centre backend: case management, interactive evidence admission, dashboard
read models, agent board, audit view, case-scoped real-time stream, an end-to-end investigation over the HTTP
API exactly as the GUI drives it, and a contract check that every API path the GUI calls exists.

All data is synthetic (dfap.trinetra.timeline.synthetic).
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
from dfap.ldrm_subsystem.integration.auth_adapter import MockAuthAdapter
from dfap.ldrm_subsystem.integration.case_adapter import MockCaseAdapter
from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
from dfap.trinetra.api import create_app
from dfap.trinetra.command.admission import AdmissionService
from dfap.trinetra.command.cases import CaseRegistry
from dfap.trinetra.command.service import CommandCentreService
from dfap.trinetra.config import TrinetraSettings
from dfap.trinetra.errors import AuthorizationDenied, NotFound, SourceConflict, ValidationFailed
from dfap.trinetra.evidence.engine import UniversalIngestionEngine
from dfap.trinetra.fusion.service import FusionService
from dfap.trinetra.orchestration import build_orchestration
from dfap.trinetra.resolution.service import EntityResolutionService
from dfap.trinetra.timeline.synthetic import generate

INV, INV2, LEGAL, SUP, ADMIN = "inv-token", "inv2-token", "legal-token", "sup-token", "admin-token"
KEY = b"synthetic-test-audit-key-only-0013"
FRONTEND = Path(__file__).resolve().parents[1] / "frontend" / "chandiger hackathon" / "dfap-prototype" / "frontend" / \
    "command-centre"


class World:
    def __init__(self, tmp_path):
        self.auth = MockAuthAdapter(tokens={INV: "inv-001", INV2: "inv-002", LEGAL: "legal-001", SUP: "sup-001",
                                            ADMIN: "admin-001"})
        self.repo = SQLiteRepository(tmp_path / "trinetra.sqlite")
        self.audit = JournalAuditAdapter(self.repo, key=KEY)
        self.cases = CaseRegistry(self.repo, base=MockCaseAdapter(), auth=self.auth, audit=self.audit)
        self.settings = TrinetraSettings(data_dir=tmp_path, database_path=tmp_path / "trinetra.sqlite",
                                         task_timeout_seconds=60.0)
        self.engine = UniversalIngestionEngine(auth=self.auth, cases=self.cases, repository=self.repo, audit=self.audit,
                                               grant_lookup=lambda g: None, settings=self.settings)
        fusion = FusionService(self.engine)
        er = EntityResolutionService(self.engine, registry=fusion.registry, fusion=fusion)
        self.orc = build_orchestration(ingestion=self.engine, fusion=fusion, resolution=er, settings=self.settings)
        self.admission = AdmissionService(self.engine)
        self.cmd = CommandCentreService(self.engine, cases=self.cases, orchestration=self.orc, admission=self.admission)
        from dfap.trinetra.assistant import AssistantService   # Module 14 chat panel routes
        self.assistant = AssistantService(self.engine, self.orc, resolution=er, settings=self.settings)
        from dfap.trinetra.security.service import SecurityService   # Module 15 sign-in routes used by the GUI
        self.security = SecurityService(self.engine, orchestration=self.orc, assistant=self.assistant)
        self.app = create_app(engine=self.engine, fusion=fusion, resolution=er, orchestration=self.orc, command=self.cmd,
                              assistant=self.assistant, security=self.security)
        self.client = TestClient(self.app)

    def user(self, token):
        return self.engine.guard.authenticate(token)

    def close(self):
        self.orc.close()
        self.engine.shutdown()


@pytest.fixture
def w(tmp_path):
    world = World(tmp_path)
    yield world
    world.close()


def H(token):
    return {"Authorization": f"Bearer {token}"}


def _new_case(w, members=(("inv-002", "INVESTIGATOR"), ("legal-001", "LEGAL_REVIEWER"))):
    c = w.cases.create(w.user(SUP), case_number=f"SYN-{time.time_ns() % 10**8}", title="Synthetic command centre case",
                       lead_user="inv-001", objectives=["Map the synthetic contacts."])
    for u, r in members:
        w.cases.assign(w.user(SUP), c["case_id"], user_id=u, case_role=r)
    return c["case_id"]


def _admit_all(w, case_id):
    files, _ = generate()
    jobs = []
    for name, (raw, opts) in files.items():
        opts = dict(opts)
        r = w.admission.request(credential=INV, case_id=case_id, source_name=name, raw=raw, evidence_basis="SYNTHETIC",
                                authority_reference="SYNTHETIC-TEST", declared_domain=opts.pop("declared_domain", None),
                                options=opts)
        w.admission.decide(credential=LEGAL, case_id=case_id, request_id=r["request_id"], decision="APPROVE",
                           note="Synthetic test data admitted.")
        jobs.append(w.admission.ingest(credential=INV, case_id=case_id, request_id=r["request_id"])["job"]["job_id"])
    end = time.time() + 60
    while time.time() < end:
        states = {w.engine.get_job(credential=INV, case_id=case_id, job_id=j)["status"] for j in jobs}
        if states <= {"COMPLETED", "COMPLETED_WITH_REJECTIONS"}:
            return files
        time.sleep(0.05)
    raise AssertionError(f"ingestion did not finish: {states}")


def _wait(w, workflow_id, states=("COMPLETED", "FAILED", "BLOCKED", "CANCELLED", "WAITING_FOR_APPROVAL")):
    end = time.time() + 120
    while time.time() < end:
        wf = w.orc.engine.get_workflow(credential=INV, workflow_id=workflow_id)
        if wf["status"] in states:
            return wf
        time.sleep(0.05)
    raise AssertionError("workflow did not settle")


# --------------------------------------------------------------------------- M13.04 cases
def test_case_management_assignments_archival_and_history(w):
    with pytest.raises(AuthorizationDenied):   # investigators do not create cases
        w.cases.create(w.user(INV), case_number="SYN-1", title="Not allowed")
    with pytest.raises(ValidationFailed):
        w.cases.create(w.user(SUP), case_number="x", title="Bad number")
    cid = _new_case(w)
    with pytest.raises(SourceConflict):
        w.cases.create(w.user(SUP), case_number=w.cases.describe(cid)["case_number"], title="Duplicate number")
    c = w.cmd.case(credential=INV, case_id=cid)
    assert c["managed_by"] == "TRINETRA" and c["lead_user"] == "inv-001" and c["status"] == "ACTIVE"
    assert {m["user_id"] for m in c["members"]} == {"inv-001", "sup-001", "inv-002", "legal-001"}
    assert c["notes"][0]["kind"] == "OBJECTIVE" and c["permissions"]["VERIFY_EVIDENCE"]
    # assignment decides access; the role still decides permissions (legal has no evidence permission)
    assert w.engine.list_evidence(credential=INV2, case_id=cid) == []
    with pytest.raises(AuthorizationDenied):
        w.engine.list_evidence(credential=LEGAL, case_id=cid)
    with pytest.raises(AuthorizationDenied):   # admin-001 is not assigned to this case
        w.engine.list_evidence(credential=ADMIN, case_id=cid)
    with pytest.raises(AuthorizationDenied):   # an investigator member cannot manage assignments
        w.cases.assign(w.user(INV2), cid, user_id="admin-001", case_role="OBSERVER")
    with pytest.raises(ValidationFailed):
        w.cases.assign(w.user(SUP), cid, user_id="nobody-999", case_role="OBSERVER")
    w.cases.unassign(w.user(SUP), cid, user_id="inv-002")
    with pytest.raises(AuthorizationDenied):
        w.engine.list_evidence(credential=INV2, case_id=cid)
    with pytest.raises(SourceConflict):
        w.cases.unassign(w.user(SUP), cid, user_id="inv-001")   # the lead stays until reassigned
    w.cases.add_note(w.user(INV), cid, kind="NOTE", text="Handset seized on 2026-11-02.")
    # archival freezes the case; it can be reopened
    w.cases.set_status(w.user(INV), cid, status="ARCHIVED", reason="Investigation closed.")   # the lead may archive
    with pytest.raises(AuthorizationDenied):
        w.engine.list_evidence(credential=INV, case_id=cid)
    with pytest.raises(SourceConflict):
        w.cases.add_note(w.user(INV), cid, kind="NOTE", text="late note")
    assert any(x["case_id"] == cid and x["status"] == "ARCHIVED" for x in w.cmd.list_cases(credential=INV))
    w.cases.set_status(w.user(SUP), cid, status="ACTIVE", reason="New evidence arrived.")
    assert w.engine.list_evidence(credential=INV, case_id=cid) == []
    hist = w.cases.history(cid)
    assert hist["valid"] and [e["action"] for e in hist["entries"]][-3:] == ["NOTE_ADDED", "ARCHIVED", "REOPENED"]
    # host-managed cases are listed too, but managed by the host
    listed = {x["case_id"]: x for x in w.cmd.list_cases(credential=INV)}
    assert listed["CASE-2026-001"]["managed_by"] == "HOST" and "CASE-2026-002" not in listed
    with pytest.raises(AuthorizationDenied):
        w.cases.assign(w.user(SUP), "CASE-2026-001", user_id="inv-002", case_role="OBSERVER")
    with pytest.raises(AuthorizationDenied):
        w.cmd.case(credential=INV2, case_id=cid)
    # append-only storage and tamper evidence
    db = w.repo.connection
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("DELETE FROM trinetra_case_assignments")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("DELETE FROM trinetra_cases")
    db.execute("DROP TRIGGER trg_trinetra_case_history_immutable")
    db.execute("UPDATE trinetra_case_history SET actor='someone-else' WHERE case_id=? AND seq=1", (cid,))
    assert w.cases.history(cid)["valid"] is False


# --------------------------------------------------------------------------- M13.05 admission
def test_evidence_admission_requires_a_designated_approver_bound_to_the_bytes(w):
    cid = _new_case(w, members=(("legal-001", "LEGAL_REVIEWER"),))
    raw = b"timestamp,caller_num,receiver_num,duration_sec\n2026-10-01 10:00:00,+15550100001,+15550100002,60\n"
    with pytest.raises(AuthorizationDenied):   # legal officers cannot upload evidence
        w.admission.request(credential=LEGAL, case_id=cid, source_name="cdr.csv", raw=raw, evidence_basis="SYNTHETIC",
                            authority_reference="SYN-1")
    with pytest.raises(ValidationFailed):
        w.admission.request(credential=INV, case_id=cid, source_name="cdr.csv", raw=raw, evidence_basis="REAL",
                            authority_reference="SYN-1")
    r = w.admission.request(credential=INV, case_id=cid, source_name="cdr.csv", raw=raw, evidence_basis="SYNTHETIC",
                            authority_reference="SYN-1", options={"source_timezone": "UTC"})
    assert r["status"] == "PENDING" and len(r["source_sha256"]) == 64
    with pytest.raises(SourceConflict):        # nothing is ingested before approval
        w.admission.ingest(credential=INV, case_id=cid, request_id=r["request_id"])
    with pytest.raises(AuthorizationDenied):   # investigators are not approvers
        w.admission.decide(credential=INV, case_id=cid, request_id=r["request_id"], decision="APPROVE", note="self")
    own = w.admission.request(credential=SUP, case_id=cid, source_name="sup.csv", raw=raw + b"x", evidence_basis="SYNTHETIC",
                              authority_reference="SYN-2")
    with pytest.raises(AuthorizationDenied):   # separation of duties for a supervisor's own upload
        w.admission.decide(credential=SUP, case_id=cid, request_id=own["request_id"], decision="APPROVE", note="mine")
    w.admission.decide(credential=LEGAL, case_id=cid, request_id=r["request_id"], decision="APPROVE", note="Admitted.")
    with pytest.raises(SourceConflict):
        w.admission.decide(credential=LEGAL, case_id=cid, request_id=r["request_id"], decision="REJECT", note="again")
    # the grant is bound to the exact bytes: swapping the held content is refused by the M02 engine
    db = w.repo.connection
    db.execute("UPDATE trinetra_admission_requests SET content=? WHERE request_id=?", (raw + b"tampered\n", r["request_id"]))
    with pytest.raises(AuthorizationDenied):
        w.admission.ingest(credential=INV, case_id=cid, request_id=r["request_id"])
    db.execute("UPDATE trinetra_admission_requests SET content=? WHERE request_id=?", (raw, r["request_id"]))
    out = w.admission.ingest(credential=INV, case_id=cid, request_id=r["request_id"])
    assert out["status"] == "INGESTED" and out["evidence_id"] and out["job"]["job_id"]
    with pytest.raises(SourceConflict):        # single use
        w.admission.ingest(credential=INV, case_id=cid, request_id=r["request_id"])
    rej = w.admission.request(credential=INV, case_id=cid, source_name="other.csv", raw=raw + b"y", evidence_basis="SYNTHETIC",
                              authority_reference="SYN-3")
    w.admission.decide(credential=LEGAL, case_id=cid, request_id=rej["request_id"], decision="REJECT", note="Out of scope.")
    with pytest.raises(SourceConflict):
        w.admission.ingest(credential=INV, case_id=cid, request_id=rej["request_id"])
    held = db.execute("SELECT request_id, content IS NULL AS empty FROM trinetra_admission_requests").fetchall()
    assert {x["request_id"]: bool(x["empty"]) for x in held}[rej["request_id"]] and \
        {x["request_id"]: bool(x["empty"]) for x in held}[r["request_id"]]   # held bytes released
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("UPDATE trinetra_admission_requests SET status='PENDING' WHERE request_id=?", (rej["request_id"],))
    statuses = {x["status"] for x in w.admission.list(credential=LEGAL, case_id=cid)}
    assert statuses == {"INGESTED", "PENDING", "REJECTED"}
    with pytest.raises(AuthorizationDenied):
        w.admission.list(credential=INV2, case_id=cid)


# --------------------------------------------------------------------------- M13.03 dashboard, M13.11, M13.14
def test_dashboard_agent_board_and_audit_read_real_data(w):
    cid = _new_case(w)
    _admit_all(w, cid)
    wf = _wait(w, w.orc.engine.create_workflow(credential=INV, request={
        "case_id": cid, "workflow": "STANDARD_INVESTIGATION", "objective": "command centre test"})["workflow_id"])
    assert wf["status"] == "WAITING_FOR_APPROVAL"
    o = w.cmd.overview(credential=INV)
    case = next(c for c in o["cases"] if c["case_id"] == cid)
    db = w.repo.connection
    assert case["evidence"]["items"] == db.execute("SELECT COUNT(*) FROM trinetra_evidence WHERE case_id=?", (cid,)).fetchone()[0] == 5
    assert case["evidence"]["records"] == db.execute("SELECT COUNT(*) FROM trinetra_records WHERE case_id=?", (cid,)).fetchone()[0]
    assert case["evidence"]["integrity"] == {"VERIFIED": 5}
    assert case["workflows"]["running"] == 1 and case["review"]["reports_in_review"] == 1
    assert case["review"]["approvals_pending"] >= 1 and case["ldra"] == {"by_status": {}, "pending": 0}
    assert o["totals"]["evidence_items"] >= 5 and o["data_mode"] == "LIVE"
    assert any(a["agent_id"] == "A23-FORENSIC-REPORTING" and a["state"] == "AVAILABLE" for a in o["agents"])
    assert o["recent_activity"] and all(e["case_id"] in {cid, "CASE-2026-001"} for e in o["recent_activity"])
    # legal officers see review and LDRA figures but not evidence figures
    legal = next(c for c in w.cmd.overview(credential=LEGAL)["cases"] if c["case_id"] == cid)
    assert legal["evidence"]["available"] is False and "reports_in_review" in legal["review"]
    board = w.cmd.agent_board(credential=INV, case_id=cid)
    steps = {s["step_id"]: s for s in board["steps"]}
    assert steps["forensic_reporting"]["state"] == "WAITING_FOR_APPROVAL" and steps["fusion" if "fusion" in steps else "footprint_fusion"]["findings"] > 0
    assert all(s["duration_seconds"] is not None for s in board["steps"] if s["state"] == "COMPLETED" and s["agent_id"])
    with pytest.raises(AuthorizationDenied):
        w.cmd.agent_board(credential=LEGAL, case_id=cid)
    # audit: system auditors see everything, designated approvers of the case see the case, others nothing
    assert w.cmd.audit_log(credential=ADMIN)["integrity_valid"]
    case_log = w.cmd.audit_log(credential=LEGAL, case_id=cid)
    assert case_log["integrity_valid"] and case_log["total"] > 10
    assert all(cid in (e["entity_id"], e["metadata"].get("case_id")) for e in case_log["items"])
    with pytest.raises(AuthorizationDenied):
        w.cmd.audit_log(credential=INV, case_id=cid)
    with pytest.raises(AuthorizationDenied):
        w.cmd.audit_log(credential=LEGAL)
    sec = w.cmd.security_summary(credential=INV, case_id=cid)
    assert sec["custody"]["valid"] and len(sec["integrity"]) == 5 and sec["access"]["members"]["inv-001"] == "LEAD"


# --------------------------------------------------------------------------- M13.15 real-time, M13.20 end to end
def test_end_to_end_investigation_through_the_api_with_case_scoped_stream(w):
    c, files = w.client, generate()[0]
    created = c.post("/api/trinetra/v1/cases", headers=H(SUP), json={"case_number": "SYN-E2E-1", "title": "Synthetic end-to-end",
                                                                     "lead_user": "inv-001", "objectives": ["Map the contacts."]})
    assert created.status_code == 201
    cid = created.json()["case_id"]
    assert c.post(f"/api/trinetra/v1/cases/{cid}/members", headers=H(SUP), json={"user_id": "legal-001",
                                                                                 "case_role": "LEGAL_REVIEWER"}).status_code == 200
    assert c.post("/api/trinetra/v1/cases", headers=H(INV), json={"case_number": "X-1", "title": "nope"}).status_code == 403
    B = f"/api/trinetra/v1/cases/{cid}"
    # real-time: the stream authenticates and is scoped to the case
    with c.websocket_connect(f"{B}/stream") as ws:
        ws.send_json({"type": "auth", "token": INV, "after": 0})
        assert ws.receive_json()["type"] == "subscribed"
    with c.websocket_connect(f"{B}/stream") as ws:   # not a member of this case
        ws.send_json({"type": "auth", "token": INV2, "after": 0})
        assert ws.receive_json() == {"type": "error", "error": "ACCESS_DENIED"}
    for name, (raw, opts) in files.items():
        q = {"source_name": name, "evidence_basis": "SYNTHETIC", "authority_reference": "SYN-E2E",
             "source_timezone": opts.get("source_timezone")}
        r = c.post(f"{B}/admissions", headers={**H(INV), "Content-Type": "text/csv"}, params={k: v for k, v in q.items() if v},
                   content=raw)
        assert r.status_code == 201, r.text
        rid = r.json()["request_id"]
        assert c.post(f"{B}/admissions/{rid}/decision", headers=H(LEGAL), json={"decision": "APPROVE",
                                                                                "note": "Admitted."}).status_code == 200
        assert c.post(f"{B}/admissions/{rid}/ingest", headers=H(INV)).status_code == 202
    end = time.time() + 60
    while len([e for e in c.get(f"{B}/evidence", headers=H(INV)).json() if e["status"] == "PROCESSED"]) < 5:
        assert time.time() < end
        time.sleep(0.1)
    wf = c.post("/api/trinetra/v1/workflows", headers=H(INV), json={"case_id": cid, "workflow": "STANDARD_INVESTIGATION",
                                                                    "objective": "GUI end-to-end"}).json()
    assert _wait(w, wf["workflow_id"])["status"] == "WAITING_FOR_APPROVAL"
    with c.websocket_connect(f"{B}/stream") as ws:   # resubscribing from seq 0 replays the case's events
        ws.send_json({"type": "auth", "token": INV, "after": 0})
        assert ws.receive_json()["type"] == "subscribed"
        kinds = {ws.receive_json()["event"]["event_type"] for _ in range(20)}
        assert "WORKFLOW_STARTED" in kinds
    board = c.get(f"{B}/agent-board", headers=H(INV)).json()
    assert {s["state"] for s in board["steps"]} >= {"COMPLETED", "WAITING_FOR_APPROVAL"}
    rep = c.get(f"{B}/reports", headers=H(INV)).json()[0]
    rid = rep["report_id"]
    assert c.post(f"{B}/reports/{rid}/investigator-review", headers=H(INV), json={"expected_version": 1,
                                                                                  "observations": ["Checked in the GUI."]}).status_code == 200
    assert c.post(f"{B}/reports/{rid}/submit", headers=H(INV), json={"expected_version": 2}).status_code == 200
    assert c.post(f"{B}/reports/{rid}/review", headers=H(LEGAL), json={"expected_version": 2, "decision": "APPROVE",
                                                                       "comment": "Approved."}).json()["status"] == "APPROVED"
    assert w.orc.engine.get_workflow(credential=INV, workflow_id=wf["workflow_id"])["status"] == "COMPLETED"
    pdf = c.get(f"{B}/reports/{rid}/export", headers=H(LEGAL), params={"format": "pdf"})
    assert pdf.status_code == 200 and pdf.headers["x-trinetra-redaction"] == "PARTIAL" and pdf.content.startswith(b"%PDF")
    o = c.get("/api/trinetra/v1/command-centre/overview", headers=H(INV)).json()
    mine = next(x for x in o["cases"] if x["case_id"] == cid)
    assert mine["evidence"]["items"] == 5 and mine["workflows"]["running"] == 0
    assert c.get("/api/trinetra/v1/me", headers=H(LEGAL)).json()["report_redaction"] == ["PARTIAL", "FULL"]
    assert c.get("/api/trinetra/v1/me").status_code == 401
    assert c.get(f"/api/trinetra/v1/cases/{cid}", headers=H(INV2)).status_code == 403
    audit = c.get("/api/trinetra/v1/audit", headers=H(LEGAL), params={"case_id": cid}).json()
    actions = {e["action"] for e in audit["items"]}
    assert {"EVIDENCE_ADMISSION_REQUESTED", "EVIDENCE_ADMISSION_DECIDED", "CASE_CREATED"} <= actions


# --------------------------------------------------------------------------- GUI contract and frontend security
def _frontend_calls():
    calls = set()
    for path in FRONTEND.joinpath("js").rglob("*.mjs"):
        src = path.read_text()
        for m in re.finditer(r"api\.(get|post|del|upload|download)\(\s*`([^`]+)`", src):
            calls.add((m.group(1), m.group(2)))
        for m in re.finditer(r"api\.(get|post|del|upload|download)\(\s*'([^']+)'", src):
            calls.add((m.group(1), m.group(2)))
        for m in re.finditer(r"download\(api,\s*`([^`]+)`", src):
            calls.add(("download", m.group(1)))
    return calls


def test_every_api_path_the_gui_calls_exists(w):
    routes = []
    for r in w.app.routes:
        methods = getattr(r, "methods", None) or {"WEBSOCKET"}
        pattern = re.sub(r"\{[^}]+\}", "[^/]+", r.path) + "$"
        routes.append((methods, re.compile(pattern)))
    calls = _frontend_calls()
    assert len(calls) > 60
    consts = {"B": None}
    missing = []
    for method, path in sorted(calls):
        # resolve page-level base constants: `${B}/x` where B = `/cases/${...}/section`
        concrete = path
        for _ in range(3):
            concrete = re.sub(r"\$\{B\}", "{B}", concrete)
        actions = ["approve", "reject"] if "approvals/" in concrete else ["cancel", "retry"]
        expanded = [concrete.replace("${action}", a) for a in actions] if "${action}" in concrete else [concrete]
        verb = {"get": "GET", "download": "GET", "post": "POST", "upload": "POST", "del": "DELETE"}[method]
        ok = True
        for one in expanded:   # every expansion of an action placeholder must exist
            one = re.sub(r"\$\{[^}]+\}", "X", one)
            candidates = [one.replace("{B}", base) for base in (
                "/cases/X", "/cases/X/graph", "/cases/X/behaviour", "/cases/X/anomalies", "/cases/X/timeline",
                "/cases/X/ldra", "/cases/X/reports", "/cases/X/assistant")] if "{B}" in one else [one]
            ok &= any(any(verb in m and rx.match("/api/trinetra/v1" + cand) for m, rx in routes) for cand in candidates)
        if not ok:
            missing.append((method, path))
    del consts
    assert missing == []


def test_frontend_has_no_unsafe_patterns():
    sources = {p.name: p.read_text() for p in FRONTEND.rglob("*") if p.suffix in {".mjs", ".html", ".css"}}
    def code(text):   # comments may name the patterns they forbid; only code is checked
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        return re.sub(r"(?<![:'\"`\w])//[^\n]*", "", text)
    joined = "\n".join(code(v) for v in sources.values())
    assert not re.search(r"\.(innerHTML|outerHTML)\b|insertAdjacentHTML", joined)
    assert not re.search(r"\beval\(|new Function|localStorage", joined)
    assert "document.write" not in joined
    assert not re.search(r"(synthetic-token|legal-token|sup-token|admin-token|Bearer [A-Za-z0-9])", joined)
    html = sources["index.html"]
    assert "<script>" not in html and "onclick=" not in html and 'type="module"' in html


def test_unknown_case_and_input_validation(w):
    with pytest.raises(NotFound):
        w.cases.describe("NOPE-0001")   # (the mock host adapter invents any CASE-* id)
    cid = _new_case(w)
    with pytest.raises(ValidationFailed):
        w.cases.add_note(w.user(INV), cid, kind="SECRET", text="x x x")
    with pytest.raises(ValidationFailed):
        w.cases.set_status(w.user(SUP), cid, status="DELETED", reason="no such status")
    r = w.client.post(f"/api/trinetra/v1/cases/{cid}/admissions", headers=H(INV),
                      params={"source_name": "../../etc/passwd", "evidence_basis": "SYNTHETIC",
                              "authority_reference": "SYN"}, content=b"a,b\n1,2\n")
    assert r.status_code == 422
    assert json.loads(w.client.get("/api/trinetra/v1/audit", headers=H(ADMIN), params={"limit": 0}).text)["error"]


def test_server_sent_events_fallback_is_case_scoped(w):
    """The HTTP event stream (used when no WebSocket is available) authenticates, scopes to one case and replays."""
    import threading
    cid = _new_case(w)
    w.cases.add_note(w.user(INV), cid, kind="NOTE", text="creates no event; a workflow does")
    wf = w.orc.engine.create_workflow(credential=INV, request={"case_id": cid, "workflow": "STANDARD_INVESTIGATION",
                                                               "objective": "sse test"})
    _wait(w, wf["workflow_id"])
    url = f"/api/trinetra/v1/cases/{cid}/events/live"
    assert w.client.get(url).status_code == 401
    assert w.client.get(url, headers=H(LEGAL)).status_code == 403          # no evidence permission
    assert w.client.get(url, headers=H(ADMIN)).status_code == 403          # not assigned to this case
    # Starlette's test client does not stream an endless response, so the app runs under a real uvicorn server
    import http.client
    import socket
    import uvicorn
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(w.app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        end = time.time() + 10
        while not server.started and time.time() < end:
            time.sleep(0.05)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        conn.request("GET", url + "?after=0", headers=H(INV))
        resp = conn.getresponse()
        assert resp.status == 200 and resp.getheader("content-type").startswith("text/event-stream")
        lines = []
        while sum(1 for x in lines if x == "event: event") < 2 or lines[-1] != "":   # this case has two events
            try:
                lines.append(resp.fp.readline().decode().rstrip("\n"))
            except TimeoutError:
                raise AssertionError(f"stream stalled after {lines!r}") from None
        conn.close()
    finally:
        server.should_exit = True
        thread.join(10)
    lines = [x.rstrip("\r") for x in lines]
    lines = [x for x in lines if x and not re.fullmatch(r"[0-9a-f]+", x)]   # drop HTTP chunk framing
    assert lines[0] == "event: subscribed" and any(x.startswith("id: ") for x in lines)
    first = json.loads(next(x for x in lines if x.startswith("data: {") and '"seq"' in x)[6:])
    assert first["case_id"] == cid and first["event_type"] == "WORKFLOW_STARTED"
    kinds = [json.loads(x[6:])["event_type"] for x in lines if x.startswith("data: {") and '"seq"' in x]
    assert kinds == ["WORKFLOW_STARTED", "WORKFLOW_COMPLETED"]
