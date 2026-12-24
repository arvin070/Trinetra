"""Retention, legal hold and disposition (program Module 11, M11.09).

* **Retention policies** are versioned and administrator-managed: a default period plus per-domain periods.
* **Legal holds** are placed and released by designated human approvers, for a whole case or listed evidence,
  with a reason and an authority reference; while a hold applies, no disposition can be requested or approved.
* **Disposition** needs two people: a custodian (INGEST_DATASET) requests it, a different designated approver
  approves it. Early disposition (before the retention period ends) must say so and why.

Approved disposition sets the evidence to ``DISPOSED``: it leaves every analysis input and its original can no
longer be read through TRINETRA. The stored bytes are not erased by TRINETRA, because the evidence table is
immutable by design; physical destruction, return or archival is carried out outside TRINETRA under the
recorded authorization, and its hash, metadata and custody history remain.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from dfap.trinetra.errors import AuthorizationDenied, NotFound, SourceConflict, ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json

DEFAULT_POLICY = {"default_days": 3650, "by_domain": {}}
METHODS = {"DESTROY_AFTER_RETENTION", "RETURN_TO_OWNER", "TRANSFER_TO_ARCHIVE"}


def _now():
    return datetime.now(timezone.utc)


class RetentionManager:
    def __init__(self, svc):
        self.svc = svc

    def _db(self):
        return self.svc.repository.connection

    # ------------------------------------------------------------------ policies
    def policy(self) -> dict:
        with self.svc.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_retention_policies WHERE policy_id='DEFAULT' ORDER BY "
                                     "version DESC LIMIT 1").fetchone()
        if row is None:
            return {"policy_id": "DEFAULT", "version": 0, "content": DEFAULT_POLICY, "created_by": "built-in"}
        return {**dict(row), "content": json.loads(row["content"])}

    def set_policy(self, *, credential, content) -> dict:
        user = self.svc.guard.authenticate(credential)
        try:
            self.svc.guard.policy.administrator(user.user_id)
        except PermissionError:
            raise AuthorizationDenied("Retention policies are administrator-managed") from None
        if not isinstance(content, dict) or set(content) - {"default_days", "by_domain"}:
            raise ValidationFailed("content: {default_days, by_domain?}")
        days = content.get("default_days")
        by = content.get("by_domain", {})
        if not isinstance(days, int) or isinstance(days, bool) or days < 1 or not isinstance(by, dict) or not all(
                isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in by.values()):
            raise ValidationFailed("Retention periods must be positive whole days")
        with self.svc.repository.transaction():
            v = (self._db().execute("SELECT MAX(version) v FROM trinetra_retention_policies WHERE policy_id='DEFAULT'"
                                    ).fetchone()["v"] or 0) + 1
            self._db().execute("INSERT INTO trinetra_retention_policies VALUES (?,?,?,?,?)",
                               ("DEFAULT", v, _now().isoformat(), user.user_id,
                                canonical_json({"default_days": days, "by_domain": by})))
        self.svc.audit.log_event("RETENTION_POLICY_VERSION_CREATED", "TRINETRARetention", "DEFAULT", user.user_id,
                                 {"version": v, "default_days": days, "by_domain": by})
        return self.policy()

    # ------------------------------------------------------------------ holds
    def _hold_events(self, case_id):
        with self.svc.repository.lock:
            return [dict(r) for r in self._db().execute(
                "SELECT * FROM trinetra_legal_hold_events WHERE case_id=? ORDER BY at, event_id", (case_id,))]

    def holds(self, case_id) -> list[dict]:
        by = {}
        for e in self._hold_events(case_id):
            h = by.setdefault(e["hold_id"], {"hold_id": e["hold_id"], "case_id": case_id,
                                             "scope": json.loads(e["scope"]), "events": []})
            h["events"].append({k: e[k] for k in ("action", "at", "actor", "reason", "authority_reference")})
            h["active"] = e["action"] == "PLACED"
        return list(by.values())

    def holds_on(self, case_id, evidence_id) -> list[str]:
        return [h["hold_id"] for h in self.holds(case_id) if h["active"] and
                (h["scope"] == "CASE" or evidence_id in h["scope"])]

    def place_hold(self, *, credential, case_id, reason, authority_reference, evidence_ids=None) -> dict:
        user = self.svc._human(credential, case_id, "AUTHORIZE_REQUEST", designated=True)
        if not isinstance(reason, str) or len(reason.strip()) < 10 or not str(authority_reference or "").strip():
            raise ValidationFailed("A reason (10+ characters) and an authority reference are required")
        scope = "CASE"
        if evidence_ids is not None:
            with self.svc.repository.lock:
                known = {r["evidence_id"] for r in self._db().execute(
                    "SELECT evidence_id FROM trinetra_evidence WHERE case_id=?", (case_id,))}
            if not evidence_ids or not set(evidence_ids) <= known:
                raise ValidationFailed("evidence_ids must be evidence of this case")
            scope = sorted(set(evidence_ids))
        hold_id = f"HLD-{uuid.uuid4().hex[:20].upper()}"
        self._hold_event(case_id, hold_id, "PLACED", user.user_id, scope, reason.strip(), authority_reference.strip())
        return next(h for h in self.holds(case_id) if h["hold_id"] == hold_id)

    def release_hold(self, *, credential, case_id, hold_id, reason) -> dict:
        user = self.svc._human(credential, case_id, "AUTHORIZE_REQUEST", designated=True)
        hold = next((h for h in self.holds(case_id) if h["hold_id"] == hold_id), None)
        if hold is None:
            raise NotFound("Legal hold not found in this case")
        if not hold["active"]:
            raise SourceConflict("The hold is already released")
        if not isinstance(reason, str) or len(reason.strip()) < 10:
            raise ValidationFailed("A release reason of 10+ characters is required")
        self._hold_event(case_id, hold_id, "RELEASED", user.user_id, hold["scope"], reason.strip(),
                         hold["events"][0]["authority_reference"])
        return next(h for h in self.holds(case_id) if h["hold_id"] == hold_id)

    def _hold_event(self, case_id, hold_id, action, actor, scope, reason, reference):
        with self.svc.repository.transaction():
            self._db().execute("INSERT INTO trinetra_legal_hold_events VALUES (?,?,?,?,?,?,?,?,?)",
                               (f"HLE-{uuid.uuid4().hex[:20].upper()}", hold_id, case_id, action, _now().isoformat(),
                                actor, canonical_json(scope), reason, reference))
            self.svc.custody.sync_locked()
            self.svc.custody._append(case_id, category="LEGAL_HOLD", action=f"LEGAL_HOLD_{action}", actor=actor,
                                     detail={"hold_id": hold_id, "scope": scope, "authority_reference": reference})
        self.svc.audit.log_event(f"LEGAL_HOLD_{action}", "TRINETRALegalHold", hold_id, actor,
                                 {"case_id": case_id, "scope": scope})
        self.svc._emit("LEGAL_HOLD_CHANGED", case_id, {"hold_id": hold_id, "action": action,
                                                       "scope": scope if scope == "CASE" else len(scope)},
                       f"hold:{hold_id}:{action}")

    # ------------------------------------------------------------------ retention status and disposition
    def _evidence(self, case_id, evidence_id=None):
        q, args = ("SELECT evidence_id, source_name, detected_domain, declared_domain, status, received_at FROM "
                   "trinetra_evidence WHERE case_id=?", [case_id])
        if evidence_id:
            q, args = q + " AND evidence_id=?", args + [evidence_id]
        with self.svc.repository.lock:
            return [dict(r) for r in self._db().execute(q + " ORDER BY received_at", args)]

    def _dispositions(self, case_id):
        with self.svc.repository.lock:
            rows = [dict(r) for r in self._db().execute(
                "SELECT * FROM trinetra_disposition_events WHERE case_id=? ORDER BY at, event_id", (case_id,))]
        by = {}
        for r in rows:
            d = by.setdefault(r["disposition_id"], {"disposition_id": r["disposition_id"], "case_id": case_id,
                                                    "evidence_id": r["evidence_id"], "events": []})
            d["events"].append({"action": r["action"], "at": r["at"], "actor": r["actor"],
                                "detail": json.loads(r["detail"])})
            d["status"] = r["action"]
        return list(by.values())

    def status(self, *, credential, case_id) -> dict:
        self.svc.guard.require(credential, case_id, "VERIFY_EVIDENCE")
        pol = self.policy()
        disp = {}
        for d in self._dispositions(case_id):
            disp[d["evidence_id"]] = d
        out = []
        for e in self._evidence(case_id):
            domain = e["declared_domain"] or e["detected_domain"]
            days = pol["content"]["by_domain"].get(domain, pol["content"]["default_days"])
            until = datetime.fromisoformat(e["received_at"]) + timedelta(days=days)
            held = self.holds_on(case_id, e["evidence_id"])
            out.append({**e, "retention_days": days, "retain_until": until.isoformat(), "legal_holds": held,
                        "eligible_for_disposition": not held and _now() >= until and e["status"] != "DISPOSED",
                        "disposition": disp.get(e["evidence_id"])})
        return {"case_id": case_id, "policy": pol, "evidence": out, "holds": self.holds(case_id)}

    def request_disposition(self, *, credential, case_id, evidence_id, method, reason, early=False) -> dict:
        user = self.svc._human(credential, case_id, "INGEST_DATASET")
        ev = self._evidence(case_id, evidence_id)
        if not ev:
            raise NotFound("Evidence not found in this case")
        if ev[0]["status"] == "DISPOSED":
            raise SourceConflict("Evidence is already disposed")
        if method not in METHODS or not isinstance(reason, str) or len(reason.strip()) < 10:
            raise ValidationFailed(f"method must be one of {sorted(METHODS)} with a reason of 10+ characters")
        held = self.holds_on(case_id, evidence_id)
        if held:
            self._refuse_audit(user.user_id, case_id, evidence_id, held)
            raise SourceConflict(f"Evidence is under legal hold ({', '.join(held)}); disposition is not permitted")
        row = next(x for x in self.status(credential=credential, case_id=case_id)["evidence"]
                   if x["evidence_id"] == evidence_id)
        before_end = _now() < datetime.fromisoformat(row["retain_until"])
        if before_end and not early:
            raise ValidationFailed(f"The retention period runs until {row['retain_until']}; an early disposition must "
                                   "be requested explicitly (early=true) with its reason")
        if any(d["evidence_id"] == evidence_id and d["status"] == "REQUESTED" for d in self._dispositions(case_id)):
            raise SourceConflict("A disposition request is already pending for this evidence")
        disposition_id = f"DSP-{uuid.uuid4().hex[:20].upper()}"
        self._disposition_event(case_id, disposition_id, evidence_id, "REQUESTED", user.user_id,
                                {"method": method, "reason": reason.strip(), "early": bool(before_end)})
        return next(d for d in self._dispositions(case_id) if d["disposition_id"] == disposition_id)

    def decide_disposition(self, *, credential, case_id, disposition_id, decision, note) -> dict:
        user = self.svc._human(credential, case_id, "AUTHORIZE_REQUEST", designated=True)
        d = next((x for x in self._dispositions(case_id) if x["disposition_id"] == disposition_id), None)
        if d is None:
            raise NotFound("Disposition request not found in this case")
        if d["status"] != "REQUESTED":
            raise SourceConflict("The disposition request is already decided")
        if decision not in {"APPROVE", "REFUSE"} or not isinstance(note, str) or len(note.strip()) < 10:
            raise ValidationFailed("decision must be APPROVE or REFUSE with a note of 10+ characters")
        if user.user_id == d["events"][0]["actor"]:
            raise AuthorizationDenied("Separation of duties: the requester cannot decide the disposition")
        held = self.holds_on(case_id, d["evidence_id"])
        if decision == "APPROVE" and held:
            self._refuse_audit(user.user_id, case_id, d["evidence_id"], held)
            raise SourceConflict(f"Evidence is under legal hold ({', '.join(held)}); disposition is not permitted")
        action = "APPROVED" if decision == "APPROVE" else "REFUSED"
        self._disposition_event(case_id, disposition_id, d["evidence_id"], action, user.user_id,
                                {"note": note.strip(), "method": d["events"][0]["detail"]["method"]},
                                dispose=decision == "APPROVE")
        return next(x for x in self._dispositions(case_id) if x["disposition_id"] == disposition_id)

    def _refuse_audit(self, actor, case_id, evidence_id, holds):
        self.svc.audit.log_security_violation("DISPOSITION_BLOCKED_BY_LEGAL_HOLD", actor,
                                              {"case_id": case_id, "target_id": evidence_id, "holds": holds})

    def _disposition_event(self, case_id, disposition_id, evidence_id, action, actor, detail, dispose=False):
        with self.svc.repository.transaction():
            self._db().execute("INSERT INTO trinetra_disposition_events VALUES (?,?,?,?,?,?,?,?)",
                               (f"DSE-{uuid.uuid4().hex[:20].upper()}", disposition_id, case_id, evidence_id, action,
                                _now().isoformat(), actor, canonical_json(detail)))
            if dispose:
                self._db().execute("UPDATE trinetra_evidence SET status='DISPOSED' WHERE evidence_id=?", (evidence_id,))
            self.svc.custody.sync_locked()
            self.svc.custody._append(case_id, category="RETENTION" if not dispose else "DISPOSITION",
                                     action=f"DISPOSITION_{action}", actor=actor, evidence_id=evidence_id,
                                     detail={"disposition_id": disposition_id, **{k: v for k, v in detail.items()
                                                                                  if k != "reason"}})
        self.svc.audit.log_event(f"EVIDENCE_DISPOSITION_{action}", "TRINETRAEvidence", evidence_id, actor,
                                 {"case_id": case_id, "disposition_id": disposition_id})
