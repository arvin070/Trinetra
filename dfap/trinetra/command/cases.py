"""Case management for the Investigation Command Centre (program Module 13, M13.04).

``CaseRegistry`` is a ``CaseAdapter``: TRINETRA's access checks ask it whether a person may act on a case.
It stores TRINETRA-managed cases (metadata, assignments, objectives, notes, archival) in the case database
and delegates every other case to the host's adapter, so host-managed cases keep working unchanged.

* Only supervisors and administrators create cases. A case's lead, its assigned supervisors and
  administrators manage assignments and archive or reopen it.
* Assignments say who may work on a case; what a person may *do* still comes from their role's permissions
  (the host's identity adapter). Assigning someone never grants a permission their role does not have.
* An archived case is read-only for everyone: TRINETRA services require an active case for every
  evidence, analysis and review action, so archival freezes the case; it can be reopened.
* Objectives and notes are append-only; every change is in a hash-chained case history and the audit journal.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone

from dfap.ldrm_subsystem.integration.case_adapter import CaseAdapter, CaseContext
from dfap.trinetra.errors import AuthorizationDenied, NotFound, SourceConflict, ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json

GENESIS = "0" * 64
CASE_ROLES = ("LEAD", "INVESTIGATOR", "ANALYST", "LEGAL_REVIEWER", "SUPERVISOR", "OBSERVER")
MANAGER_ROLES = {"SUPERVISOR", "ADMIN"}
CASE_NUMBER = re.compile(r"[A-Za-z0-9][A-Za-z0-9/_.-]{1,63}\Z")


def _now():
    return datetime.now(timezone.utc).isoformat()


class CaseRegistry(CaseAdapter):
    def __init__(self, repository, base: CaseAdapter | None = None, *, auth=None, audit=None):
        self.repository, self.base, self.auth, self.audit = repository, base, auth, audit
        from dfap.trinetra.db import apply_migrations
        apply_migrations(repository)

    def _db(self):
        return self.repository.connection

    # ------------------------------------------------------------------ CaseAdapter
    def _row(self, case_id):
        with self.repository.lock:
            return self._db().execute("SELECT * FROM trinetra_cases WHERE case_id=?", (case_id,)).fetchone()

    def members(self, case_id) -> dict[str, str]:
        """user_id -> case role, from the append-only assignment log."""
        out = {}
        with self.repository.lock:
            for r in self._db().execute("SELECT user_id, action, case_role FROM trinetra_case_assignments WHERE "
                                        "case_id=? ORDER BY seq", (case_id,)):
                if r["action"] == "ASSIGN":
                    out[r["user_id"]] = r["case_role"]
                else:
                    out.pop(r["user_id"], None)
        return out

    def get_case(self, case_id):
        row = self._row(case_id)
        if row is None:
            return self.base.get_case(case_id) if self.base else None
        members = self.members(case_id)
        return CaseContext(case_id=row["case_id"], case_number=row["case_number"], title=row["title"],
                           is_active=row["status"] == "ACTIVE", lead_investigator_id=row["lead_user"],
                           assigned_members=sorted(members))

    def validate_case_active(self, case_id) -> bool:
        row = self._row(case_id)
        if row is None:
            return bool(self.base and self.base.validate_case_active(case_id))
        return row["status"] == "ACTIVE"

    def attach_request_to_case(self, case_id, request_id) -> None:
        if self._row(case_id) is None and self.base:
            self.base.attach_request_to_case(case_id, request_id)

    def user_has_case_access(self, user_id, case_id, required_permission="VIEW") -> bool:
        row = self._row(case_id)
        if row is None:
            return bool(self.base and self.base.user_has_case_access(user_id, case_id, required_permission))
        return user_id in self.members(case_id)

    # ------------------------------------------------------------------ listing
    def host_case_ids(self) -> list[str]:
        lister = getattr(self.base, "list_case_ids", None)
        return list(lister()) if lister else []

    def visible_cases(self, user) -> list[dict]:
        """Every case (TRINETRA-managed or host) the user is assigned to, active or archived."""
        out = []
        with self.repository.lock:
            own = [r["case_id"] for r in self._db().execute("SELECT case_id FROM trinetra_cases ORDER BY created_at")]
        for cid in own + [c for c in self.host_case_ids() if c not in own]:
            ctx = self.get_case(cid)
            if ctx is None or not self.user_has_case_access(user.user_id, cid):
                continue
            out.append(self.describe(cid, ctx))
        return out

    def describe(self, case_id, ctx=None) -> dict:
        ctx = ctx or self.get_case(case_id)
        if ctx is None:
            raise NotFound("Case not found")
        row = self._row(case_id)
        members = self.members(case_id) if row else {m: ("LEAD" if m == ctx.lead_investigator_id else "MEMBER")
                                                      for m in ctx.assigned_members}
        return {"case_id": case_id, "case_number": ctx.case_number, "title": ctx.title,
                "status": "ACTIVE" if ctx.is_active else "ARCHIVED", "lead_user": ctx.lead_investigator_id,
                "members": [{"user_id": u, "case_role": r} for u, r in sorted(members.items())],
                "managed_by": "TRINETRA" if row else "HOST",
                "description": row["description"] if row else "", "created_at": row["created_at"] if row else None,
                "created_by": row["created_by"] if row else None}

    # ------------------------------------------------------------------ history
    def _append(self, case_id, actor, action, payload):
        last = self._db().execute("SELECT seq, entry_hash FROM trinetra_case_history WHERE case_id=? ORDER BY seq "
                                  "DESC LIMIT 1", (case_id,)).fetchone()
        seq, prev = (last["seq"] + 1, last["entry_hash"]) if last else (1, GENESIS)
        entry = {"case_id": case_id, "seq": seq, "at": _now(), "actor": actor, "action": action, "payload": payload}
        h = hashlib.sha256((prev + canonical_json(entry)).encode()).hexdigest()
        self._db().execute("INSERT INTO trinetra_case_history VALUES (?,?,?,?,?,?,?,?)",
                           (case_id, seq, entry["at"], actor, action, canonical_json(payload), prev, h))
        if self.audit is not None:
            self.audit.log_event(f"CASE_{action}", "TRINETRACase", case_id, actor, payload)

    def history(self, case_id) -> dict:
        with self.repository.lock:
            rows = [dict(r) for r in self._db().execute("SELECT * FROM trinetra_case_history WHERE case_id=? "
                                                        "ORDER BY seq", (case_id,))]
        prev, valid = GENESIS, True
        for r in rows:
            entry = {"case_id": r["case_id"], "seq": r["seq"], "at": r["at"], "actor": r["actor"],
                     "action": r["action"], "payload": json.loads(r["payload"])}
            if r["prev_hash"] != prev or hashlib.sha256((prev + canonical_json(entry)).encode()).hexdigest() != \
                    r["entry_hash"]:
                valid = False
                break
            prev = r["entry_hash"]
        return {"entries": [{**{k: r[k] for k in ("seq", "at", "actor", "action")},
                             "payload": json.loads(r["payload"])} for r in rows], "valid": valid}

    # ------------------------------------------------------------------ management (M13.04)
    def _manager(self, user, case_id=None):
        if not getattr(user, "is_human", False):
            raise AuthorizationDenied("Human user required")
        if user.role == "ADMIN":
            return user
        if case_id is None:
            if user.role in MANAGER_ROLES:
                return user
            raise AuthorizationDenied("Only supervisors and administrators create cases")
        row = self._row(case_id)
        if row is None:
            raise AuthorizationDenied("Host-managed cases are managed by the host case system")
        if user.user_id == row["lead_user"] or (user.role == "SUPERVISOR" and user.user_id in self.members(case_id)):
            return user
        raise AuthorizationDenied("Only the case lead, an assigned supervisor or an administrator manages a case")

    def _check_user(self, user_id):
        if self.auth is not None and self.auth.get_user_by_id(user_id) is None:
            raise ValidationFailed(f"Unknown user {user_id}")

    def create(self, user, *, case_number, title, description="", lead_user=None, objectives=()) -> dict:
        self._manager(user)
        if not isinstance(case_number, str) or not CASE_NUMBER.fullmatch(case_number):
            raise ValidationFailed("case_number: 2-64 letters, digits, '/', '_', '.', '-'")
        if not isinstance(title, str) or not 3 <= len(title.strip()) <= 200:
            raise ValidationFailed("title: 3-200 characters")
        if not isinstance(description, str) or len(description) > 4000:
            raise ValidationFailed("description: up to 4000 characters")
        lead = lead_user or user.user_id
        self._check_user(lead)
        case_id = f"CASE-TRN-{uuid.uuid4().hex[:10].upper()}"
        with self.repository.transaction():
            if self._db().execute("SELECT 1 FROM trinetra_cases WHERE case_number=?", (case_number,)).fetchone():
                raise SourceConflict("A case with this case number exists")
            self._db().execute("INSERT INTO trinetra_cases VALUES (?,?,?,?,?,?,?,?,?)",
                               (case_id, case_number, title.strip(), description.strip(), "ACTIVE", lead,
                                _now(), user.user_id, _now()))
            self._assign_locked(case_id, user.user_id, lead, "LEAD")
            if user.user_id != lead:
                self._assign_locked(case_id, user.user_id, user.user_id,
                                    "SUPERVISOR" if user.role == "SUPERVISOR" else "OBSERVER")
            self._append(case_id, user.user_id, "CREATED", {"case_number": case_number, "title": title.strip(),
                                                            "lead_user": lead})
            for o in objectives or ():
                self._note_locked(case_id, user.user_id, "OBJECTIVE", o)
        return self.describe(case_id)

    def _assign_locked(self, case_id, actor, user_id, case_role, action="ASSIGN"):
        seq = (self._db().execute("SELECT MAX(seq) s FROM trinetra_case_assignments WHERE case_id=?",
                                  (case_id,)).fetchone()["s"] or 0) + 1
        self._db().execute("INSERT INTO trinetra_case_assignments VALUES (?,?,?,?,?,?,?)",
                           (case_id, seq, user_id, action, case_role, actor, _now()))

    def assign(self, user, case_id, *, user_id, case_role) -> dict:
        self._manager(user, case_id)
        if case_role not in CASE_ROLES or case_role == "LEAD":
            raise ValidationFailed(f"case_role must be one of {[r for r in CASE_ROLES if r != 'LEAD']}")
        self._check_user(user_id)
        with self.repository.transaction():
            self._assign_locked(case_id, user.user_id, user_id, case_role)
            self._append(case_id, user.user_id, "MEMBER_ASSIGNED", {"user_id": user_id, "case_role": case_role})
        return self.describe(case_id)

    def unassign(self, user, case_id, *, user_id) -> dict:
        self._manager(user, case_id)
        row = self._row(case_id)
        if user_id == row["lead_user"]:
            raise SourceConflict("Reassign the lead before removing them")
        if user_id not in self.members(case_id):
            raise NotFound("User is not assigned to this case")
        with self.repository.transaction():
            self._assign_locked(case_id, user.user_id, user_id, "-", action="UNASSIGN")
            self._append(case_id, user.user_id, "MEMBER_REMOVED", {"user_id": user_id})
        return self.describe(case_id)

    def _note_locked(self, case_id, actor, kind, text):
        if not isinstance(text, str) or not 3 <= len(text.strip()) <= 4000:
            raise ValidationFailed("text: 3-4000 characters")
        note_id = f"CN-{uuid.uuid4().hex[:16].upper()}"
        self._db().execute("INSERT INTO trinetra_case_notes VALUES (?,?,?,?,?,?)",
                           (note_id, case_id, kind, text.strip(), actor, _now()))
        self._append(case_id, actor, f"{kind}_ADDED", {"note_id": note_id, "length": len(text.strip())})
        return note_id

    def add_note(self, user, case_id, *, kind, text) -> dict:
        if kind not in {"OBJECTIVE", "NOTE"}:
            raise ValidationFailed("kind must be OBJECTIVE or NOTE")
        if self._row(case_id) is None:
            raise AuthorizationDenied("Notes are kept for TRINETRA-managed cases")
        if not self.validate_case_active(case_id):
            raise SourceConflict("The case is archived")
        with self.repository.transaction():
            self._note_locked(case_id, user.user_id, kind, text)
        return {"notes": self.notes(case_id)}

    def notes(self, case_id) -> list[dict]:
        with self.repository.lock:
            return [dict(r) for r in self._db().execute(
                "SELECT note_id, kind, text, author, created_at FROM trinetra_case_notes WHERE case_id=? "
                "ORDER BY created_at, note_id", (case_id,))]

    def set_status(self, user, case_id, *, status, reason) -> dict:
        self._manager(user, case_id)
        if status not in {"ACTIVE", "ARCHIVED"}:
            raise ValidationFailed("status must be ACTIVE or ARCHIVED")
        if not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 1000:
            raise ValidationFailed("A reason (3-1000 characters) is required")
        row = self._row(case_id)
        if row["status"] == status:
            raise SourceConflict(f"The case is already {status}")
        with self.repository.transaction():
            self._db().execute("UPDATE trinetra_cases SET status=?, updated_at=? WHERE case_id=?",
                               (status, _now(), case_id))
            self._append(case_id, user.user_id, "ARCHIVED" if status == "ARCHIVED" else "REOPENED",
                         {"reason": reason.strip()})
        return self.describe(case_id)
