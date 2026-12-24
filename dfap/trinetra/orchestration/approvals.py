"""Human-in-the-loop approval checkpoints for consequential decisions.

An approval request binds the exact subject (its SHA-256) that a person is
asked to decide. Decisions are final and append-only, recorded in the
tamper-evident LDRM audit journal, and may only be made by an authenticated
human with case access. Legal requests, sensitive exports and final reports
additionally need a designated approver who did not start the workflow
(separation of duties). Agents can *request* approvals; they can never decide
them, issue legal requests or bypass a checkpoint.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from dfap.trinetra.access import READ
from dfap.trinetra.errors import AuthorizationDenied, NotFound, SourceConflict, ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.orchestration.contracts import DESIGNATED_APPROVAL, ApprovalKind


def _now():
    return datetime.now(timezone.utc)


class ApprovalService:
    def __init__(self, repository, guard, audit, ttl_hours: int = 72):
        self.repository, self.guard, self.audit, self.ttl_hours = repository, guard, audit, ttl_hours
        self._actions = []   # (approval, decision, credential) -> result; inside the decision transaction
        self._decided = []   # (approval_after_decision) -> None; after commit (e.g. resume a workflow)

    def on_action(self, callback):
        """Register an action executed as part of a decision (it runs with the decider's credential)."""
        self._actions.append(callback)

    def on_decided(self, callback):
        self._decided.append(callback)

    def _db(self):
        return self.repository.connection

    # ------------------------------------------------------------ requests (orchestrator)
    def request(self, *, case_id: str, kind: ApprovalKind, subject: dict, reason: str, requested_by: str,
                workflow_id: str | None = None, task_id: str | None = None, blocking: bool = True,
                evidence_refs: list | None = None, ttl_hours: int | None = None) -> tuple[dict, bool]:
        kind = ApprovalKind(kind)
        subject_json = canonical_json(subject)
        digest = sha256_text(subject_json)
        now = _now()
        with self.repository.transaction():
            existing = self._db().execute(
                "SELECT approval_id FROM trinetra_approvals WHERE case_id=? AND kind=? AND subject_sha256=? AND "
                "task_id IS ?", (case_id, kind.value, digest, task_id)).fetchone()
            if existing:
                return self.get_internal(existing["approval_id"]), False
            approval_id = f"APR-{uuid.uuid4().hex[:16].upper()}"
            expires = now + timedelta(hours=ttl_hours or self.ttl_hours)
            self._db().execute("INSERT INTO trinetra_approvals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               (approval_id, case_id, workflow_id, task_id, kind.value, int(blocking), subject_json,
                                digest, reason[:2000], canonical_json(evidence_refs or []), requested_by,
                                now.isoformat(), expires.isoformat()))
            self.audit.log_event("APPROVAL_REQUESTED", "TRINETRAApproval", case_id, requested_by,
                                 {"approval_id": approval_id, "kind": kind.value, "subject_sha256": digest,
                                  "workflow_id": workflow_id, "task_id": task_id, "blocking": blocking})
        return self.get_internal(approval_id), True

    # ------------------------------------------------------------ reads
    def _render(self, row, decision) -> dict:
        status = decision["decision"] if decision else (
            "EXPIRED" if datetime.fromisoformat(row["expires_at"]) <= _now() else "PENDING")
        return {"approval_id": row["approval_id"], "case_id": row["case_id"], "workflow_id": row["workflow_id"],
                "task_id": row["task_id"], "kind": row["kind"], "blocking": bool(row["blocking"]),
                "subject": json.loads(row["subject"]), "subject_sha256": row["subject_sha256"],
                "reason": row["reason"], "evidence_refs": json.loads(row["evidence_refs"]),
                "requested_by": row["requested_by"], "requested_at": row["requested_at"],
                "expires_at": row["expires_at"], "status": status,
                "decision": dict(decision) if decision else None}

    def get_internal(self, approval_id: str) -> dict:
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_approvals WHERE approval_id=?", (approval_id,)).fetchone()
            if row is None:
                raise NotFound("Approval not found")
            decision = self._db().execute("SELECT * FROM trinetra_approval_decisions WHERE approval_id=?",
                                          (approval_id,)).fetchone()
        out = self._render(row, decision)
        if out["decision"] and out["decision"].get("action_result"):
            out["decision"]["action_result"] = json.loads(out["decision"]["action_result"])
        return out

    def _reviewer(self, credential: str, case_id: str):
        """Case members who investigate (VERIFY_EVIDENCE) or approve (AUTHORIZE_REQUEST) may see approvals."""
        user = self.guard.authenticate(credential)
        for permission in (READ, "AUTHORIZE_REQUEST"):
            try:
                return self.guard.policy.require(user.user_id, permission, case_id=case_id)
            except PermissionError:
                continue
        return self.guard.require_principal(user.user_id, case_id, READ)  # audits the denial and raises

    def get(self, *, credential: str, approval_id: str) -> dict:
        approval = self.get_internal(approval_id)
        self._reviewer(credential, approval["case_id"])
        return approval

    def list(self, *, credential: str, case_id: str, status: str | None = None, offset: int = 0,
             limit: int = 50) -> dict:
        self._reviewer(credential, case_id)
        if status not in (None, "PENDING", "APPROVED", "REJECTED", "EXPIRED"):
            raise ValidationFailed("status must be PENDING, APPROVED, REJECTED or EXPIRED")
        with self.repository.lock:
            rows = self._db().execute("SELECT approval_id FROM trinetra_approvals WHERE case_id=? "
                                      "ORDER BY requested_at, approval_id", (case_id,)).fetchall()
        items = [self.get_internal(r["approval_id"]) for r in rows]
        if status:
            items = [a for a in items if a["status"] == status]
        return {"total": len(items), "offset": offset, "limit": limit, "items": items[offset:offset + limit]}

    # ------------------------------------------------------------ decisions (humans)
    def decide(self, *, credential: str, approval_id: str, decision: str, comment: str,
               expected_subject_sha256: str | None = None, workflow_initiator: str | None = None) -> dict:
        if decision not in {"APPROVED", "REJECTED"}:
            raise ValidationFailed("decision must be APPROVED or REJECTED")
        if not isinstance(comment, str) or not comment.strip() or len(comment) > 2000:
            raise ValidationFailed("A reviewer comment (1-2000 characters) is required")
        approval = self.get_internal(approval_id)
        user = self._reviewer(credential, approval["case_id"])
        if not getattr(user, "is_human", False):
            raise AuthorizationDenied("Human reviewer required")
        kind = ApprovalKind(approval["kind"])
        if kind in DESIGNATED_APPROVAL:
            try:
                approver = self.guard.require_principal(user.user_id, approval["case_id"], "AUTHORIZE_REQUEST")
            except AuthorizationDenied:
                raise AuthorizationDenied("A designated approver is required for this decision") from None
            if not getattr(approver, "designated_approver", False):
                raise AuthorizationDenied("A designated approver is required for this decision")
            if workflow_initiator and user.user_id == workflow_initiator:
                raise AuthorizationDenied("Separation of duties: the workflow initiator cannot approve it")
        if expected_subject_sha256 is not None and expected_subject_sha256 != approval["subject_sha256"]:
            raise SourceConflict("The approval subject differs from what the reviewer saw")
        if approval["status"] == "EXPIRED":
            raise SourceConflict("Approval request has expired")
        if approval["status"] != "PENDING":
            raise SourceConflict("Approval has already been decided")
        with self.repository.transaction():
            if self._db().execute("SELECT 1 FROM trinetra_approval_decisions WHERE approval_id=?",
                                  (approval_id,)).fetchone():
                raise SourceConflict("Approval has already been decided")
            action_result = None
            for action in self._actions:
                result = action(approval, decision, credential)
                if result is not None:
                    action_result = result
            self._db().execute("INSERT INTO trinetra_approval_decisions VALUES (?,?,?,?,?,?)",
                               (approval_id, decision, comment.strip(), user.user_id, _now().isoformat(),
                                canonical_json(action_result) if action_result is not None else None))
            self.audit.log_event("APPROVAL_DECIDED", "TRINETRAApproval", approval["case_id"], user.user_id,
                                 {"approval_id": approval_id, "kind": kind.value, "decision": decision,
                                  "subject_sha256": approval["subject_sha256"]})
        decided = self.get_internal(approval_id)
        for callback in self._decided:
            callback(decided)
        return decided
