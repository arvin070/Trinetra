"""Forensic Reporting service (program Module 12).

Lifecycle (M12.09)::

    DRAFT --investigator review--> DRAFT (new version) --submit--> UNDER_REVIEW
    UNDER_REVIEW --request revision--> REVISION_REQUESTED --investigator review--> DRAFT ...
    UNDER_REVIEW --approve--> APPROVED --finalize--> FINALIZED (immutable)
    APPROVED --request revision--> REVISION_REQUESTED (the approval no longer applies)

* Every version is immutable and hash-identified; every transition is in a hash-chained history.
* Submission needs an investigator review of the *current* version by a human investigator.
* Approval and finalization need a designated human approver with AUTHORIZE_REQUEST who neither generated,
  reviewed nor submitted the report (separation of duties). The approval is bound to the version's content
  hash. A report produced by the STANDARD_INVESTIGATION workflow is approved through that workflow's
  FINAL_REPORT checkpoint, so the workflow completes exactly when the report is approved.
* Finalization re-verifies the integrity of every cited evidence item (Module 11); a failure blocks it.
* Reads and exports are redacted by role (``redaction.ROLE_POLICIES``); every export is recorded and added
  to the case's chain of custody.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from dfap.trinetra.access import READ
from dfap.trinetra.db import apply_migrations
from dfap.trinetra.errors import (AuthorizationDenied, EvidenceIntegrityError, NotFound, SourceConflict,
                                  ValidationFailed)
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.log import get_logger
from dfap.trinetra.reporting import redaction as R
from dfap.trinetra.reporting import render
from dfap.trinetra.reporting.builder import ReportBuilder
from dfap.trinetra.reporting.model import DISPOSITIONS, GENESIS, LIMITS, REPORT_VERSION, TRANSITIONS, uid
from dfap.trinetra.reporting.templates import ReportTemplateStore

log = get_logger("trinetra.reporting")
VIEW = "VIEW_REQUEST"
APPROVE = "AUTHORIZE_REQUEST"
AGENT_ID = "A23-FORENSIC-REPORTING"


def _now():
    return datetime.now(timezone.utc).isoformat()


class ReportingService:
    def __init__(self, engine, verification, *, graph=None, behaviour=None, anomaly=None, timeline=None, ldra=None,
                 models=None, events=None, orchestrator=None):
        self.engine, self.guard, self.repository, self.audit = engine, engine.guard, engine.repository, engine.audit
        self.verification, self.graph, self.behaviour, self.anomaly = verification, graph, behaviour, anomaly
        self.timeline, self.ldra, self.models, self.events = timeline, ldra, models, events
        self.orchestrator = orchestrator
        apply_migrations(self.repository)
        self.templates = ReportTemplateStore(self.repository, self.guard, self.audit)

    def _db(self):
        return self.repository.connection

    # ------------------------------------------------------------------ helpers
    def case(self, case_id) -> dict:
        cases = self.guard.cases
        c = cases.get_case(case_id) if hasattr(cases, "get_case") else None
        return {k: getattr(c, k, None) for k in ("case_number", "title", "lead_investigator_id")}

    def _emit(self, case_id, payload, dedup):
        if self.events is None:
            return
        from dfap.trinetra.orchestration.events import Event, EventType
        try:
            self.events.publish(Event(event_type=EventType.REPORT_STATUS_CHANGED, case_id=case_id,
                                      source_agent=AGENT_ID, correlation_id=dedup[:128], payload=payload,
                                      dedup_key=dedup[:256]))
        except Exception:
            log.warning("report event rejected")

    def _row(self, report_id) -> dict:
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_reports WHERE report_id=?", (report_id,)).fetchone()
        if row is None:
            raise NotFound("Report not found")
        return dict(row)

    def _authorized(self, credential, report_id, permission=VIEW):
        row = self._row(report_id)
        user = self.guard.require(credential, row["case_id"], permission)
        return user, row

    def _version(self, report_id, version=None) -> dict:
        q, args = "SELECT * FROM trinetra_report_versions WHERE report_id=?", [report_id]
        if version is not None:
            q, args = q + " AND version=?", args + [version]
        with self.repository.lock:
            row = self._db().execute(q + " ORDER BY version DESC LIMIT 1", args).fetchone()
        if row is None:
            raise NotFound("Report version not found")
        if sha256_text(row["content"]) != row["content_sha256"]:
            raise EvidenceIntegrityError()
        return {**dict(row), "content": json.loads(row["content"])}

    def _history(self, report_id) -> list[dict]:
        with self.repository.lock:
            return [dict(r) for r in self._db().execute(
                "SELECT * FROM trinetra_report_history WHERE report_id=? ORDER BY seq", (report_id,)).fetchall()]

    @staticmethod
    def _entry(r):
        return {"report_id": r["report_id"], "seq": r["seq"], "case_id": r["case_id"], "at": r["at"],
                "actor": r["actor"], "action": r["action"], "from_status": r["from_status"],
                "to_status": r["to_status"], "report_version": r["report_version"],
                "payload": r["payload"] if isinstance(r["payload"], dict) else json.loads(r["payload"])}

    @staticmethod
    def _hash(prev, entry):
        return hashlib.sha256((prev + canonical_json(entry)).encode()).hexdigest()

    def _append(self, report, actor, action, to_status, version, payload):
        last = self._db().execute("SELECT seq, entry_hash FROM trinetra_report_history WHERE report_id=? ORDER BY seq "
                                  "DESC LIMIT 1", (report["report_id"],)).fetchone()
        seq, prev = (last["seq"] + 1, last["entry_hash"]) if last else (1, GENESIS)
        entry = {"report_id": report["report_id"], "seq": seq, "case_id": report["case_id"], "at": _now(),
                 "actor": actor, "action": action, "from_status": report.get("status"), "to_status": to_status,
                 "report_version": version, "payload": payload}
        self._db().execute("INSERT INTO trinetra_report_history VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                           (report["report_id"], seq, report["case_id"], entry["at"], actor, action,
                            entry["from_status"], to_status, version, canonical_json(payload), prev,
                            self._hash(prev, entry)))
        return seq

    def verify_history_internal(self, report_id) -> dict:
        prev, rows = GENESIS, self._history(report_id)
        for r in rows:
            if r["prev_hash"] != prev or self._hash(prev, self._entry(r)) != r["entry_hash"]:
                return {"valid": False, "entries": len(rows), "broken_at_seq": r["seq"]}
            prev = r["entry_hash"]
        return {"valid": True, "entries": len(rows), "head": prev}

    def _transition(self, report, to_status, actor, action, payload, *, new_content=None, reason=None):
        frm = report["status"]
        if frm is not None and to_status not in TRANSITIONS[frm]:
            raise SourceConflict(f"A report in {frm} cannot move to {to_status}")
        version = report["current_version"] + (1 if new_content is not None else 0) if frm else 1
        with self.repository.transaction():
            if frm is not None:
                cur = self._db().execute("SELECT status, current_version FROM trinetra_reports WHERE report_id=?",
                                         (report["report_id"],)).fetchone()
                if cur["status"] != frm or cur["current_version"] != report["current_version"]:
                    raise SourceConflict("The report changed; reload it")
            if new_content is not None:
                body = canonical_json(new_content)
                self._db().execute("INSERT INTO trinetra_report_versions VALUES (?,?,?,?,?,?,?)",
                                   (report["report_id"], version, _now(), actor, reason or action, body,
                                    sha256_text(body)))
                payload = {**payload, "content_sha256": sha256_text(body)}
            if frm is None:
                self._db().execute("INSERT INTO trinetra_reports VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                   (report["report_id"], report["case_id"], report["report_number"],
                                    report["report_type"], _now(), actor, report.get("workflow_id"),
                                    report.get("task_id"), to_status, version, _now()))
            else:
                self._db().execute("UPDATE trinetra_reports SET status=?, current_version=?, updated_at=? WHERE "
                                   "report_id=?", (to_status, version, _now(), report["report_id"]))
            seq = self._append(report, actor, action, to_status, version, payload)
        self.audit.log_event(f"REPORT_{action}", "TRINETRAReport", report["report_id"], actor,
                             {"case_id": report["case_id"], "from": frm, "to": to_status, "version": version})
        if frm != to_status:
            self._emit(report["case_id"], {"report_id": report["report_id"], "report_number": report["report_number"],
                                           "from_status": frm, "to_status": to_status, "report_version": version},
                       f"report:{report['report_id']}:{seq}")
        return version

    # ------------------------------------------------------------------ generation (M12.02-M12.06)
    def generate(self, *, credential, case_id, template_id=None, workflow_id=None, objectives=None,
                 use_model=False) -> dict:
        user = self.guard.require_human(credential, case_id, READ)
        return self.generate_for(user, case_id, template_id=template_id, workflow_id=workflow_id,
                                 objectives=objectives, use_model=use_model)

    def _objectives(self, objectives):
        if objectives is None:
            return []
        if not isinstance(objectives, list) or len(objectives) > 20 or not all(
                isinstance(o, str) and 3 <= len(o.strip()) <= 1000 for o in objectives):
            raise ValidationFailed("objectives: up to 20 strings of 3-1000 characters")
        return [o.strip() for o in objectives]

    def generate_for(self, user, case_id, *, template_id=None, workflow_id=None, task_id=None, objectives=None,
                     use_model=False, models=None) -> dict:
        self.guard.require_principal(user.user_id, case_id, READ)
        template = self.templates.usable(template_id or "TECHNICAL-DETAILED")
        objectives = self._objectives(objectives)
        if workflow_id:
            with self.repository.lock:
                wf = self._db().execute("SELECT case_id FROM trinetra_workflows WHERE workflow_id=?",
                                        (workflow_id,)).fetchone()
            if wf is None or wf["case_id"] != case_id:
                raise NotFound("Workflow not found in this case")
        with self.repository.lock:
            n = self._db().execute("SELECT COUNT(*) n FROM trinetra_reports WHERE case_id=?", (case_id,)).fetchone()["n"]
        report = {"report_id": uid("RPT", case_id, n + 1, task_id or "", _now()), "case_id": case_id,
                  "report_number": f"RPT-{case_id}-{n + 1:04d}", "report_type": template["content"]["report_type"],
                  "workflow_id": workflow_id, "task_id": task_id, "status": None, "current_version": 0}
        generated_by = user.user_id if task_id is None else f"{AGENT_ID} for {user.user_id}"
        content = self._build(user, report, 1, template, workflow_id=workflow_id, objectives=objectives,
                              investigator=None, use_model=use_model, models=models, generated_by=generated_by)
        self._transition(report, "DRAFT", user.user_id, "GENERATED",
                         {"template_id": template["template_id"], "template_version": template["version"],
                          "workflow_id": workflow_id, "task_id": task_id,
                          "narrative": content["narrative"].get("mode")}, new_content=content, reason="GENERATED")
        self.verification.custody.record(case_id, category="VERIFICATION", action="REPORT_GENERATED", actor=user.user_id,
                                         detail={"report_id": report["report_id"], "version": 1,
                                                 "citations": content["validation"]["citations"],
                                                 "custody_head": content["custody_head"]})
        return self.describe_internal(report["report_id"])

    def _build(self, user, report, version, template, *, workflow_id, objectives, investigator, use_model,
               models=None, generated_by=None) -> dict:
        meta = {"report_id": report["report_id"], "report_number": report["report_number"], "version": version,
                "generated_at": _now(), "generated_by": generated_by or user.user_id}
        b = ReportBuilder(self, report["case_id"], user=user, template=template, workflow_id=workflow_id,
                          objectives=objectives, investigator=investigator, models=models or self.models,
                          use_model=use_model, report_meta=meta)
        return b.build()

    def _rebuild(self, user, report, current, *, investigator, use_model=None, reason) -> dict:
        c = current["content"]
        template = self.templates.get(c["template"]["template_id"], c["template"]["version"])
        objectives = [s["text"] for sec in c["sections"] if sec["section_id"] == "objectives"
                      for s in sec["statements"] if not s["text"].startswith("No investigation objective")]
        mode = c["narrative"].get("mode", "DETERMINISTIC")
        use = (mode == "MODEL_VALIDATED") if use_model is None else use_model
        return self._build(user, report, report["current_version"] + 1, template, workflow_id=report["workflow_id"],
                           objectives=objectives, investigator=investigator,
                           use_model=use, generated_by=c["report"]["generated_by"])

    # ------------------------------------------------------------------ reads
    def describe_internal(self, report_id) -> dict:
        row = self._row(report_id)
        v = self._version(report_id, row["current_version"])
        return {**row, "content_sha256": v["content_sha256"], "validation": v["content"]["validation"],
                "narrative": v["content"]["narrative"].get("mode"),
                "template": {k: v["content"]["template"][k] for k in ("template_id", "version", "title")},
                "approval": self._approval(report_id), "checkpoint": self._checkpoint(row)}

    def _token_key(self) -> bytes:
        import hmac
        key = getattr(self.verification.custody, "_key", None)
        return hmac.new(key, b"trinetra-report-citation-v1", hashlib.sha256).digest() if key else b""

    def _redactor(self, user, case_id, requested, minimum=None):
        policy = R.choose_policy(user, requested, minimum)
        users = {}
        if policy == "FULL":
            for uid_ in {getattr(user, "user_id", None)}:
                users[uid_] = getattr(user, "role", "USER")
        sens = R.sensitive_values(self.repository, case_id) if policy != "NONE" else {}
        rows = R.row_hashes(self.repository, case_id) if policy != "NONE" else frozenset()
        return R.Redactor(policy, sens, token_key=self._token_key(), users=users, row_hashes=rows)

    def get(self, *, credential, report_id, version=None, redaction=None) -> dict:
        user, row = self._authorized(credential, report_id)
        v = self._version(report_id, version)
        red = self._redactor(user, row["case_id"], redaction)
        content = red.apply(v["content"])
        self.audit.log_event("REPORT_READ", "TRINETRAReport", report_id, user.user_id,
                             {"case_id": row["case_id"], "version": v["version"], "redaction": red.policy})
        return {**{k: row[k] for k in ("report_id", "case_id", "report_number", "report_type", "status",
                                       "current_version")},
                "version": v["version"], "content_sha256": v["content_sha256"], "redaction": red.summary(),
                "approval": self._approval(report_id), "content": content}

    def list(self, *, credential, case_id) -> list[dict]:
        self.guard.require(credential, case_id, VIEW)
        with self.repository.lock:
            ids = [r["report_id"] for r in self._db().execute(
                "SELECT report_id FROM trinetra_reports WHERE case_id=? ORDER BY created_at, report_id", (case_id,))]
        return [self.describe_internal(i) for i in ids]

    def versions(self, *, credential, report_id) -> list[dict]:
        self._authorized(credential, report_id)
        with self.repository.lock:
            rows = self._db().execute("SELECT version, created_at, created_by, reason, content_sha256 FROM "
                                      "trinetra_report_versions WHERE report_id=? ORDER BY version",
                                      (report_id,)).fetchall()
        return [dict(r) for r in rows]

    def history(self, *, credential, report_id) -> dict:
        self._authorized(credential, report_id)
        return {"entries": [self._entry(r) for r in self._history(report_id)],
                "integrity": self.verify_history_internal(report_id)}

    def _approval(self, report_id):
        for h in reversed(self._history(report_id)):
            if h["action"] == "APPROVED":
                p = json.loads(h["payload"])
                return {"approved_by": h["actor"], "approved_at": h["at"], "version": h["report_version"],
                        "content_sha256": p.get("content_sha256"), "via": p.get("via")}
            if h["to_status"] in {"REVISION_REQUESTED", "DRAFT"}:
                return None
        return None

    def _checkpoint(self, row):
        """The pending FINAL_REPORT approval of the workflow task that produced this report, if any."""
        if not row.get("task_id") or self.orchestrator is None:
            return None
        with self.repository.lock:
            rows = self._db().execute("SELECT approval_id FROM trinetra_approvals WHERE task_id=? AND kind='FINAL_REPORT'",
                                      (row["task_id"],)).fetchall()
        for r in rows:
            a = self.orchestrator.approvals.get_internal(r["approval_id"])
            if a["status"] == "PENDING" and (a["subject"].get("artifacts") or {}).get("report_id") == row["report_id"]:
                return {"approval_id": a["approval_id"], "status": a["status"], "expires_at": a["expires_at"]}
        return None

    # ------------------------------------------------------------------ human review (M12.09)
    def _expect(self, row, expected_version):
        if expected_version != row["current_version"]:
            raise SourceConflict("The report has a newer version; reload it")

    def _observations(self, user, case_id, observations):
        if observations is None:
            return []
        if not isinstance(observations, list) or len(observations) > LIMITS["observations"]:
            raise ValidationFailed(f"observations: a list of up to {LIMITS['observations']} items")
        out = []
        for o in observations:
            if isinstance(o, str):
                o = {"text": o}
            if not isinstance(o, dict) or set(o) - {"text", "evidence_refs"}:
                raise ValidationFailed("an observation is {text, evidence_refs?}")
            text = o.get("text")
            if not isinstance(text, str) or not 3 <= len(text.strip()) <= LIMITS["observation_chars"]:
                raise ValidationFailed(f"observation text: 3-{LIMITS['observation_chars']} characters")
            refs = o.get("evidence_refs") or []
            if not isinstance(refs, list) or len(refs) > 50:
                raise ValidationFailed("evidence_refs: up to 50 references")
            cache = {}
            clean = []
            for r in refs:
                if not isinstance(r, dict) or not isinstance(r.get("evidence_id"), str):
                    raise ValidationFailed("each evidence reference needs evidence_id")
                ref = {"case_id": case_id, "evidence_id": r["evidence_id"], "record_id": r.get("record_id")}
                check = self.verification._check_ref(case_id, ref, cache)
                if check["issues"]:
                    raise ValidationFailed(f"observation reference is not valid: {', '.join(check['issues'])}")
                clean.append(ref)
            out.append({"text": text.strip(), "evidence_refs": clean, "author": user.user_id, "at": _now()})
        return out

    def _dispositions(self, dispositions, content):
        if dispositions is None:
            return {}
        if not isinstance(dispositions, dict) or len(dispositions) > 5000:
            raise ValidationFailed("dispositions: an object of finding_id -> {disposition, reason}")
        known = {s.get("finding_id") for sec in content["sections"] for s in sec["statements"]} | {
            e.get("finding_id") for e in content.get("excluded_statements", [])}
        out = {}
        for fid, d in dispositions.items():
            if fid not in known:
                raise ValidationFailed(f"unknown finding id in dispositions: {fid}")
            if not isinstance(d, dict) or d.get("disposition") not in DISPOSITIONS or not isinstance(d.get("reason"), str) \
                    or not 3 <= len(d["reason"].strip()) <= 1000:
                raise ValidationFailed(f"disposition must be one of {list(DISPOSITIONS)} with a reason (3-1000 chars)")
            out[fid] = {"disposition": d["disposition"], "reason": d["reason"].strip()}
        return out

    def investigator_review(self, *, credential, report_id, expected_version, observations=None, dispositions=None,
                            note="") -> dict:
        """A human investigator reviews the current draft: observations, finding dispositions, a new version."""
        user, row = self._authorized(credential, report_id, READ)
        if not getattr(user, "is_human", False):
            raise AuthorizationDenied("Human investigator required")
        self._expect(row, expected_version)
        if row["status"] not in {"DRAFT", "REVISION_REQUESTED"}:
            raise SourceConflict(f"A report in {row['status']} cannot be revised")
        current = self._version(report_id)
        prev = current["content"].get("investigator") or {}
        obs = list(prev.get("observations", [])) + self._observations(user, row["case_id"], observations)
        if len(obs) > LIMITS["observations"]:
            raise ValidationFailed("too many observations")
        disp = {**prev.get("dispositions", {}), **self._dispositions(dispositions, current["content"])}
        investigator = {"observations": obs, "dispositions": disp, "reviewed_by": user.user_id,
                        "reviewed_at": _now(), "reviewed_version": row["current_version"] + 1,
                        "note": (note or "")[:2000]}
        content = self._rebuild(user, row, current, investigator=investigator, reason="INVESTIGATOR_REVIEW")
        self._transition(row, "DRAFT", user.user_id, "INVESTIGATOR_REVIEWED",
                         {"observations_added": len(obs) - len(prev.get("observations", [])),
                          "dispositions": len(disp), "note": (note or "")[:500]}, new_content=content,
                         reason="INVESTIGATOR_REVIEW")
        return self.describe_internal(report_id)

    def regenerate(self, *, credential, report_id, expected_version, use_model=None) -> dict:
        """Rebuild the draft from the current stored outputs (keeps investigator input; needs a new review)."""
        user, row = self._authorized(credential, report_id, READ)
        if not getattr(user, "is_human", False):
            raise AuthorizationDenied("Human investigator required")
        self._expect(row, expected_version)
        if row["status"] not in {"DRAFT", "REVISION_REQUESTED"}:
            raise SourceConflict(f"A report in {row['status']} cannot be regenerated")
        current = self._version(report_id)
        inv = dict(current["content"].get("investigator") or {"observations": [], "dispositions": {}})
        inv.pop("reviewed_version", None)
        content = self._rebuild(user, row, current, investigator=inv, use_model=use_model, reason="REGENERATED")
        self._transition(row, "DRAFT", user.user_id, "REGENERATED", {}, new_content=content, reason="REGENERATED")
        return self.describe_internal(report_id)

    def submit(self, *, credential, report_id, expected_version, note="") -> dict:
        user, row = self._authorized(credential, report_id, READ)
        if not getattr(user, "is_human", False):
            raise AuthorizationDenied("Human investigator required")
        self._expect(row, expected_version)
        content = self._version(report_id)["content"]
        inv = content.get("investigator") or {}
        if inv.get("reviewed_version") != row["current_version"]:
            raise SourceConflict("The current version has not had an investigator review")
        self._transition(row, "UNDER_REVIEW", user.user_id, "SUBMITTED", {"note": (note or "")[:500]})
        return self.describe_internal(report_id)

    def _actors(self, report_id, version):
        """Everyone who generated, revised, reviewed or submitted the given version."""
        out = set()
        for h in self._history(report_id):
            if h["action"] in {"GENERATED", "INVESTIGATOR_REVIEWED", "REGENERATED", "SUBMITTED"}:
                out.add(h["actor"])
        with self.repository.lock:
            for r in self._db().execute("SELECT created_by FROM trinetra_report_versions WHERE report_id=?",
                                        (report_id,)):
                out.add(r["created_by"])
        row = self._row(report_id)
        if row.get("workflow_id"):
            with self.repository.lock:
                wf = self._db().execute("SELECT requested_by FROM trinetra_workflows WHERE workflow_id=?",
                                        (row["workflow_id"],)).fetchone()
            if wf:
                out.add(wf["requested_by"])
        return out

    def _approver(self, credential, row):
        user = self.guard.require(credential, row["case_id"], APPROVE)
        if not (getattr(user, "is_human", False) and getattr(user, "designated_approver", False)):
            raise AuthorizationDenied("A designated human approver is required")
        if user.user_id in self._actors(row["report_id"], row["current_version"]):
            self.audit.log_security_violation("REPORT_SEPARATION_OF_DUTIES", user.user_id,
                                              {"case_id": row["case_id"], "target_id": row["report_id"]})
            raise AuthorizationDenied("Separation of duties: a report's author, reviewer or submitter cannot approve it")
        return user

    def review(self, *, credential, report_id, expected_version, decision, comment) -> dict:
        """Designated approver: REQUEST_REVISION or APPROVE the version under review."""
        row = self._row(report_id)
        user = self._approver(credential, row)
        self._expect(row, expected_version)
        if not isinstance(comment, str) or not 3 <= len(comment.strip()) <= 2000:
            raise ValidationFailed("A review comment (3-2000 characters) is required")
        if decision == "REQUEST_REVISION":
            if row["status"] not in {"UNDER_REVIEW", "APPROVED"}:
                raise SourceConflict(f"A report in {row['status']} cannot be sent back for revision")
            self._transition(row, "REVISION_REQUESTED", user.user_id, "REVISION_REQUESTED",
                             {"comment": comment.strip()})
            return self.describe_internal(report_id)
        if decision != "APPROVE":
            raise ValidationFailed("decision must be APPROVE or REQUEST_REVISION")
        if row["status"] != "UNDER_REVIEW":
            raise SourceConflict(f"A report in {row['status']} cannot be approved")
        cp = self._checkpoint(row)
        if cp is not None:   # the workflow's FINAL_REPORT checkpoint carries the decision (and resumes the workflow)
            self.orchestrator.decide_approval(credential=credential, approval_id=cp["approval_id"], decision="APPROVED",
                                              comment=comment.strip())
            return self.describe_internal(report_id)
        self._apply_approval(user, row, comment.strip(), via="REPORT_REVIEW")
        return self.describe_internal(report_id)

    def _apply_approval(self, user, row, comment, *, via):
        v = self._version(row["report_id"], row["current_version"])
        self._transition(row, "APPROVED", user.user_id, "APPROVED",
                         {"comment": comment, "content_sha256": v["content_sha256"], "via": via,
                          "role": getattr(user, "role", None)})
        return {"report_id": row["report_id"], "approved_version": row["current_version"],
                "content_sha256": v["content_sha256"]}

    def checkpoint_action(self, approval, decision, credential):
        """ApprovalService action: a FINAL_REPORT checkpoint decision is this report's review decision."""
        if approval["kind"] != "FINAL_REPORT":
            return None
        report_id = (approval["subject"].get("artifacts") or {}).get("report_id")
        if not report_id:
            return None
        row = self._row(report_id)
        user = self._approver(credential, row)
        if decision == "APPROVED":
            if row["status"] != "UNDER_REVIEW":
                raise SourceConflict("Submit the report for review (after an investigator review) before approving "
                                     "its workflow checkpoint")
            return self._apply_approval(user, row, f"approved through checkpoint {approval['approval_id']}",
                                        via=f"CHECKPOINT {approval['approval_id']}")
        if row["status"] in {"UNDER_REVIEW", "APPROVED"}:
            self._transition(row, "REVISION_REQUESTED", user.user_id, "REVISION_REQUESTED",
                             {"comment": f"checkpoint {approval['approval_id']} rejected"})
        return {"report_id": report_id, "status": self._row(report_id)["status"]}

    def finalize(self, *, credential, report_id, expected_version, comment) -> dict:
        row = self._row(report_id)
        user = self._approver(credential, row)
        self._expect(row, expected_version)
        if row["status"] != "APPROVED":
            raise SourceConflict("Only an approved report can be finalized")
        approval = self._approval(report_id)
        v = self._version(report_id, row["current_version"])
        if approval is None or approval["content_sha256"] != v["content_sha256"]:
            raise SourceConflict("The approval does not match this version")
        if not isinstance(comment, str) or not 3 <= len(comment.strip()) <= 2000:
            raise ValidationFailed("A finalization comment (3-2000 characters) is required")
        cited = sorted({c["evidence_id"] for c in v["content"]["citations"].values() if c.get("evidence_id")})
        check = self.verification.verify_for(user, row["case_id"], evidence_ids=cited) if cited else {"failed": 0}
        recheck = self._recheck(v["content"])
        if check["failed"] or recheck:
            self.audit.log_security_violation("REPORT_FINALIZATION_BLOCKED", user.user_id,
                                              {"case_id": row["case_id"], "target_id": report_id,
                                               "integrity_failures": check["failed"], "citation_problems": len(recheck)})
            raise EvidenceIntegrityError()
        self._transition(row, "FINALIZED", user.user_id, "FINALIZED",
                         {"comment": comment.strip(), "content_sha256": v["content_sha256"],
                          "evidence_reverified": len(cited)})
        self.verification.custody.record(row["case_id"], category="VERIFICATION", action="REPORT_FINALIZED",
                                         actor=user.user_id,
                                         detail={"report_id": report_id, "version": row["current_version"],
                                                 "content_sha256": v["content_sha256"], "evidence_reverified": len(cited)})
        return self.describe_internal(report_id)

    def _recheck(self, content) -> list[dict]:
        """Re-validate every stored citation against the store (row hashes) at finalization."""
        problems = []
        with self.repository.lock:
            for c in content["citations"].values():
                if not c.get("record_id"):
                    continue
                r = self._db().execute("SELECT row_sha256, evidence_id FROM trinetra_records WHERE case_id=? AND "
                                       "record_id=?", (content["case_id"], c["record_id"])).fetchone()
                if r is None or r["row_sha256"] != c["row_sha256"] or r["evidence_id"] != c["evidence_id"]:
                    problems.append({"citation_id": c["citation_id"], "record_id": c["record_id"]})
        return problems

    # ------------------------------------------------------------------ exports (M12.08, M12.10)
    def export(self, *, credential, report_id, fmt="json", version=None, redaction=None) -> dict:
        user, row = self._authorized(credential, report_id)
        if fmt not in render.EXPORTERS:
            raise ValidationFailed(f"format must be one of {sorted(render.EXPORTERS)}")
        v = self._version(report_id, version)
        content = v["content"]
        red = self._redactor(user, row["case_id"], redaction, content["template"]["options"].get("minimum_redaction"))
        from dfap.trinetra.custody import manifest as M
        manifest = M.build(self.verification, row["case_id"], user.user_id)
        history = [self._entry(h) for h in self._history(report_id) if h["report_version"] <= v["version"]]
        status = row["status"] if v["version"] == row["current_version"] else "SUPERSEDED_VERSION"
        approval = self._approval(report_id)
        if approval and approval["version"] != v["version"]:
            approval = None
        state_row = {**row, "status": status if status != "SUPERSEDED_VERSION" else "DRAFT"}
        doc = render.document(content=red.apply(content), report=red.apply(state_row),
                              version_row={"version": v["version"], "content_sha256": v["content_sha256"]},
                              history=red.apply(history), approval=red.apply(approval),
                              manifest=red.apply(manifest), redaction=red.summary())
        writer, media = render.EXPORTERS[fmt]
        data = writer(doc)
        sha = hashlib.sha256(data).hexdigest()
        export_id = uid("RPX", report_id, v["version"], fmt, red.policy, user.user_id, _now())
        with self.repository.transaction():
            self._db().execute("INSERT INTO trinetra_report_exports VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                               (export_id, report_id, row["case_id"], v["version"], _now(), user.user_id, fmt,
                                red.policy, doc["state"], doc["document_sha256"], sha))
            self.verification.custody.sync_locked()
            self.verification.custody._append(row["case_id"], category="EXPORT", action="REPORT_EXPORTED",
                                              actor=user.user_id,
                                              detail={"report_id": report_id, "version": v["version"], "format": fmt,
                                                      "redaction": red.policy, "state": doc["state"],
                                                      "file_sha256": sha, "manifest_sha256": manifest["manifest_sha256"]})
        self.audit.log_event("REPORT_EXPORTED", "TRINETRAReport", report_id, user.user_id,
                             {"case_id": row["case_id"], "format": fmt, "version": v["version"],
                              "redaction": red.policy, "file_sha256": sha})
        return {"content": data, "media_type": media, "format": fmt, "state": doc["state"], "version": v["version"],
                "redaction": red.policy, "document_sha256": doc["document_sha256"], "sha256": sha,
                "export_id": export_id,
                "filename": f"{row['report_number']}-v{v['version']}-{doc['state'].lower()}-{red.policy.lower()}.{fmt}"}

    def verify_citation(self, *, credential, report_id, citation_token=None, citation_id=None, version=None) -> dict:
        """Resolve a citation (or a redacted export's citation token) and re-check it against the store."""
        user, row = self._authorized(credential, report_id, READ)
        v = self._version(report_id, version)
        red = R.Redactor("FULL", {}, token_key=self._token_key())
        match = None
        for c in v["content"]["citations"].values():
            if (citation_id and c["citation_id"] == citation_id) or (
                    citation_token and red.token(c.get("record_id"), c.get("row_sha256")) == citation_token):
                match = c
                break
        if match is None:
            raise NotFound("Citation not found in this report version")
        check = self.verification._check_ref(row["case_id"], {"case_id": row["case_id"], **{
            k: match.get(k) for k in ("evidence_id", "record_id", "row_sha256")}}, {})
        return {"citation_id": match["citation_id"], "evidence_id": match["evidence_id"],
                "record_id": match["record_id"], "source_name": match["source_name"],
                "record_index": match["record_index"], "valid": not check["issues"], "issues": check["issues"],
                "integrity": check.get("integrity"),
                "meaning": "valid means the record exists in the case and is unchanged; not that it is true"}


__all__ = ["ReportingService", "REPORT_VERSION"]
