"""Read models for the Investigation Command Centre (program Module 13).

Everything here is read from the stores the analysis modules already write: nothing is cached, estimated or
synthesized. Each per-case figure is computed only for cases the caller is assigned to, after the same
permission checks the module's own API applies; a section the caller may not see is reported as
``{"available": false, "reason": ...}`` instead of being guessed.
"""
from __future__ import annotations

import json
from collections import Counter

from dfap.trinetra.errors import AuthorizationDenied, NotFound
from dfap.trinetra.custody.log import mask

READ, VIEW, APPROVE = "VERIFY_EVIDENCE", "VIEW_REQUEST", "AUTHORIZE_REQUEST"


class CommandCentreService:
    def __init__(self, engine, *, cases, orchestration=None, admission=None):
        self.engine, self.guard, self.repository, self.audit = engine, engine.guard, engine.repository, engine.audit
        self.cases, self.orc, self.admission = cases, orchestration, admission

    def _db(self):
        return self.repository.connection

    def _can(self, user, case_id, permission) -> bool:
        try:
            self.guard.policy.require(user.user_id, permission, case_id=case_id)
            return True
        except PermissionError:
            return False

    # ------------------------------------------------------------------ identity
    def me(self, *, credential) -> dict:
        user = self.guard.authenticate(credential)
        from dfap.trinetra.reporting.redaction import allowed_policies
        return {"user_id": user.user_id, "username": getattr(user, "username", user.user_id), "role": user.role,
                "permissions": sorted(user.permissions), "is_human": bool(getattr(user, "is_human", False)),
                "designated_approver": bool(getattr(user, "designated_approver", False)),
                "can_create_cases": user.role in {"SUPERVISOR", "ADMIN"},
                "can_view_system_audit": "SYSTEM_AUDIT" in user.permissions,
                "report_redaction": list(allowed_policies(user)),
                "demo_mode": bool(getattr(self.engine.settings, "demo_mode", False))}

    # ------------------------------------------------------------------ cases
    def list_cases(self, *, credential) -> list[dict]:
        user = self.guard.authenticate(credential)
        return self.cases.visible_cases(user)

    def case(self, *, credential, case_id) -> dict:
        user = self.guard.authenticate(credential)
        if not self.cases.user_has_case_access(user.user_id, case_id):
            self.audit.log_security_violation("CASE_ACCESS_DENIED", user.user_id, {"case_id": case_id,
                                                                                   "target_id": case_id})
            raise AuthorizationDenied()
        out = self.cases.describe(case_id)
        out["notes"] = self.cases.notes(case_id)
        out["history"] = self.cases.history(case_id)
        out["permissions"] = {p: self._can(user, case_id, p) for p in (READ, VIEW, APPROVE, "INGEST_DATASET")}
        return out

    # ------------------------------------------------------------------ dashboard (M13.03)
    def overview(self, *, credential, limit_cases: int = 50) -> dict:
        user = self.guard.authenticate(credential)
        cases = self.cases.visible_cases(user)[:limit_cases]
        out, activity = [], []
        for c in cases:
            cid = c["case_id"]
            entry = {"case_id": cid, "case_number": c["case_number"], "title": c["title"], "status": c["status"]}
            if c["status"] != "ACTIVE":
                out.append({**entry, "available": False, "reason": "ARCHIVED"})
                continue
            if self._can(user, cid, READ):
                entry["evidence"] = self._evidence(cid)
                entry["workflows"] = self._workflows(cid)
                entry["review"] = self._review(cid)
                activity += self._activity(cid, 15)
            else:
                entry["evidence"] = entry["workflows"] = {"available": False, "reason": "NO_EVIDENCE_PERMISSION"}
                entry["review"] = self._review(cid, evidence=False)
            entry["ldra"] = self._ldra(cid) if self._can(user, cid, VIEW) else {"available": False}
            out.append(entry)
        activity.sort(key=lambda e: e["created_at"], reverse=True)
        agents = self.orc.catalog.list() if self.orc is not None else []
        return {"user": {"user_id": user.user_id, "role": user.role}, "cases": out,
                "totals": self._totals(out),
                "agents": [{"agent_id": a["agent_id"], "name": a["name"], "version": a["version"],
                            "state": a["status"]["state"], "capabilities": a["capabilities"],
                            "depends_on": a["depends_on"]} for a in agents if not a.get("test_only")],
                "recent_activity": activity[:30], "data_mode": "LIVE"}

    @staticmethod
    def _totals(cases) -> dict:
        t = Counter()
        for c in cases:
            t["cases"] += 1
            t["active_cases"] += c["status"] == "ACTIVE"
            ev = c.get("evidence") or {}
            if ev.get("available", True) and ev:
                t["evidence_items"] += ev.get("items", 0)
                t["records"] += ev.get("records", 0)
                t["integrity_failed"] += ev.get("integrity", {}).get("FAILED", 0)
                t["integrity_not_verified"] += ev.get("integrity", {}).get("NOT_YET_VERIFIED", 0)
            wf = c.get("workflows") or {}
            t["workflows_running"] += wf.get("running", 0) if wf.get("available", True) else 0
            rv = c.get("review") or {}
            t["awaiting_review"] += sum(v for k, v in rv.items() if isinstance(v, int))
            ld = c.get("ldra") or {}
            t["ldra_pending"] += ld.get("pending", 0) if ld.get("available", True) else 0
        return dict(t)

    def _evidence(self, cid) -> dict:
        db = self._db()
        with self.repository.lock:
            rows = db.execute("SELECT evidence_id, status, detected_domain FROM trinetra_evidence WHERE case_id=?",
                              (cid,)).fetchall()
            records = db.execute("SELECT COUNT(*) n FROM trinetra_records WHERE case_id=?", (cid,)).fetchone()["n"]
            quarantine = db.execute("SELECT COUNT(*) n FROM trinetra_quarantine WHERE case_id=?",
                                    (cid,)).fetchone()["n"]
            checks = {r["evidence_id"]: r["result"] for r in db.execute(
                "SELECT c.evidence_id, c.result FROM trinetra_integrity_checks c WHERE c.case_id=? AND c.checked_at="
                "(SELECT MAX(checked_at) FROM trinetra_integrity_checks d WHERE d.evidence_id=c.evidence_id)", (cid,))}
            jobs = Counter(r["status"] for r in db.execute(
                "SELECT j.status FROM trinetra_ingestion_jobs j JOIN trinetra_evidence e USING(evidence_id) "
                "WHERE e.case_id=?", (cid,)))
        integrity = Counter(checks.get(r["evidence_id"], "NOT_YET_VERIFIED") for r in rows)
        return {"items": len(rows), "records": records, "rows_quarantined": quarantine,
                "by_status": dict(Counter(r["status"] for r in rows)),
                "by_domain": dict(Counter(r["detected_domain"] for r in rows)),
                "integrity": dict(integrity), "jobs": dict(jobs)}

    def _workflows(self, cid) -> dict:
        with self.repository.lock:
            rows = [dict(r) for r in self._db().execute(
                "SELECT workflow_id, name, status, outcome, progress, created_at, updated_at, finished_at, requested_by "
                "FROM trinetra_workflows WHERE case_id=? ORDER BY created_at DESC LIMIT 5", (cid,))]
            running = self._db().execute("SELECT COUNT(*) n FROM trinetra_workflows WHERE case_id=? AND status IN "
                                         "('PENDING','RUNNING','WAITING_FOR_APPROVAL')", (cid,)).fetchone()["n"]
        return {"recent": rows, "running": running}

    def _review(self, cid, evidence=True) -> dict:
        db = self._db()
        out = {}
        with self.repository.lock:
            out["approvals_pending"] = db.execute(
                "SELECT COUNT(*) n FROM trinetra_approvals a WHERE case_id=? AND NOT EXISTS (SELECT 1 FROM "
                "trinetra_approval_decisions d WHERE d.approval_id=a.approval_id) AND expires_at > ?",
                (cid, _now())).fetchone()["n"]
            out["reports_in_review"] = db.execute(
                "SELECT COUNT(*) n FROM trinetra_reports WHERE case_id=? AND status IN ('DRAFT','UNDER_REVIEW',"
                "'REVISION_REQUESTED','APPROVED')", (cid,)).fetchone()["n"]
            out["admissions_pending"] = db.execute(
                "SELECT COUNT(*) n FROM trinetra_admission_requests WHERE case_id=? AND status='PENDING'",
                (cid,)).fetchone()["n"]
            if evidence:
                latest = db.execute("SELECT MAX(version) v FROM trinetra_anomaly_runs WHERE case_id=?",
                                    (cid,)).fetchone()["v"]
                if latest:
                    out["anomalies_unreviewed"] = db.execute(
                        "SELECT COUNT(*) n FROM trinetra_anomalies a WHERE case_id=? AND version=? AND NOT EXISTS ("
                        "SELECT 1 FROM trinetra_anomaly_reviews r WHERE r.case_id=a.case_id AND r.anomaly_id="
                        "a.anomaly_id)", (cid, latest)).fetchone()["n"]
                out["entity_reviews_open"] = db.execute(
                    "SELECT COUNT(*) n FROM trinetra_er_review_tasks WHERE case_id=? AND status='OPEN'",
                    (cid,)).fetchone()["n"]
        return out

    def _ldra(self, cid) -> dict:
        with self.repository.lock:
            by = dict(Counter(r["status"] for r in self._db().execute(
                "SELECT status FROM trinetra_ldra_requests WHERE case_id=?", (cid,))))
        pending = sum(by.get(s, 0) for s in ("DRAFT", "UNDER_REVIEW", "APPROVED"))
        return {"by_status": by, "pending": pending}

    def _activity(self, cid, limit) -> list[dict]:
        with self.repository.lock:
            rows = self._db().execute("SELECT seq, event_type, workflow_id, source_agent, created_at, payload FROM "
                                      "trinetra_events WHERE case_id=? ORDER BY seq DESC LIMIT ?",
                                      (cid, limit)).fetchall()
        out = []
        for r in rows:
            payload = json.loads(r["payload"]) if r["payload"] else {}
            out.append({"case_id": cid, "seq": r["seq"], "event_type": r["event_type"],
                        "workflow_id": r["workflow_id"], "source": r["source_agent"], "created_at": r["created_at"],
                        "summary": {k: v for k, v in payload.items() if isinstance(v, (int, float, str, bool))
                                    and k in {"step_id", "agent_id", "state", "status", "kind", "to_status",
                                              "decision", "evidence_checked", "integrity_failures", "findings",
                                              "progress", "report_number", "request_number"}}})
        return out

    # ------------------------------------------------------------------ agents (M13.11)
    def agent_board(self, *, credential, case_id) -> dict:
        self.guard.require(credential, case_id, READ)
        catalog = {a["agent_id"]: a for a in self.orc.catalog.list()} if self.orc else {}
        with self.repository.lock:
            wf = self._db().execute("SELECT * FROM trinetra_workflows WHERE case_id=? ORDER BY created_at DESC "
                                    "LIMIT 1", (case_id,)).fetchone()
            tasks = [dict(r) for r in self._db().execute(
                "SELECT * FROM trinetra_tasks WHERE workflow_id=? ORDER BY priority, created_at",
                (wf["workflow_id"],))] if wf else []
            results = {}
            for t in tasks:
                if t.get("result_id"):
                    r = self._db().execute("SELECT output FROM trinetra_task_results WHERE result_id=?",
                                           (t["result_id"],)).fetchone()
                    if r:
                        o = json.loads(r["output"])
                        results[t["task_id"]] = {"findings": len(o.get("findings", [])),
                                                 "errors": [e.get("message", "")[:300] for e in o.get("errors", [])],
                                                 "status": o.get("status")}
        from datetime import datetime
        board = []
        for t in tasks:
            dur = None
            if t.get("started_at") and t.get("finished_at"):
                dur = round((datetime.fromisoformat(t["finished_at"]) - datetime.fromisoformat(t["started_at"]))
                            .total_seconds(), 3)
            a = catalog.get(t.get("agent_id")) or {}
            board.append({"step_id": t["step_id"], "capability": t["capability"], "agent_id": t.get("agent_id"),
                          "agent_name": a.get("name"), "availability": (a.get("status") or {}).get("state"),
                          "state": t["state"], "reason": t.get("state_reason"), "progress": t.get("progress"),
                          "attempts": t.get("attempts"), "depends_on": json.loads(t["depends_on"]),
                          "duration_seconds": dur, **results.get(t["task_id"], {"findings": None, "errors": []})})
        return {"case_id": case_id, "workflow": dict(wf) if wf else None, "steps": board,
                "agents": [{"agent_id": a["agent_id"], "name": a["name"], "version": a["version"],
                            "state": a["status"]["state"], "depends_on": a["depends_on"],
                            "capabilities": a["capabilities"]} for a in catalog.values() if not a.get("test_only")]}

    # ------------------------------------------------------------------ audit (M13.14)
    def audit_log(self, *, credential, case_id=None, limit=200, offset=0) -> dict:
        user = self.guard.authenticate(credential)
        system = "SYSTEM_AUDIT" in user.permissions
        if case_id is None and not system:
            raise AuthorizationDenied("The system audit log requires SYSTEM_AUDIT")
        if case_id is not None and not system:
            # supervisors and legal reviewers who approve for the case may read its audit entries
            if not (getattr(user, "designated_approver", False) and self._can(user, case_id, APPROVE)):
                self.audit.log_security_violation("AUDIT_ACCESS_DENIED", user.user_id, {"case_id": case_id,
                                                                                        "target_id": case_id})
                raise AuthorizationDenied("Case audit entries require a designated approver of the case")
        if not 1 <= limit <= 500 or offset < 0:
            from dfap.trinetra.errors import ValidationFailed
            raise ValidationFailed("limit 1-500, offset >= 0")
        valid = self.audit.verify_integrity()
        with self.repository.lock:
            rows = self._db().execute("SELECT sequence, payload FROM audit ORDER BY sequence DESC").fetchall()
        items = []
        for r in rows:
            e = json.loads(r["payload"])
            meta = e.get("metadata") or {}
            if case_id is not None and case_id not in (e.get("entity_id"), meta.get("case_id")):
                continue
            items.append({"sequence": r["sequence"], "at": e.get("timestamp"), "action": e.get("action"),
                          "entity_type": e.get("entity_type"), "entity_id": e.get("entity_id"),
                          "actor": e.get("actor_id"), "security_alert": bool(e.get("is_security_alert")),
                          "metadata": mask(meta)})
        self.audit.log_event("AUDIT_LOG_VIEWED", "TRINETRAAudit", case_id or "SYSTEM", user.user_id,
                             {"case_id": case_id, "entries": len(items)})
        return {"integrity_valid": valid, "total": len(items), "offset": offset, "limit": limit,
                "items": items[offset:offset + limit]}

    def security_summary(self, *, credential, case_id) -> dict:
        user = self.guard.require(credential, case_id, READ)
        v = self.orc.verification if self.orc else None
        out = {"case_id": case_id}
        if v is not None:
            out["integrity"] = v.integrity_status_internal(case_id)
            out["custody"] = v.custody.verify(case_id)
        with self.repository.lock:
            out["workflow_history"] = [dict(r) for r in self._db().execute(
                "SELECT workflow_id, name, status, outcome, requested_by, created_at, finished_at FROM "
                "trinetra_workflows WHERE case_id=? ORDER BY created_at DESC LIMIT 50", (case_id,))]
        members = self.cases.members(case_id) if self.cases._row(case_id) else None
        out["access"] = {"members": members, "your_role": user.role,
                         "your_permissions": sorted(user.permissions)}
        return out


def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


__all__ = ["CommandCentreService", "NotFound"]
